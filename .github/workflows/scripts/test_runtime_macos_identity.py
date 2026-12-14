# SPDX-License-Identifier: MPL-2.0

import plistlib
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime_macos_identity import (
    HELPER_SOURCES,
    configure_macos_helpers,
    verify_macos_bundle,
)

SOURCE = Path(__file__).resolve().parents[3]


class MacIdentityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name)
        for path in HELPER_SOURCES:
            target = self.source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(
                subprocess.check_output(
                    [
                        "git",
                        "-C",
                        str(SOURCE),
                        "show",
                        f"HEAD:{path}",
                    ]
                )
            )

    def test_app_helpers_use_distinct_binary_ids_and_launchd_names(self):
        for flavor in ("daylight", "starlight"):
            with self.subTest(flavor=flavor), TemporaryDirectory() as directory:
                root = Path(directory)
                for path in HELPER_SOURCES:
                    target = root / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes((self.source / path).read_bytes())
                ids = configure_macos_helpers(root, flavor)
                updater = f"app.floorp.Floorp{flavor.title()}.updater"
                dmg = f"app.floorp.Floorp{flavor.title()}.dmgInstallHelper"
                self.assertEqual(ids, {"updater": updater, "dmgInstallHelper": dmg})
                ns = "toolkit/mozapps/update/updater"
                with (root / ns / "Launchd.plist").open("rb") as stream:
                    launchd = plistlib.load(stream)
                    self.assertEqual(launchd["Label"], updater)
                    self.assertEqual(launchd["MachServices"], {updater: True})
                self.assertIn(
                    f'#define kUpdaterHelperMachServiceName @"{updater}"',
                    (root / ns / "UpdaterHelperProtocol.h").read_text(),
                )
                with (root / "toolkit/mozapps/dmgInstallHelper/Launchd.plist").open(
                    "rb"
                ) as stream:
                    plist = plistlib.load(stream)
                    self.assertEqual(plist["Label"], dmg)
                    self.assertEqual(set(plist["MachServices"]), {dmg})
                with (root / ns / "macbuild/Contents/Info.plist.in").open(
                    "rb"
                ) as stream:
                    plist = plistlib.load(stream)
                    self.assertEqual(plist["CFBundleIdentifier"], updater)
                    self.assertEqual(plist["CFBundleExecutable"], updater)
                self.assertIn(
                    f'InstallPrivilegedHelperWithId("{updater}",',
                    (root / "toolkit/xre/MacLaunchHelper.mm").read_text(),
                )
                for path in HELPER_SOURCES:
                    value = (root / path).read_bytes()
                    self.assertNotIn(b"org.mozilla.updater", value, path)
                    self.assertNotIn(b"org.mozilla.dmgInstallHelper", value, path)

    def test_staging_mar_patch_applies_to_the_upstream_helper(self):
        patch = SOURCE / ".github/patches/staging-mar-trust.patch"
        subprocess.run(
            [
                "git",
                "-C",
                str(SOURCE),
                "apply",
                "--check",
                "--cached",
                "--whitespace=error-all",
                str(patch),
            ],
            check=True,
        )

    def test_stable_remains_unchanged(self):
        before = {path: (self.source / path).read_bytes() for path in HELPER_SOURCES}
        self.assertEqual(
            configure_macos_helpers(self.source, "stable"),
            {
                "updater": "org.mozilla.updater",
                "dmgInstallHelper": "org.mozilla.dmgInstallHelper",
            },
        )
        self.assertEqual(
            before, {path: (self.source / path).read_bytes() for path in HELPER_SOURCES}
        )

    def test_source_mismatch_is_rejected_before_mutating_files(self):
        last = next(reversed(HELPER_SOURCES))
        (self.source / last).write_text("unexpected source change", encoding="utf-8")
        before = {path: (self.source / path).read_bytes() for path in HELPER_SOURCES}
        with self.assertRaisesRegex(ValueError, "unexpected macOS helper source"):
            configure_macos_helpers(self.source, "daylight")
        self.assertEqual(
            before, {path: (self.source / path).read_bytes() for path in HELPER_SOURCES}
        )

    def test_packaged_helpers_match_launch_services_and_bundle_id(self):
        app = self.source / "Floorp Starlight.app"
        contents = app / "Contents"
        updater = contents / "MacOS/updater.app/Contents"
        helpers = contents / "Library/LaunchServices"
        helpers.mkdir(parents=True)
        (updater / "MacOS").mkdir(parents=True)
        app_id = "app.floorp.FloorpStarlight"
        updater_id = app_id + ".updater"
        dmg_id = app_id + ".dmgInstallHelper"
        info = {
            "CFBundleIdentifier": app_id,
            "SMPrivilegedExecutables": {
                updater_id: "requirement",
                dmg_id: "requirement",
            },
        }
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        (updater / "Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": updater_id,
                    "CFBundleExecutable": updater_id,
                }
            )
        )
        for binary in [
            helpers / updater_id,
            helpers / dmg_id,
            updater / "MacOS" / updater_id,
        ]:
            binary.write_bytes(b"binary fixture")
        self.assertEqual(verify_macos_bundle(app, "starlight")[0], app_id)
        with self.assertRaisesRegex(ValueError, "app bundle ID"):
            verify_macos_bundle(app, "daylight")
        info["SMPrivilegedExecutables"]["org.mozilla.updater"] = "legacy"
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        with self.assertRaisesRegex(ValueError, "set of macOS privileged helpers"):
            verify_macos_bundle(app, "starlight")
