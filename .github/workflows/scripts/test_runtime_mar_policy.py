# SPDX-License-Identifier: MPL-2.0

import hashlib
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime_mar_policy import (
    CERTIFICATE_NAME,
    configure_staging_mar_trust,
    verify_staging_mar_artifact,
)
from runtime_product_identity import configure_validation_product

SOURCE = Path(__file__).resolve().parents[3]
UPDATER_SOURCE = SOURCE / "toolkit/mozapps/update/updater"


class StagingMARPolicyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.mozconfig = self.root / "mozconfig"
        self.updater_source = self.root / "updater-source"
        self.updater_source.mkdir()
        self.cert = UPDATER_SOURCE / "xpcshellCertificate.der"
        self.cert_sha256 = hashlib.sha256(self.cert.read_bytes()).hexdigest()
        self.updater = self.root / "updater"
        self.settings = self.root / "update-settings.ini"

    def configure(self, flavor="daylight", cert=None, digest=None):
        return configure_staging_mar_trust(
            self.mozconfig,
            self.updater_source,
            flavor,
            cert or self.cert,
            digest or self.cert_sha256,
        )

    def verify(self, platform="linux"):
        return verify_staging_mar_artifact(
            self.updater,
            self.settings,
            platform,
            "daylight",
            self.cert,
            self.cert_sha256,
        )

    def test_all_desktop_mozconfigs_enable_only_the_requested_staging_policy(self):
        path = SOURCE / ".github/workflows/mozconfigs"
        branding = self.root / "branding"
        branding.mkdir()
        for sample in ("floorp-official", "floorp-daylight"):
            folder = branding / sample
            folder.mkdir()
            shutil.copyfile(
                SOURCE / ".github/assets/branding" / sample / "configure.sh",
                folder / "configure.sh",
            )
        for file in sorted(path.glob("*.mozconfig")):
            if not file.name.startswith(("linux-", "windows-", "macosx64-")):
                continue
            for flavor in ("stable", "daylight", "starlight"):
                with self.subTest(file=file.name, flavor=flavor):
                    app_channel = "release" if flavor == "stable" else flavor
                    shutil.copyfile(file, self.mozconfig)
                    configure_validation_product(
                        self.mozconfig,
                        branding,
                        flavor,
                        "refs/heads/beta"
                        if flavor == "daylight"
                        else "refs/heads/release",
                    )
                    self.configure(flavor)
                    result = self.mozconfig.read_text(encoding="utf-8")
                    channel = f"test-floorp-{flavor}"
                    self.assertNotIn("--enable-unverified-updates", result)
                    self.assertEqual(result.count("--disable-unverified-updates"), 1)
                    self.assertIn(f"export MAR_CHANNEL_ID={channel}\n", result)
                    self.assertIn(
                        f"export ACCEPTED_MAR_CHANNEL_IDS={channel}\n", result
                    )
                    self.assertIn(
                        f"export FLOORP_RUNTIME_STAGING_MAR={channel}\n", result
                    )
                    self.assertIn(f"--enable-update-channel={app_channel}\n", result)
                    self.assertEqual(
                        (self.updater_source / CERTIFICATE_NAME).read_bytes(),
                        self.cert.read_bytes(),
                    )

    def test_wrong_pin_and_unusable_build_config_are_rejected_before_writes(self):
        for flavor, update_channel, flag, expected, digest in (
            ("daylight", "daylight", "", "certificate SHA-256", "0" * 64),
            ("daylight", "beta", "", "compiled update channel", self.cert_sha256),
            (
                "daylight",
                "daylight",
                "--enable-artifact-builds",
                "compile build",
                self.cert_sha256,
            ),
            (
                "starlight",
                "starlight",
                "--disable-compile-environment",
                "compile build",
                self.cert_sha256,
            ),
        ):
            with self.subTest(flag=flag, expected=expected):
                source = f"ac_add_options --enable-update-channel={update_channel}\n"
                if flag:
                    source += f"ac_add_options {flag}\n"
                self.mozconfig.write_text(source, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, expected):
                    self.configure(flavor, digest=digest)
                self.assertEqual(self.mozconfig.read_text(encoding="utf-8"), source)
                self.assertFalse((self.updater_source / CERTIFICATE_NAME).exists())

    @patch("runtime_mar_policy.subprocess.run")
    def test_native_and_installed_values_must_agree_with_exact_id(self, run):
        run.return_value = subprocess.CompletedProcess(
            (), 0, "Floorp staging MAR: 'test-floorp-daylight'\n", ""
        )
        self.updater.write_bytes(b"updater\x00" + self.cert.read_bytes())
        correct_settings = "[Settings]\nACCEPTED_MAR_CHANNEL_IDS=test-floorp-daylight\n"
        self.settings.write_text(correct_settings, encoding="utf-8")
        self.assertEqual(
            self.verify()["accepted_mar_channel_id"], "test-floorp-daylight"
        )

        for invalid in (
            "",
            "[Settings]\nACCEPTED_MAR_CHANNEL_IDS=\n",
            correct_settings.replace("daylight", "starlight"),
            correct_settings.replace("daylight", "daylight,test-floorp-stable"),
            correct_settings + "ACCEPTED_MAR_CHANNEL_IDS=test-floorp-daylight\n",
        ):
            with self.subTest(invalid=invalid):
                self.settings.write_text(invalid, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "accepted MAR channel"):
                    self.verify()

        self.settings.write_text(correct_settings, encoding="utf-8")
        run.return_value = subprocess.CompletedProcess(
            (), 0, "Not Applicable: No support for signature verification\n", ""
        )
        with self.assertRaisesRegex(ValueError, "native signature verification"):
            self.verify()

        self.updater.write_bytes(
            b"updater\x00" + (UPDATER_SOURCE / "dep1.der").read_bytes()
        )
        with self.assertRaisesRegex(ValueError, "approved certificate"):
            self.verify()

    @patch("runtime_mar_policy.subprocess.run")
    def test_native_probe_failure_reports_exit_status_and_diagnostic(self, run):
        self.updater.write_bytes(b"updater\x00" + self.cert.read_bytes())
        self.settings.write_text(
            "[Settings]\nACCEPTED_MAR_CHANNEL_IDS=test-floorp-daylight\n",
            encoding="utf-8",
        )
        run.return_value = subprocess.CompletedProcess(
            (),
            127,
            "Floorp staging MAR: 'test-floorp-daylight'\n",
            "error while loading shared libraries: libexample.so\n",
        )

        with self.assertRaises(ValueError) as error:
            self.verify()

        self.assertIn("--floorp-staging-mar-channel", str(error.exception))
        self.assertIn("127", str(error.exception))
        self.assertIn("libexample.so", str(error.exception))

    @patch("runtime_mar_policy.subprocess.run")
    def test_macos_requires_compiled_framework_and_exact_native_observation(self, run):
        self.updater.write_bytes(b"updater\x00" + self.cert.read_bytes())
        self.settings.write_bytes(b"Mach-O\x00test-floorp-daylight\x00")
        run.side_effect = (
            subprocess.CompletedProcess(
                (), 0, "Floorp staging MAR: 'test-floorp-daylight'\n", ""
            ),
            subprocess.CompletedProcess(
                (), 0, "Channels Allowed: 'test-floorp-daylight'\n", ""
            ),
        )
        self.assertEqual(
            self.verify("mac")["accepted_mar_channel_id"], "test-floorp-daylight"
        )

        self.settings.write_bytes(b"Mach-O\x00\x00")
        with self.assertRaisesRegex(ValueError, "accepted MAR channel"):
            self.verify("mac")


if __name__ == "__main__":
    unittest.main()
