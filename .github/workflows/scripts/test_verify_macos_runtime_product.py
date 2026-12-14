# SPDX-License-Identifier: MPL-2.0

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import verify_macos_runtime_product as verifier


class NativeProbeTest(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.dmg = self.root / "candidate.dmg"
        self.dmg.touch()
        self.output = self.root / "receipt.json"
        self.build = "20261214065652"
        self.steps = []
        self.failure = None

    def action(self, args, **kwargs):
        step = args[1] if args[0] == "/usr/bin/hdiutil" else Path(args[0]).name
        self.assertTrue(kwargs["check"])
        self.steps.append(step)
        if step == self.failure:
            raise subprocess.CalledProcessError(1, args)
        if step == "attach":
            self.assertIn("-readonly", args)
            self.mount = Path(args[args.index("-mountpoint") + 1])
            self.app = self.mount / "Floorp Starlight.app"
            (self.app / "Contents/Resources").mkdir(parents=True)
            (self.app / "Contents/Resources/application.ini").write_text(
                f"[App]\nBuildID={self.build}\nName=Floorp\nVendor=Ablaze\n"
                "Profile=Floorp-Starlight\nRemotingName=floorp-starlight\n"
            )
        elif step == "ditto":
            self.assertEqual(Path(args[-2]), self.app)
            shutil.copytree(args[-2], args[-1])
        elif step == "diff":
            self.assertEqual(Path(args[-2]), self.app)
            self.assertNotIn(self.mount, Path(args[-1]).parents)
        elif step == "detach":
            self.assertEqual(Path(args[-1]), self.mount)
            shutil.rmtree(self.app)
        else:
            self.fail(f"unexpected command {step}")

    def observe(self, args, **kwargs):
        if args[0] == "/usr/bin/lipo":
            return "x86_64 arm64"
        self.steps.append(args[1])
        self.assertNotIn(self.mount, Path(args[0]).parents)
        self.assertFalse(self.app.exists())
        if args[1] == "--full-version":
            return f"Floorp 1 {self.build} {self.build}"
        self.assertEqual(args[1:], ["--xpcshell", "-e", verifier.PROBE])
        return 'FLOORP_NATIVE_CHANNEL ["starlight", "starlight"]'

    def invoke(self):
        args = [
            "verify", "--dmg", str(self.dmg), "--arch", "aarch64",
            "--flavor", "starlight", "--expected-build-id", self.build,
            "--artifact-id", "100", "--artifact-digest", "sha256:" + "a" * 64,
            "--output", str(self.output),
        ]
        with (
            patch.object(sys, "argv", args),
            patch.object(verifier.platform, "system", return_value="Darwin"),
            patch.object(verifier.platform, "machine", return_value="arm64"),
            patch.object(verifier.subprocess, "run", side_effect=self.action),
            patch.object(verifier.subprocess, "check_output", side_effect=self.observe),
            patch.object(verifier, "verify_macos_bundle", return_value=("id", {}, [])),
        ):
            verifier.main()

    def test_launch_only_from_verified_copy_after_detach(self):
        self.invoke()
        self.assertEqual(
            self.steps, ["attach", "ditto", "diff", "detach", "--full-version", "--xpcshell"]
        )
        self.assertEqual(json.loads(self.output.read_text())["observed_update_channel"], "starlight")

    def test_failed_copy_comparison_or_detach_prevents_launch(self):
        for step in ("ditto", "diff", "detach"):
            with self.subTest(step=step):
                self.failure = step
                self.steps.clear()
                with self.assertRaises(SystemExit) as error:
                    self.invoke()
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(self.steps[-1], "detach")
                self.assertNotIn("--full-version", self.steps)
                self.assertFalse(self.output.exists())
