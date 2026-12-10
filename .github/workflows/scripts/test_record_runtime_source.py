#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).with_name("record_runtime_source.py").resolve()


class RecordRuntimeSourceTests(unittest.TestCase):
    def run_recorder(self, upstream, display_version):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "fixture",
                ],
                cwd=root,
                check=True,
            )
            patch = b"canonical patch fixture\n"
            inputs = {
                ".github/runtime-upstream.json": json.dumps({
                    "upstream": upstream,
                    "floorp_patch": {
                        "runtime_path": ".github/fixture.patch",
                        "sha256": hashlib.sha256(patch).hexdigest(),
                        "patched_files": {},
                    },
                }).encode(),
                ".github/fixture.patch": patch,
                "browser/config/version.txt": (upstream["version"] + "\n").encode(),
                "config/milestone.txt": (
                    "# milestone\n" + upstream["version"] + "\n"
                ).encode(),
                "browser/config/version_display.txt": (display_version + "\n").encode(),
            }
            for name, data in inputs.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            output = root / "source.json"
            result = subprocess.run(
                [sys.executable, "-B", str(SCRIPT), "--output", str(output)],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            provenance = (
                json.loads(output.read_text(encoding="utf-8"))
                if output.exists()
                else None
            )
            return result, provenance

    def test_beta_provenance_requires_the_exact_pinned_display_version(self):
        upstream = {"version": "163.0", "display_version": "163.0b3"}
        result, provenance = self.run_recorder(upstream, "163.0b3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(provenance["upstream"], upstream)

        result, provenance = self.run_recorder(upstream, "163.0b4")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("browser/config/version_display.txt", result.stderr)
        self.assertIsNone(provenance)

    def test_release_pin_without_display_version_keeps_its_exact_check(self):
        upstream = {"version": "162.0"}
        result, provenance = self.run_recorder(upstream, "162.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(provenance["upstream"], upstream)
