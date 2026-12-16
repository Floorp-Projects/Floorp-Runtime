# SPDX-License-Identifier: MPL-2.0

import hashlib
import io
import os
import struct
import subprocess
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from verify_windows_runtime_product import (
    INSTALLER_NAME,
    PACKAGE_NAME,
    parse_installer_members,
    run_windows_probe,
    verify_windows_artifact,
)

BUILD_ID = "20261209141907"
APP = "floorp-starlight"
FULL_VERSION = f"Ablaze Floorp Starlight 162.0 {BUILD_ID} {BUILD_ID}\n"
CHANNEL = 'FLOORP_NATIVE_CHANNEL ["starlight","starlight"]\n'
INI = f"""[App]
BuildID={BUILD_ID}
Name=Floorp
Profile=Floorp-Starlight
RemotingName=floorp-starlight
Vendor=Ablaze
""".encode()
PLATFORM = f"[Build]\nBuildID={BUILD_ID}\n".encode()


def pe(machine=0x8664):
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 68, machine)
    struct.pack_into("<H", data, 88, 0x20B if machine == 0x8664 else 0x10B)
    return bytes(data)


def zip_bytes(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output.getvalue()


class WindowsVerificationTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.artifact = self.root / "artifact.zip"
        self.package = {
            f"{APP}.exe": pe(),
            "application.ini": INI,
            "platform.ini": PLATFORM,
            "updater.exe": pe(),
            "uninstall/helper.exe": pe(0x14C),
        }
        self.installer = {f"core/{name}": data for name, data in self.package.items()}
        self.installer["setup.exe"] = pe(0x14C)
        self.native = Mock(return_value=(FULL_VERSION, CHANNEL))
        self.list_installer = Mock(side_effect=lambda _: set(self.installer))

    def extract_installer(self, installer, destination, members):
        self.assertEqual(members, set(self.installer))
        for name, data in self.installer.items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def make_zip(self, extra=None):
        archive = {
            PACKAGE_NAME: zip_bytes({
                f"{APP}/{name}": data for name, data in self.package.items()
            }),
            INSTALLER_NAME: pe(0x14C),
            "floorp-application.ini": INI,
            "runtime-source-provenance.json": b"{}",
            "dist-host/bin/mar": b"native tool",
        }
        archive.update(extra or {})
        self.artifact.write_bytes(zip_bytes(archive))
        return "sha256:" + hashlib.sha256(self.artifact.read_bytes()).hexdigest()

    def verify(self, digest, **kwargs):
        return verify_windows_artifact(
            self.artifact,
            "starlight",
            BUILD_ID,
            1462,
            digest,
            self.root,
            self.native,
            self.list_installer,
            self.extract_installer,
            **kwargs,
        )

    def test_reports_observation_and_installer_inventory_for_exact_zip(self):
        digest = self.make_zip()
        observation, inventory = self.verify(digest)
        self.assertEqual(
            observation,
            {
                "platform": "Windows",
                "arch": "x86_64",
                "artifact_id": 1462,
                "artifact_digest": digest,
                "observed_build_id": BUILD_ID,
                "observed_update_channel": "starlight",
            },
        )
        self.assertEqual(inventory["artifact_id"], 1462)
        self.assertEqual(inventory["profile"], "Floorp-Starlight")
        self.assertEqual(inventory["executable"], f"{APP}.exe")
        self.assertEqual(set(inventory["installer_members"]), set(self.installer))
        self.assertEqual(self.native.call_args.args[0].name, f"{APP}.exe")

    def test_full_installer_matches_runtime_before_probe(self):
        for name in ("omni.ja", "xul.dll", "browser/omni.ja"):
            with self.subTest(name=name):
                self.package[name] = b"expected"
                self.installer[f"core/{name}"] = b"replaced"
                with self.assertRaisesRegex(ValueError, "Installer member differs"):
                    self.verify(self.make_zip())
                self.native.assert_not_called()
                self.installer[f"core/{name}"] = self.package[name]
        _, report = self.verify(self.make_zip())
        self.assertEqual(set(report["installer_member_digests"]), set(self.installer))

    def test_reports_are_scoped_to_the_run_attempt(self):
        workflow = (Path(__file__).parents[1] / "validate-runtime-source.yml").read_text()
        for report in ("product-observation", "installer-inventory"):
            self.assertIn(
                f"name: runtime-{report}-windows-x86_64-attempt-"
                "${{ github.run_attempt }}",
                workflow,
            )

    def test_tampered_digest_stops_before_running_anything(self):
        self.make_zip()
        with self.assertRaisesRegex(ValueError, "ZIP digest"):
            self.verify("sha256:" + "a" * 64)
        self.native.assert_not_called()
        self.list_installer.assert_not_called()

    def test_non_windows_pe_and_filename_collision_are_rejected(self):
        self.package[f"{APP}.exe"] = pe(0x14C)
        with self.assertRaisesRegex(ValueError, "AMD64 PE"):
            self.verify(self.make_zip())
        self.package[f"{APP}.exe"] = pe()
        self.package["floorp.exe"] = pe()
        with self.assertRaisesRegex(ValueError, "foreign executable"):
            self.verify(self.make_zip())
        self.native.assert_not_called()

    def test_wrong_build_ini_profile_or_compiled_channel_fails(self):
        self.package["platform.ini"] = PLATFORM.replace(
            BUILD_ID.encode(), b"20261209141808"
        )
        with self.assertRaisesRegex(ValueError, "platform.ini BuildID"):
            self.verify(self.make_zip())
        self.package["platform.ini"] = PLATFORM
        self.package["application.ini"] = INI.replace(b"Floorp-Starlight", b"Floorp")
        self.installer["core/application.ini"] = self.package["application.ini"]
        with self.assertRaisesRegex(ValueError, "Profile"):
            self.verify(self.make_zip())
        self.package["application.ini"] = INI
        self.installer["core/application.ini"] = INI
        self.native.return_value = (
            FULL_VERSION,
            CHANNEL.replace('"starlight"', '"release"', 1),
        )
        with self.assertRaisesRegex(ValueError, "Runtime update channel"):
            self.verify(self.make_zip())

    def test_installer_inventory_and_required_binary_bytes_must_match(self):
        self.installer["core/floorp-daylight.exe"] = pe()
        with self.assertRaisesRegex(ValueError, "foreign executable"):
            self.verify(self.make_zip())
        del self.installer["core/floorp-daylight.exe"]
        self.installer[f"core/{APP}.exe"] += b"replaced"
        with self.assertRaisesRegex(ValueError, "Installer member differs"):
            self.verify(self.make_zip())
        self.native.assert_not_called()

    def test_archive_refuses_case_alias_or_traversal_before_native_probe(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.verify(self.make_zip({PACKAGE_NAME.upper(): b"alias"}))
        self.package["../foreign.exe"] = pe()
        with self.assertRaisesRegex(ValueError, "Unsafe archive member"):
            self.verify(self.make_zip())
        self.native.assert_not_called()

    def test_windows_device_names_use_superscript_digits(self):
        for stem in ("COM", "LPT"):
            for digit in ("\u00b9", "\u00b2", "\u00b3"):
                listing = f"Path = core/{stem}{digit}.txt\nAttributes = A\n"
                with self.assertRaisesRegex(ValueError, "Unsafe archive member"):
                    parse_installer_members(listing)
        name = "core/COM\uff82.txt"
        self.assertEqual(
            parse_installer_members(f"Path = {name}\nAttributes = A\n"), {name}
        )

    def test_installer_listing_rejects_links_and_case_alias(self):
        listing = "Path = core\\floorp.exe\nSize = 256\nAttributes = A\n"
        self.assertEqual(parse_installer_members(listing), {"core/floorp.exe"})
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            parse_installer_members(
                listing + "\n" + listing.replace("floorp.exe", "Floorp.EXE")
            )
        with self.assertRaisesRegex(ValueError, "link"):
            parse_installer_members(listing + "Symbolic Link = setup.exe\n")

    @patch.dict(os.environ, {"GH_TOKEN": "fixture", "XUL_APP_FILE": "foreign.ini"})
    @patch("subprocess.CREATE_NO_WINDOW", 0x08000000, create=True)
    @patch("subprocess.run")
    def test_windows_launcher_uses_redirected_gui_process_and_scrubbed_environment(
        self, run
    ):
        binary = self.root / f"{APP}.exe"
        run.side_effect = [Mock(stdout=FULL_VERSION), Mock(stdout=CHANNEL)]
        self.assertEqual(run_windows_probe(binary, self.root), (FULL_VERSION, CHANNEL))
        self.assertEqual(run.call_args_list[0].args[0], [binary, "--full-version"])
        self.assertEqual(
            run.call_args_list[1].args[0][:3], [binary, "--xpcshell", "-e"]
        )
        for call in run.call_args_list:
            self.assertTrue(call.kwargs["capture_output"])
            self.assertEqual(call.kwargs["creationflags"], 0x08000000)
            self.assertEqual(call.kwargs["cwd"], self.root)
            environment = call.kwargs["env"]
            self.assertNotIn("GH_TOKEN", environment)
            self.assertNotIn("XUL_APP_FILE", environment)
            self.assertEqual(environment["MOZ_DISABLE_NONLOCAL_CONNECTIONS"], "1")
            self.assertTrue(Path(environment["APPDATA"]).is_relative_to(self.root))

    @patch("subprocess.CREATE_NO_WINDOW", 0x08000000, create=True)
    @patch("subprocess.run")
    def test_windows_launcher_reports_missing_dependency_dll(self, run):
        binary = self.root / f"{APP}.exe"
        for status in (-1073741515, 0xC0000135):
            with self.subTest(status=status):
                scratch = self.root / str(status)
                scratch.mkdir()
                run.side_effect = subprocess.CalledProcessError(
                    status, [binary, "--full-version"]
                )
                with self.assertRaisesRegex(
                    ValueError, r"--full-version.*STATUS_DLL_NOT_FOUND.*0xC0000135"
                ):
                    run_windows_probe(binary, scratch)


if __name__ == "__main__":
    unittest.main()
