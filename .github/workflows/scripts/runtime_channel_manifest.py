# SPDX-License-Identifier: MPL-2.0

import argparse
import json
from pathlib import Path
import re


REPOSITORY = "Floorp-Projects/Floorp-Runtime"
MANIFEST_ARTIFACT = "floorp-runtime-build-manifest-v2"
WORKFLOW = ".github/workflows/daily-build.yml"
TRACKING_REFS = {"release": "nora-0.2.0", "beta": "nora-beta"}
FLAVOR_TRAINS = {
    "stable": {"release"},
    "daylight": {"beta"},
    "starlight": {"release", "beta"},
}
TARGETS = (
    ("Windows", "x86_64", "floorp-windows-x86_64-moz-artifact"),
    ("Linux", "x86_64", "floorp-linux-x86_64-moz-artifact"),
    ("Linux", "aarch64", "floorp-linux-aarch64-moz-artifact"),
    ("Darwin", "universal", "floorp-mac-universal-moz-artifact"),
)


def match(value, pattern, label):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {label}")
    return value


def positive_id(value, label):
    if type(value) is not int or not 0 < value <= 2**53 - 1:
        raise ValueError(f"Invalid {label}")
    return value


def build_runtime_channel_manifest(manifest, manifest_artifact, train, flavor, observations):
    if train not in FLAVOR_TRAINS.get(flavor, ()):
        raise ValueError("Invalid Runtime train/flavor combination")
    channel = "release" if flavor == "stable" else flavor
    if manifest.get("schema_version") != 2 or manifest.get("repository") != REPOSITORY:
        raise ValueError("Expected a Floorp Runtime build manifest v2")
    if set(manifest_artifact) != {"id", "name", "digest"} or manifest_artifact["name"] != MANIFEST_ARTIFACT:
        raise ValueError("Invalid Runtime manifest artifact identity")
    manifest_id = positive_id(manifest_artifact["id"], "manifest artifact ID")
    manifest_digest = match(manifest_artifact["digest"], r"sha256:[0-9a-f]{64}", "manifest digest")
    build_id = match(manifest.get("expected_build_id"), r"[0-9]{14}", "BuildID")
    targets = manifest.get("targets")
    if not isinstance(targets, list) or len(targets) != len(TARGETS):
        raise ValueError("Expected the complete Runtime desktop matrix")
    if not isinstance(observations, list) or len(observations) != len(TARGETS):
        raise ValueError("Missing native Runtime channel observations")

    expected = []
    ids, digests = {manifest_id}, {manifest_digest}
    for target, (platform, arch, name) in zip(targets, TARGETS, strict=True):
        if (target.get("platform"), target.get("arch"), target.get("artifact_name")) != (platform, arch, name):
            raise ValueError(f"Invalid Runtime target {platform}/{arch}")
        if target.get("expected_build_id") != build_id:
            raise ValueError(f"Mixed BuildID for {platform}/{arch}")
        artifact_id = positive_id(target.get("artifact_id"), "target artifact ID")
        digest = match(target.get("artifact_digest"), r"sha256:[0-9a-f]{64}", "target digest")
        if artifact_id in ids or digest in digests:
            raise ValueError(f"Repeated Runtime artifact identity for {platform}/{arch}")
        ids.add(artifact_id)
        digests.add(digest)
        expected.append({
            "platform": platform,
            "arch": arch,
            "artifact_id": artifact_id,
            "artifact_digest": digest,
            "observed_build_id": build_id,
            "observed_update_channel": channel,
        })

    for actual, target in zip(observations, expected, strict=True):
        if json.dumps(actual, sort_keys=True) != json.dumps(target, sort_keys=True):
            raise ValueError(f"Native Runtime channel observation does not match {target['platform']}/{target['arch']}")

    return {
        "schema_version": 1,
        "train": train,
        "flavor": flavor,
        "tracking_ref": TRACKING_REFS[train],
        "update_channel": channel,
        "runtime": {
            "repository": REPOSITORY,
            "workflow_path": WORKFLOW,
            "head_sha": match(manifest.get("head_sha"), r"[0-9a-f]{40}", "Runtime head SHA"),
            "workflow_run_id": positive_id(manifest.get("workflow_run_id"), "workflow run ID"),
            "run_attempt": positive_id(manifest.get("run_attempt"), "workflow run attempt"),
            "expected_build_id": build_id,
            "manifest_artifact": manifest_artifact,
        },
        "targets": expected,
    }


def main():
    parser = argparse.ArgumentParser(description="Bind Runtime channel observations to manifest v2")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-artifact", type=Path, required=True)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--train", choices=TRACKING_REFS, required=True)
    parser.add_argument("--flavor", choices=FLAVOR_TRAINS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        result = build_runtime_channel_manifest(
            json.loads(args.manifest.read_text(encoding="utf-8")),
            json.loads(args.manifest_artifact.read_text(encoding="utf-8")),
            args.train,
            args.flavor,
            json.loads(args.observations.read_text(encoding="utf-8")),
        )
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(result, output, indent=2)
            output.write("\n")
    except (AttributeError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
