# SPDX-License-Identifier: MPL-2.0

import json
from pathlib import Path
import unittest

from runtime_channel_manifest import build_runtime_channel_manifest


FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/runtime-channel-contract.json").read_text()
)
MANIFEST = {
    "schema_version": 2,
    "repository": "Floorp-Projects/Floorp-Runtime",
    "head_sha": "b" * 40,
    "workflow_run_id": 1000,
    "run_created_at": "2026-07-23T14:36:15Z",
    "run_attempt": 1,
    "expected_build_id": "20260723143615",
    "targets": [
        {"platform": platform, "arch": arch,
         "artifact_name": name, "artifact_id": 2000 + index,
         "artifact_digest": "sha256:" + str(index + 5) * 64,
         "expected_build_id": "20260723143615"}
        for index, (platform, arch, name) in enumerate([
            ("Windows", "x86_64", "floorp-windows-x86_64-moz-artifact"),
            ("Linux", "x86_64", "floorp-linux-x86_64-moz-artifact"),
            ("Linux", "aarch64", "floorp-linux-aarch64-moz-artifact"),
            ("Darwin", "universal", "floorp-mac-universal-moz-artifact"),
        ])
    ],
}
ARTIFACT = {"id": 1999, "name": "floorp-runtime-build-manifest-v2",
            "digest": "sha256:" + "f" * 64}


def observe(row):
    return [
        {"platform": target["platform"], "arch": target["arch"],
         "artifact_id": target["artifact_id"], "artifact_digest": target["artifact_digest"],
         "observed_build_id": target["expected_build_id"],
         "observed_update_channel": row["update_channel"]}
        for target in MANIFEST["targets"]
    ]


class RuntimeChannelManifestTests(unittest.TestCase):
    def test_valid_policies(self):
        for row in FIXTURE["valid"]:
            with self.subTest(row=row):
                observed = observe(row)
                result = build_runtime_channel_manifest(
                    MANIFEST, ARTIFACT, row["train"], row["flavor"], observed
                )
                self.assertEqual(result, {
                    "schema_version": 1, **row,
                    "runtime": {
                        "repository": MANIFEST["repository"],
                        "workflow_path": ".github/workflows/daily-build.yml",
                        "head_sha": MANIFEST["head_sha"],
                        "workflow_run_id": MANIFEST["workflow_run_id"],
                        "run_attempt": MANIFEST["run_attempt"],
                        "expected_build_id": MANIFEST["expected_build_id"],
                        "manifest_artifact": ARTIFACT,
                    },
                    "targets": observed,
                })

    def test_invalid_policies(self):
        for row in FIXTURE["invalid"]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                build_runtime_channel_manifest(
                    MANIFEST, ARTIFACT, row["train"], row["flavor"], []
                )

    def test_rejects_mismatch_or_missing_observed_target(self):
        row = FIXTURE["valid"][1]
        observed = observe(row)
        for change in [
            {"observed_update_channel": "release"},
            {"observed_build_id": "20260723143616"},
            {"artifact_id": 3000},
            {"artifact_digest": "sha256:" + "2" * 64},
            {"arch": "aarch64"},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_runtime_channel_manifest(
                    MANIFEST, ARTIFACT, "beta", "daylight",
                    [{**observed[0], **change}, *observed[1:]],
                )
        with self.assertRaises(ValueError):
            build_runtime_channel_manifest(MANIFEST, ARTIFACT, "beta", "daylight", observed[:-1])

    def test_rejects_repeated_artifact_ids(self):
        observed = observe(FIXTURE["valid"][0])
        with self.assertRaises(ValueError):
            build_runtime_channel_manifest(
                MANIFEST, {**ARTIFACT, "id": observed[0]["artifact_id"]},
                "release", "stable", observed,
            )


if __name__ == "__main__":
    unittest.main()
