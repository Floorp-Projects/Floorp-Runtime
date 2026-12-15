# SPDX-License-Identifier: MPL-2.0

"""Verify the isolated beta branch has no release or upstream write path."""

import json
import re
import subprocess
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1]
ROOT = WORKFLOWS.parents[1]


class BetaQualificationTests(unittest.TestCase):
    def test_beta_proof_runs_on_the_dedicated_new_and_tracking_refs(self):
        proof = (WORKFLOWS / "qa3-hosted-linux-debug.yml").read_text(encoding="utf-8")
        self.assertIn(
            "  pull_request:\n    branches: [nora-beta, codex/daylight-qualification]",
            proof,
        )
        self.assertNotIn("nora-0.2.0", proof)
        self.assertNotIn("secrets:", proof)
        self.assertNotIn(": write", proof)
        self.assertIn("  actions: read", proof)

    def test_release_build_and_sync_are_inactive_in_beta(self):
        for name, job in (
            ("daily-build.yml", "resolve-build-context"),
            ("misc-pull-upstream.yml", "pull-upstream-and-check-patches"),
        ):
            with self.subTest(name=name):
                text = (WORKFLOWS / name).read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?m)^ +[a-z-]+: write$")
                self.assertNotIn("  schedule:", text)
                self.assertNotIn("\n    secrets: inherit", text)
                self.assertIn(
                    f"  {job}:\n    if: "
                    + "${{ github.ref == 'refs/heads/nora-0.2.0' && github.ref_name == github.event.repository.default_branch }}",
                    text,
                )
        daily = (WORKFLOWS / "daily-build.yml").read_text(encoding="utf-8")
        for job in (
            "publish-debug-to-core-ftp",
            "publish-debug-release",
            "publish-release",
        ):
            block = daily.split(f"  {job}:\n", 1)[1].split("\n  publish-", 1)[0]
            self.assertIn(
                "    if: >-\n      ${{ github.ref == 'refs/heads/nora-0.2.0' &&", block
            )

    def test_beta_display_and_numeric_versions_match_the_exact_source(self):
        pin = json.loads((ROOT / ".github/runtime-upstream.json").read_bytes())[
            "upstream"
        ]
        self.assertEqual(pin["tracking_ref"], "refs/heads/beta")
        self.assertEqual(pin["repository"], "mozilla-firefox/firefox")
        self.assertRegex(
            pin["display_version"], re.escape(pin["version"]) + r"b[1-9]\d*$"
        )
        for field, path in (
            ("version", "version"),
            ("display_version", "version_display"),
        ):
            self.assertEqual(
                (ROOT / f"browser/config/{path}.txt")
                .read_text(encoding="utf-8")
                .strip(),
                pin[field],
            )

    def test_staging_policy_applies_after_the_reviewed_common_patches(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / "index"))

            def git(*args):
                subprocess.run(["git", "-C", str(ROOT), *args], env=env, check=True)

            git("read-tree", "HEAD")
            patches = ROOT / ".github/patches"
            for path in sorted((patches / "upstream").glob("*.patch")):
                git(
                    "apply",
                    "--cached",
                    "--ignore-whitespace",
                    "--ignore-space-change",
                    str(path),
                )
            for path in (
                "staging-mar-trust.patch",
                "validation/windows-installer-identity.patch",
            ):
                git("apply", "--cached", "--whitespace=error-all", str(patches / path))

            updater = subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(ROOT),
                    "show",
                    ":toolkit/mozapps/update/updater/updater.cpp",
                ],
                env=env,
                text=True,
                encoding="utf-8",
            )
            # This beta train uses a separate DMG helper, not an updater flag.
            failure = updater.split(
                "threadArgs.marChannelID = gMARStrings.MARChannelID.get();", 1
            )[1]
            staging = failure.split("#    ifdef FLOORP_RUNTIME_STAGING_MAR", 1)[
                1
            ].split("#    else", 1)[0]
            self.assertNotIn("isDMGInstall", staging)
            self.assertIn("WriteStatusFile(UPDATE_SETTINGS_FILE_CHANNEL);", staging)
            self.assertIn("LaunchCallbackAndPostProcessApps(", staging)
            self.assertIn("return 1;", staging)


if __name__ == "__main__":
    unittest.main()
