# SPDX-License-Identifier: MPL-2.0

"""Check trusted upstream observations using local Git objects."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

UPSTREAM = "mozilla-firefox/firefox"
TRAINS = {"release": "refs/heads/release", "beta": "refs/heads/beta"}
OID = re.compile(r"(?!0{40}$)[0-9a-f]{40}")
VERSION = r"[0-9]+\.[0-9]+(?:\.[0-9]+)?"
PIN_PATH = ".github/runtime-upstream.json"

REVIEW_PATHS = {
    "updater": (
        "toolkit/mozapps/update",
        "toolkit/modules/updateutils.sys.mjs",
        "toolkit/mozapps/installer",
        "toolkit/xre",
        "browser/installer",
        "browser/app",
    ),
    "MAR": (
        "tools/update-packaging",
        "build/update-settings.ini",
        "modules/libmar",
        "toolkit/mozapps/update",
        "build/moz.configure/update-programs.configure",
    ),
    "signing": (
        "tools/signing",
        "build/macosx",
        "security/nss",
        "taskcluster/kinds/release-signing",
        "taskcluster/kinds/shippable-l10n-signing",
        "toolkit/mozapps/update/updater",
    ),
    "protection": (
        ".taskcluster.yml",
        ".cron.yml",
        ".github",
        ".gitmodules",
        "taskcluster",
        "moz.configure",
        "build/moz.configure",
        "browser/moz.configure",
        "toolkit/moz.configure",
        "browser/branding",
    ),
}


def _git(root, *args, payload=None):
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), *args],
        input=payload,
        capture_output=True,
        check=False,
        env={
            **os.environ,
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        },
    )
    if result.returncode:
        raise ValueError(
            f"local Git {args[0]} failed: {result.stderr.decode('utf-8', 'replace').strip()}"
        )
    return result.stdout


def _fields(value, keys, label):
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise ValueError(f"{label} has missing or unexpected fields")
    return value


def _oid(value, label):
    if not isinstance(value, str) or OID.fullmatch(value) is None:
        raise ValueError(f"{label} must be a full Git object ID")


def _object_pin(value, label):
    _oid(value["commit"], f"{label} commit")
    _oid(value["tree"], f"{label} tree")


def _verify_object(root, pin, label):
    commit = pin["commit"]
    if _git(root, "cat-file", "-t", commit).strip() != b"commit":
        raise ValueError(f"{label} commit must be a Git commit object")
    tree = (
        _git(root, "rev-parse", "--verify", f"{commit}^{{tree}}")
        .decode("ascii")
        .strip()
    )
    if tree != pin["tree"]:
        raise ValueError(f"{label} tree does not match its local Git commit")


def _verify_train(pin, train, label):
    _object_pin(pin, label)
    if pin["repository"] != UPSTREAM:
        raise ValueError(f"{label} upstream repository must be {UPSTREAM}")
    if pin["tracking_ref"] != TRAINS[train]:
        raise ValueError(f"{label} must track Mozilla {train} in {TRAINS[train]}")


def _read_pin(runtime, commit, label):
    manifest = json.loads(_git(runtime, "cat-file", "blob", f"{commit}:{PIN_PATH}"))
    if manifest["schema_version"] != 1 or not isinstance(manifest["upstream"], dict):
        raise ValueError(f"{label} has an invalid Runtime upstream manifest")
    return manifest["upstream"]


def _groups(path):
    normalized = path.casefold()
    return [
        name
        for name, roots in REVIEW_PATHS.items()
        if any(
            normalized == root or normalized.startswith(root + "/") for root in roots
        )
    ]


def _changes(git_root, old, new):
    # Disable rename detection so both the deleted protected source and the
    # new destination remain visible even when Git cannot pair a rename.
    raw = _git(
        git_root,
        "diff",
        "--name-status",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--no-relative",
        "-z",
        old,
        new,
        "--",
    )
    if not raw:
        return []
    fields = raw.split(b"\0")
    if fields[-1] != b"" or len(fields) % 2 != 1:
        raise ValueError("unexpected Git path change record")
    return [
        (status.decode("ascii"), os.fsdecode(path))
        for status, path in zip(fields[:-1:2], fields[1:-1:2], strict=True)
    ]


def _patch_targets(runtime, patch):
    # Git's --numstat mode only parses the patch. It reports rename
    # destinations, so also read the original rename/copy headers.
    raw = _git(runtime, "apply", "--numstat", "-z", "-", payload=patch)
    targets = {
        os.fsdecode(line.split(b"\t", 2)[2]) for line in raw.split(b"\0") if line
    }
    for line in patch.splitlines():
        for prefix in (b"rename from ", b"copy from "):
            if line.startswith(prefix):
                old_path = line[len(prefix) :]
                if old_path.startswith(b'"'):
                    raise ValueError(
                        "quoted original patch target requires manual review"
                    )
                targets.add(os.fsdecode(old_path))
    return sorted(targets)


def _review_paths(runtime, base, overlay, source_changes, overlay_changes):
    findings = []
    for origin, changes in (("upstream", source_changes), ("overlay", overlay_changes)):
        for status, path in changes:
            categories = _groups(path)
            if categories:
                findings.append({
                    "origin": origin,
                    "path": path,
                    "status": status,
                    "categories": categories,
                })
            if (
                origin != "overlay"
                or not path.startswith(".github/patches/")
                or not path.endswith((".patch", ".diff"))
            ):
                continue
            # A deleted hunk or a replaced patch can remove a protected
            # behavior. Inspect targets in both versions of the patch.
            snapshots = []
            if status != "A":
                snapshots.append(("base", base))
            if status != "D":
                snapshots.append(("candidate", overlay))
            for side, commit in snapshots:
                try:
                    patch = _git(runtime, "cat-file", "blob", f"{commit}:{path}")
                    targets = _patch_targets(runtime, patch)
                except (ValueError, IndexError):
                    findings.append({
                        "origin": "patch-target",
                        "path": path,
                        "side": side,
                        "categories": ["protection"],
                        "reason": "unresolved patch targets require manual review",
                    })
                    continue
                for target in targets:
                    categories = _groups(target)
                    if categories:
                        findings.append({
                            "origin": "patch-target",
                            "path": target,
                            "patch": path,
                            "side": side,
                            "categories": categories,
                        })
    return findings


def preflight(runtime, source, train, plan):
    """Report candidate identity and required review without preparing a proposal."""
    if train not in TRAINS:
        raise ValueError("explicit train must be release or beta")
    plan = _fields(
        plan, ("schema_version", "expected", "observed", "overlay"), "preflight plan"
    )
    if plan["schema_version"] != 1:
        raise ValueError("unsupported preflight schema version")
    for label in ("expected", "observed"):
        snapshot = _fields(plan[label], ("runtime_base", "upstream"), label)
        runtime_base = _fields(
            snapshot["runtime_base"], ("ref", "commit", "tree"), f"{label} Runtime base"
        )
        source_pin = _fields(
            snapshot["upstream"],
            ("repository", "tracking_ref", "commit", "tree"),
            f"{label} upstream",
        )
        _object_pin(runtime_base, f"{label} Runtime base")
        if not isinstance(runtime_base["ref"], str) or not runtime_base[
            "ref"
        ].startswith("refs/heads/"):
            raise ValueError(f"{label} Runtime base ref must be a branch ref")
        _git(runtime, "check-ref-format", runtime_base["ref"])
        _verify_train(source_pin, train, f"{label} upstream")

    base = plan["expected"]["runtime_base"]
    intended = plan["expected"]["upstream"]
    if plan["observed"]["runtime_base"] != base:
        raise ValueError("Runtime base ref, commit or tree drifted since approval")
    if plan["observed"]["upstream"] != intended:
        raise ValueError(
            "upstream ref, commit or tree differs from the approved source"
        )

    head = (
        _git(runtime, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    )
    if head != base["commit"]:
        raise ValueError("Runtime checkout differs from the approved base")
    _verify_object(runtime, base, "Runtime base")
    recorded = _read_pin(runtime, head, "Runtime base")
    _verify_train(recorded, train, "Runtime base upstream pin")
    _verify_object(source, recorded, "recorded upstream")
    _verify_object(source, intended, "upstream")

    commit = intended["commit"]
    version = (
        _git(source, "cat-file", "blob", f"{commit}:browser/config/version.txt")
        .decode("ascii")
        .strip()
    )
    display = (
        _git(source, "cat-file", "blob", f"{commit}:browser/config/version_display.txt")
        .decode("ascii")
        .strip()
    )
    if re.fullmatch(VERSION, version) is None or (
        display != version
        and (
            train != "beta"
            or re.fullmatch(re.escape(version) + r"b[1-9][0-9]*", display) is None
        )
    ):
        raise ValueError(
            "upstream Gecko version or display version is invalid for the train"
        )

    overlay = plan["overlay"]
    overlay_commit = None
    overlay_changes = []
    if overlay is not None:
        _fields(overlay, ("commit", "tree"), "overlay candidate")
        _object_pin(overlay, "overlay candidate")
        _verify_object(runtime, overlay, "overlay candidate")
        overlay_commit = overlay["commit"]
        headers = _git(runtime, "cat-file", "commit", overlay_commit).split(b"\n\n", 1)[
            0
        ]
        parents = [
            line[7:].decode("ascii")
            for line in headers.splitlines()
            if line.startswith(b"parent ")
        ]
        if parents != [head]:
            raise ValueError(
                "overlay candidate must have the approved Runtime base as its only parent"
            )
        overlay_pin = _read_pin(runtime, overlay_commit, "overlay candidate")
        _verify_train(overlay_pin, train, "overlay candidate pin")
        if (
            any(overlay_pin[key] != value for key, value in intended.items())
            or overlay_pin.get("version") != version
        ):
            raise ValueError(
                "overlay candidate pin differs from the approved upstream source"
            )
        overlay_changes = _changes(runtime, head, overlay_commit)

    source_changes = _changes(source, recorded["commit"], commit)
    review = _review_paths(
        runtime, head, overlay_commit, source_changes, overlay_changes
    )
    outcome = "review-required" if review else "proposal-only"
    if recorded["commit"] == commit and not overlay_changes:
        outcome = "skip"
    return {
        "schema_version": 1,
        "outcome": outcome,
        "train": train,
        "runtime_base": base,
        "recorded_upstream": recorded,
        "upstream": dict(intended, version=version, display_version=display),
        "overlay": overlay,
        "changes": {"upstream": len(source_changes), "overlay": len(overlay_changes)},
        "review": review,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", choices=TRAINS, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, default=Path.cwd())
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        result = preflight(args.runtime, args.source or args.runtime, args.train, plan)
    except (KeyError, TypeError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 2 if result["outcome"] == "review-required" else 0


if __name__ == "__main__":
    raise SystemExit(main())
