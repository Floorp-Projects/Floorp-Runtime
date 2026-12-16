# SPDX-License-Identifier: MPL-2.0

import hashlib
import io
import json
import re
import stat
import subprocess
import sys
import unittest
import warnings
import zipfile
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from runtime_product_identity import configure_validation_product
from verify_runtime_product import (
    LINUX_PACKAGE_NAME,
    PROFILE_NAME,
    extract_linux_runtime_zip,
    observe_linux_profile,
    verify_native_product,
)
from verify_runtime_product import (
    main as verify_runtime_product,
)


class ProductIdentityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.branding_root = self.root / "browser/branding"
        self.source_branding = Path(__file__).resolve().parents[2] / "assets/branding"
        for name in ("floorp-official", "floorp-daylight"):
            folder = self.branding_root / name
            folder.mkdir(parents=True)
            (folder / "configure.sh").write_bytes(
                (self.source_branding / name / "configure.sh").read_bytes()
            )
            (folder / "brand.ftl").write_text("-brand-short-name = Floorp\n")
            (folder / "branding.nsi").write_bytes(
                (self.source_branding / name / "branding.nsi").read_bytes()
            )
        self.mozconfig = self.root / "mozconfig"
        self.original = "ac_add_options --enable-update-channel=release\nac_add_options --enable-optimize\n"
        self.mozconfig.write_text(self.original)

    def test_validation_products_use_correct_train_and_unique_native_identity(self):
        for flavor, source, default_channel, profile, remoting, mac_id in (
            ("stable", "release", "release", "Floorp", "floorp", "Floorp"),
            (
                "daylight",
                "beta",
                "daylight",
                "Floorp-Daylight",
                "floorp-daylight",
                "FloorpDaylight",
            ),
            (
                "starlight",
                "release",
                "starlight",
                "Floorp-Starlight",
                "floorp-starlight",
                "FloorpStarlight",
            ),
        ):
            with self.subTest(flavor=flavor):
                self.mozconfig.write_text(self.original)
                selected = configure_validation_product(
                    self.mozconfig, self.branding_root, flavor, f"refs/heads/{source}"
                )
                config = self.mozconfig.read_text()
                brand = selected.joinpath("configure.sh").read_text()
                self.assertEqual(config.count("--enable-update-channel="), 1)
                self.assertIn(f"--enable-update-channel={default_channel}\n", config)
                self.assertIn("--enable-optimize\n", config)
                if flavor != "stable":
                    self.assertIn(
                        f"export FLOORP_RUNTIME_APP_PROFILE={profile}\n", config
                    )
                    self.assertIn(f'MOZ_APP_REMOTINGNAME="{remoting}"\n', brand)
                    self.assertIn(f'MOZ_MACBUNDLE_ID="{mac_id}"\n', brand)
                    self.assertIn('MOZ_APP_NAME="floorp"\n', brand)
                    self.assertNotIn(
                        "FLOORP_EXPERIMENTAL_WIN_INSTALLER",
                        selected.joinpath("branding.nsi").read_text(),
                    )
                    assignments = re.findall(r"^(MOZ_\w+)=", brand, re.MULTILINE)
                    self.assertEqual(len(assignments), len(set(assignments)))
        self.assertEqual(
            self.branding_root.joinpath("floorp-official/configure.sh").read_bytes(),
            self.source_branding.joinpath("floorp-official/configure.sh").read_bytes(),
        )

    def test_wrong_train_or_unknown_flavor_leaves_config_untouched(self):
        for flavor, ref in (
            ("daylight", "refs/heads/release"),
            ("stable", "refs/heads/beta"),
            ("beta", "refs/heads/release"),
            ("starlight", "refs/heads/main"),
        ):
            with self.subTest(flavor=flavor, ref=ref), self.assertRaises(ValueError):
                configure_validation_product(
                    self.mozconfig, self.branding_root, flavor, ref
                )
        self.assertEqual(self.mozconfig.read_text(), self.original)

    def test_windows_installer_config_keeps_stable_identity_and_names_snapshots(self):
        windows_config = self.source_branding.parents[1] / (
            "workflows/mozconfigs/windows-x86_64.mozconfig"
        )
        original = windows_config.read_bytes()
        stable_branding = self.branding_root / "floorp-official" / "branding.nsi"
        saved_stable_branding = stable_branding.read_bytes()
        self.mozconfig.write_bytes(original)
        stable = configure_validation_product(
            self.mozconfig,
            self.branding_root,
            "stable",
            "refs/heads/release",
            platform="windows",
        )
        self.assertIn("--with-app-name=floorp\n", self.mozconfig.read_text())
        self.assertEqual(
            stable.joinpath("branding.nsi").read_bytes(), saved_stable_branding
        )

        for flavor, train in (("daylight", "beta"), ("starlight", "release")):
            with self.subTest(flavor=flavor):
                self.mozconfig.write_bytes(original)
                selected = configure_validation_product(
                    self.mozconfig,
                    self.branding_root,
                    flavor,
                    f"refs/heads/{train}",
                    platform="windows",
                )
                config = self.mozconfig.read_text()
                self.assertEqual(config.count("--with-app-name="), 1)
                self.assertIn(f"--with-app-name=floorp-{flavor}\n", config)
                self.assertIn("--with-app-basename=Floorp\n", config)
                self.assertIn("--disable-maintenance-service\n", config)
                self.assertIn("--disable-desktop-launcher\n", config)
                self.assertIn(
                    f'\nMOZ_APP_NAME="floorp-{flavor}"\n',
                    selected.joinpath("configure.sh").read_text(),
                )

                branding = selected.joinpath("branding.nsi").read_text()
                settings = re.findall(
                    r'^!define (\w+)\s+"([^"\n]*)"$', branding, re.MULTILINE
                )
                for key in ("BrandFullName", "BrandFullNameInternal"):
                    self.assertEqual(
                        [value for name, value in settings if name == key],
                        [f"Ablaze Floorp {flavor.title()}"],
                    )
                self.assertEqual(
                    [value for name, value in settings if name == "Channel"], [flavor]
                )
                for key in (
                    "URLStubDownloadX86",
                    "URLStubDownloadAMD64",
                    "URLStubDownloadAArch64",
                    "URLManualDownload",
                ):
                    self.assertEqual(
                        [value for name, value in settings if name == key], [""]
                    )
                self.assertIn("!define FLOORP_EXPERIMENTAL_WIN_INSTALLER\n", branding)
        self.assertEqual(stable_branding.read_bytes(), saved_stable_branding)

    def test_windows_validation_checks_before_both_cleanup_paths(self):
        github = Path(__file__).resolve().parents[2]
        patch = (github / "patches/validation/windows-installer-identity.patch").read_text()
        setup = (github / "workflows/scripts/setup-floorp.sh").read_text()
        self.assertIn(
            'if [[ "$PLATFORM" == "windows" ]]; then\n'
            '      git apply --whitespace=error-all .github/patches/validation/windows-installer-identity.patch',
            setup,
        )
        self.assertIn(' Function leaveSummary\n+  Call FloorpCheckInstall\n   Call CheckIfInstallExisted', patch)
        self.assertIn(' Section "-InstallStartCleanup"\n+  Call FloorpCheckInstall', patch)
        guard = patch.split("+Function FloorpCheckInstall\n")[1].split("+FunctionEnd")[0]
        self.assertIn(r'IfFileExists "$EXEDIR\core\${FileMainEXE}"', guard)
        for exe in ("floorp.exe", "floorp-daylight.exe", "floorp-starlight.exe"):
            self.assertIn(f'!if "${{FileMainEXE}}" != "{exe}"', guard)
            self.assertIn(f'IfFileExists "$INSTDIR\\{exe}" floorp_foreign_install', guard)

    def test_probe_uses_compiled_channel_and_ini_identity(self):
        ini = """[App]
BuildID=20261208175451
Name=Floorp
Vendor=Ablaze
Profile=Floorp-Starlight
RemotingName=floorp-starlight
"""
        native = 'FLOORP_NATIVE_CHANNEL ["starlight","starlight"]\n'
        verify_native_product(native, ini, "starlight", "20261208175451")
        for invalid, wrong_ini in (
            (native.replace('"starlight"', '"default"'), ini),
            (native + native, ini),
            (native, ini.replace("floorp-starlight", "floorp")),
            (native, ini.replace("20261208175451", "20261208175452")),
        ):
            with self.subTest(native=invalid, ini=wrong_ini), self.assertRaises(
                ValueError
            ):
                verify_native_product(invalid, wrong_ini, "starlight", "20261208175451")

    @patch("verify_runtime_product.subprocess.run")
    def test_profile_probe_observes_a_scoped_linux_config_and_cache(self, run):
        for flavor, namespace in (
            ("stable", "floorp"),
            ("daylight", "floorp-daylight"),
            ("starlight", "floorp-starlight"),
        ):

            def create_profile(argv, *, env, **kwargs):
                self.assertEqual(argv[-2:], ["-CreateProfile", PROFILE_NAME])
                self.assertEqual(env["HOME"], str(directory / "home"))
                self.assertNotIn("MOZ_APP_DATA", env)
                self.assertNotIn("MOZ_LOCAL_APP_DATA", env)
                self.assertNotIn("XUL_APP_FILE", env)
                self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)
                if flavor != "stable":
                    self.assertTrue((Path(env["HOME"]) / ".floorp").is_dir())
                leaf = f"aaaabbbb.{PROFILE_NAME}"
                config = Path(env["XDG_CONFIG_HOME"]) / namespace
                (config / leaf).mkdir(parents=True)
                (Path(env["XDG_CACHE_HOME"]) / namespace / leaf).mkdir(parents=True)
                (config / "profiles.ini").write_text(
                    f"[Profile0]\nName={PROFILE_NAME}\nIsRelative=1\nPath={leaf}\n",
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(argv, 0, "", "")

            with self.subTest(flavor=flavor):
                directory = self.root / flavor
                directory.mkdir()
                run.side_effect = create_profile
                self.assertEqual(
                    observe_linux_profile(self.root / "floorp", flavor, directory),
                    {"config_subdir": namespace, "cache_subdir": namespace},
                )

    @patch("verify_runtime_product.subprocess.run")
    def test_profile_probe_rejects_snapshot_using_legacy_directory(self, run):
        def create_legacy_profile(argv, *, env, **kwargs):
            legacy = Path(env["HOME"]) / ".floorp-starlight"
            legacy.mkdir()
            (legacy / "profiles.ini").write_text(
                f"[Profile0]\nName={PROFILE_NAME}\nIsRelative=1\nPath=aaaabbbb.{PROFILE_NAME}\n",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(argv, 0, "", "")

        run.side_effect = create_legacy_profile
        with self.assertRaisesRegex(ValueError, "expected XDG config root"):
            observe_linux_profile(self.root / "floorp", "starlight", self.root)

    def write_runtime_zip(self, entries):
        path = self.root / "runtime.zip"
        with zipfile.ZipFile(path, "w") as archive, warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            for name, content in entries:
                archive.writestr(name, content)
        return path, "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()

    def test_zip_observer_consumes_only_the_exact_root_linux_package(self):
        archive, digest = self.write_runtime_zip([
            (LINUX_PACKAGE_NAME, b"runtime package"),
            ("floorp-application.ini", b"ini"),
            ("runtime-source-provenance.json", b"{}"),
            ("dist-host/", b""),
            ("dist-host/bin/mar", b"tool"),
        ])
        destination = self.root / "output"
        destination.mkdir()
        package, observation = extract_linux_runtime_zip(archive, destination, digest)
        self.assertEqual(package.read_bytes(), b"runtime package")
        self.assertEqual(
            list(destination.iterdir()), [destination / LINUX_PACKAGE_NAME]
        )
        self.assertEqual(observation["package_bytes"], len(b"runtime package"))
        self.assertEqual(observation["zip_members"], 5)
        self.assertEqual(
            observation["producer_metadata_members"],
            ["floorp-application.ini", "runtime-source-provenance.json"],
        )

    def test_zip_observer_rejects_wrong_digest_and_ambiguous_or_unsafe_members(self):
        symlink = zipfile.ZipInfo("dist-host/bin/link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = [
            (
                [("dist-host/" + LINUX_PACKAGE_NAME, b"wrong path")],
                "exact root Linux package",
            ),
            (
                [(LINUX_PACKAGE_NAME, b"package"), (LINUX_PACKAGE_NAME, b"duplicate")],
                "duplicate",
            ),
            (
                [(LINUX_PACKAGE_NAME, b"package"), ("dist-host/../evil", b"unsafe")],
                "unsafe",
            ),
            (
                [(LINUX_PACKAGE_NAME, b"package"), ("dist-host//extra", b"unsafe")],
                "unsafe",
            ),
            ([(LINUX_PACKAGE_NAME, b"package"), (symlink, b"target")], "unsafe"),
            (
                [(LINUX_PACKAGE_NAME, b"package"), ("unexpected.ini", b"extra")],
                "unexpected",
            ),
        ]
        for entries, expected in cases:
            with self.subTest(entries=entries):
                archive, digest = self.write_runtime_zip(entries)
                with self.assertRaisesRegex(ValueError, expected):
                    extract_linux_runtime_zip(archive, self.root, digest)
                self.assertFalse((self.root / LINUX_PACKAGE_NAME).exists())

        archive, _ = self.write_runtime_zip([(LINUX_PACKAGE_NAME, b"package")])
        with self.assertRaisesRegex(ValueError, "ZIP digest"):
            extract_linux_runtime_zip(archive, self.root, "sha256:" + "0" * 64)
        self.assertFalse((self.root / LINUX_PACKAGE_NAME).exists())

    def test_profile_diagnostics_keep_the_manifest_observation_shape(self):
        build_id = "20261208175451"
        digest = "sha256:" + "a" * 64
        binary = self.root / "floorp"
        binary.touch()
        binary.with_name("application.ini").write_text(
            f"[App]\nBuildID={build_id}\nName=Floorp\nVendor=Ablaze\n"
            "Profile=Floorp-Starlight\nRemotingName=floorp-starlight\n",
            encoding="utf-8",
        )
        output = self.root / "observation.json"
        mock_answers = [
            subprocess.CompletedProcess(
                (), 0, f"Ablaze Floorp 162.0 {build_id} {build_id}\n", ""
            ),
            subprocess.CompletedProcess(
                (), 0, 'FLOORP_NATIVE_CHANNEL ["starlight","starlight"]\n', ""
            ),
        ]
        profile = {
            "config_subdir": "floorp-starlight",
            "cache_subdir": "floorp-starlight",
        }
        command = [
            "verify_runtime_product.py",
            "--binary",
            str(binary),
            "--flavor",
            "starlight",
            "--expected-build-id",
            build_id,
            "--artifact-id",
            "123",
            "--artifact-digest",
            digest,
            "--output",
            str(output),
        ]
        stdout = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys, "argv", command))
            stack.enter_context(
                patch(
                    "verify_runtime_product.os.uname",
                    return_value=SimpleNamespace(sysname="Linux", machine="x86_64"),
                    create=True,
                )
            )
            stack.enter_context(
                patch("verify_runtime_product.subprocess.run", side_effect=mock_answers)
            )
            stack.enter_context(
                patch(
                    "verify_runtime_product.observe_linux_profile", return_value=profile
                )
            )
            stack.enter_context(redirect_stdout(stdout))
            verify_runtime_product()
        self.assertEqual(
            json.loads(output.read_text(encoding="utf-8")),
            {
                "platform": "Linux",
                "arch": "x86_64",
                "artifact_id": 123,
                "artifact_digest": digest,
                "observed_build_id": build_id,
                "observed_update_channel": "starlight",
            },
        )
        self.assertEqual(
            json.loads(stdout.getvalue())["observed_linux_profile"], profile
        )

    def test_failed_native_probe_reports_bounded_loader_stderr(self):
        build_id = "20261208175451"
        binary = self.root / "floorp"
        binary.touch()
        output = self.root / "observation.json"
        command = [
            "verify_runtime_product.py",
            "--binary",
            str(binary),
            "--flavor",
            "starlight",
            "--expected-build-id",
            build_id,
            "--artifact-id",
            "123",
            "--artifact-digest",
            "sha256:" + "a" * 64,
            "--output",
            str(output),
        ]
        probe_output = {
            "--full-version": f"Ablaze Floorp 162.0 {build_id} {build_id}\n",
            "--xpcshell": 'FLOORP_NATIVE_CHANNEL ["starlight","starlight"]\n',
        }
        loader_error = "error while loading shared libraries: libfixture-gtk.so"
        for failed_probe in ("--full-version", "--xpcshell", "-CreateProfile"):
            with self.subTest(probe=failed_probe), ExitStack() as stack:
                calls = []

                def run_probe(argv, **kwargs):
                    probe = argv[1]
                    calls.append(probe)
                    if probe == failed_probe:
                        raise subprocess.CalledProcessError(
                            127,
                            argv,
                            output="native stdout is not a diagnostic",
                            stderr=loader_error
                            + "\nloader detail\x1b"
                            + "\x1b" * 8192
                            + "tail beyond diagnostic limit",
                        )
                    return subprocess.CompletedProcess(argv, 0, probe_output[probe], "")

                stderr = io.StringIO()
                stack.enter_context(patch.object(sys, "argv", command))
                stack.enter_context(
                    patch(
                        "verify_runtime_product.os.uname",
                        return_value=SimpleNamespace(sysname="Linux", machine="x86_64"),
                        create=True,
                    )
                )
                stack.enter_context(
                    patch(
                        "verify_runtime_product.subprocess.run", side_effect=run_probe
                    )
                )
                stack.enter_context(redirect_stderr(stderr))
                with self.assertRaises(SystemExit) as result:
                    verify_runtime_product()
                self.assertEqual(result.exception.code, 2)
                self.assertEqual(calls[-1], failed_probe)
                diagnostic = stderr.getvalue().split("error: ", 1)[1]
                self.assertIn(loader_error, diagnostic)
                self.assertIn(failed_probe, diagnostic)
                self.assertIn("127", diagnostic)
                self.assertIn(r"\nloader detail\x1b", diagnostic)
                self.assertEqual(diagnostic.count("\n"), 1)
                self.assertIn("truncated", diagnostic)
                self.assertNotIn("tail beyond diagnostic limit", diagnostic)
                self.assertNotIn("native stdout is not a diagnostic", diagnostic)
                self.assertLess(len(diagnostic), 2048)
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
