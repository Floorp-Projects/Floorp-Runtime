# SPDX-License-Identifier: MPL-2.0

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from upstream_train_preflight import preflight

MOZILLA = "mozilla-firefox/firefox"
BAD = "a" * 40


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], stderr=subprocess.PIPE, text=True
    ).strip()


def save(root, path, content):
    path = root / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def commit(root, message):
    git(root, "add", "--all")
    git(
        root,
        "-c",
        "user.name=Offline test",
        "-c",
        "user.email=test@example.test",
        "commit",
        "-qm",
        message,
    )
    return {
        "commit": git(root, "rev-parse", "HEAD"),
        "tree": git(root, "rev-parse", "HEAD^{tree}"),
    }


def upstream(pin, train):
    return dict(pin, repository=MOZILLA, tracking_ref=f"refs/heads/{train}")


def pin_runtime(root, source, version="162.0"):
    save(
        root,
        ".github/runtime-upstream.json",
        json.dumps({
            "schema_version": 1,
            "upstream": dict(source, version=version, tag=None),
        }),
    )


class UpstreamTrainPreflightTest(unittest.TestCase):
    def fixture(self, train="release"):
        temp = tempfile.TemporaryDirectory(prefix="upstream-train-fixture-")
        self.addCleanup(temp.cleanup)
        runtime, source = Path(temp.name) / "runtime", Path(temp.name) / "upstream"
        for repo in (runtime, source):
            repo.mkdir()
            git(repo, "init", "-q", "--initial-branch", "main")
        version = "162.0" if train == "release" else "163.0"
        display = version if train == "release" else version + "b2"
        save(source, "browser/config/version.txt", version + "\n")
        save(source, "browser/config/version_display.txt", display + "\n")
        save(
            source,
            "toolkit/mozapps/update/UpdateService.sys.mjs",
            "previous protected source\n",
        )
        recorded = upstream(commit(source, f"old {train}"), train)
        pin_runtime(runtime, recorded, version)
        save(runtime, "README.md", "runtime contents\n")
        base = dict(commit(runtime, f"runtime {train} base"), ref="refs/heads/main")
        return runtime, source, base, recorded

    def plan(self, base, source, overlay=None):
        expectation = {"runtime_base": base, "upstream": source}
        return {
            "schema_version": 1,
            "expected": copy.deepcopy(expectation),
            "observed": copy.deepcopy(expectation),
            "overlay": overlay,
        }

    def test_release_inputs_require_review_on_their_own(self):
        for path, category in (
            ("tools/update-packaging/make_full_update.sh", "MAR"),
            ("build/update-settings.ini", "MAR"),
            (".taskcluster.yml", "protection"),
            (".cron.yml", "protection"),
        ):
            with self.subTest(path=path):
                runtime, source, base, _ = self.fixture()
                save(source, path, "changed release input\n")
                incoming = upstream(commit(source, path), "release")
                report = preflight(runtime, source, "release", self.plan(base, incoming))
                self.assertEqual(report["outcome"], "review-required")
                self.assertIn(category, report["review"][0]["categories"])

    def test_local_git_uses_portable_offline_options(self):
        runtime, source, base, recorded = self.fixture()
        run = subprocess.run

        def local_only(command, **kwargs):
            self.assertNotIn("--no-lazy-fetch", command)
            self.assertEqual(kwargs["env"]["GIT_NO_LAZY_FETCH"], "1")
            self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            return run(command, **kwargs)

        with patch("upstream_train_preflight.subprocess.run", local_only):
            report = preflight(runtime, source, "release", self.plan(base, recorded))
        self.assertEqual(report["outcome"], "skip")

    def test_same_release_is_noop_and_ordinary_same_train_change_is_proposal_only(self):
        runtime, source, base, recorded = self.fixture()
        initial = preflight(runtime, source, "release", self.plan(base, recorded))
        self.assertEqual(initial["outcome"], "skip")
        self.assertEqual(initial["recorded_upstream"]["commit"], recorded["commit"])
        save(source, "docs/shape.md", "ordinary upstream docs\n")
        incoming = upstream(commit(source, "docs"), "release")
        report = preflight(runtime, source, "release", self.plan(base, incoming))
        self.assertEqual(report["outcome"], "proposal-only")
        self.assertEqual(report["upstream"]["commit"], incoming["commit"])
        self.assertEqual(report["upstream"]["tree"], incoming["tree"])
        self.assertEqual(report["runtime_base"], base)
        self.assertEqual(report["changes"], {"upstream": 1, "overlay": 0})
        self.assertEqual(report["review"], [])
        self.assertEqual(git(runtime, "status", "--porcelain"), "")
        self.assertEqual(git(source, "status", "--porcelain"), "")

    def test_accepts_same_beta_train_and_reports_numeric_and_display_version(self):
        runtime, source, base, _ = self.fixture("beta")
        save(source, "browser/config/version_display.txt", "163.0b3\n")
        incoming = upstream(commit(source, "display beta 3"), "beta")
        report = preflight(runtime, source, "beta", self.plan(base, incoming))
        self.assertEqual(report["upstream"]["version"], "163.0")
        self.assertEqual(report["upstream"]["display_version"], "163.0b3")
        self.assertEqual(report["upstream"]["tracking_ref"], "refs/heads/beta")
        self.assertEqual(report["outcome"], "proposal-only")

    def test_rejects_train_switch_even_if_incoming_beta_snapshot_is_exact(self):
        runtime, source, base, _ = self.fixture()
        save(source, "browser/config/version_display.txt", "162.0b4\n")
        incoming = upstream(commit(source, "beta"), "beta")
        with self.assertRaisesRegex(ValueError, "Runtime base.*track.*beta"):
            preflight(runtime, source, "beta", self.plan(base, incoming))
        with self.assertRaisesRegex(ValueError, "upstream.*track.*release"):
            preflight(runtime, source, "release", self.plan(base, incoming))

    def test_rejects_wrong_or_changed_identity_and_git_object_type(self):
        runtime, source, base, recorded = self.fixture()
        for field, changed in [
            ("repository", "fork/firefox"),
            ("tracking_ref", "refs/heads/main"),
            ("commit", BAD),
            ("tree", BAD),
        ]:
            plan = self.plan(base, recorded)
            plan["observed"]["upstream"][field] = changed
            with self.subTest(field=field), self.assertRaisesRegex(
                ValueError, "upstream"
            ):
                preflight(runtime, source, "release", plan)
        wrong = dict(recorded, tree=BAD)
        with self.assertRaisesRegex(ValueError, "upstream.*tree"):
            preflight(runtime, source, "release", self.plan(base, wrong))
        tree_as_commit = dict(recorded, commit=recorded["tree"])
        with self.assertRaisesRegex(ValueError, "commit"):
            preflight(runtime, source, "release", self.plan(base, tree_as_commit))

    def test_rejects_stale_main_observation_or_runtime_checkout(self):
        runtime, source, base, recorded = self.fixture()
        stale = self.plan(base, recorded)
        stale["observed"]["runtime_base"]["commit"] = BAD
        with self.assertRaisesRegex(ValueError, "Runtime base.*drift"):
            preflight(runtime, source, "release", stale)
        save(runtime, "README.md", "runtime changed after read\n")
        commit(runtime, "new main")
        with self.assertRaisesRegex(ValueError, "Runtime checkout.*approved base"):
            preflight(runtime, source, "release", self.plan(base, recorded))

    def test_protected_upstream_rename_and_overlay_patch_target_require_review(self):
        runtime, source, base, _ = self.fixture()
        save(source, "ordinary.cpp", "previous protected source\n")
        (source / "toolkit/mozapps/update/UpdateService.sys.mjs").unlink()
        save(source, "tools/signing/update.py", "new signing source\n")
        incoming = upstream(commit(source, "rename and signing"), "release")

        pin_runtime(runtime, incoming)
        save(
            runtime,
            ".github/patches/upstream/opaque.patch",
            "diff --git a/modules/libmar/archive.h b/archive.h\n"
            "similarity index 100%\n"
            "rename from modules/libmar/archive.h\n"
            "rename to archive.h\n",
        )
        save(runtime, ".github/qa/source-policy.json", "{}\n")
        overlay = commit(runtime, "review-only overlay candidate")
        git(runtime, "checkout", "-q", "--detach", base["commit"])
        result = preflight(
            runtime, source, "release", self.plan(base, incoming, overlay)
        )
        self.assertEqual(result["outcome"], "review-required")
        review = {
            (item["origin"], item["path"]): item["categories"]
            for item in result["review"]
        }
        self.assertIn(
            "updater",
            review["upstream", "toolkit/mozapps/update/UpdateService.sys.mjs"],
        )
        self.assertIn("signing", review["upstream", "tools/signing/update.py"])
        self.assertIn("protection", review["overlay", ".github/qa/source-policy.json"])
        self.assertIn("MAR", review["patch-target", "modules/libmar/archive.h"])
        self.assertEqual(result["overlay"], overlay)
        self.assertEqual(git(runtime, "rev-parse", "HEAD"), base["commit"])

    def test_rejects_overlay_with_stale_parent_or_different_train_pin(self):
        runtime, source, base, recorded = self.fixture()
        pin_runtime(runtime, dict(recorded, tracking_ref="refs/heads/beta"))
        wrong_pin = commit(runtime, "wrong train")
        save(runtime, "README.md", "stacked on wrong parent\n")
        wrong_parent = commit(runtime, "stale parent")
        git(runtime, "checkout", "-q", "--detach", base["commit"])
        with self.assertRaisesRegex(ValueError, "overlay candidate.*track"):
            preflight(runtime, source, "release", self.plan(base, recorded, wrong_pin))
        with self.assertRaisesRegex(ValueError, "overlay candidate.*parent"):
            preflight(
                runtime, source, "release", self.plan(base, recorded, wrong_parent)
            )

    def test_cli_reports_protected_changes_and_exits_with_review_required_status(self):
        runtime, source, base, _ = self.fixture()
        save(source, "tools/signing/verify.py", "changed signing verification\n")
        incoming = upstream(commit(source, "protected signing"), "release")
        plan = runtime.parent / "plan.json"
        plan.write_text(json.dumps(self.plan(base, incoming)), encoding="utf-8")
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(__file__).with_name("upstream_train_preflight.py")),
                "--train",
                "release",
                "--runtime",
                str(runtime),
                "--source",
                str(source),
                "--plan",
                str(plan),
            ],
            capture_output=True,
            check=False,
        )
        self.assertEqual(json.loads(result.stdout)["outcome"], "review-required")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(git(runtime, "rev-parse", "HEAD"), base["commit"])


if __name__ == "__main__":
    unittest.main()
