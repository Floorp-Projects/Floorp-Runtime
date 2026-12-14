# SPDX-License-Identifier: MPL-2.0

import argparse
import json
import os
import platform
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime_channel_manifest import FLAVOR_TRAINS, match, positive_id
from runtime_macos_identity import verify_macos_bundle
from verify_full_version import verify_full_version
from verify_runtime_product import PROBE, verify_native_product


@contextmanager
def product_sandbox():
    temporary = TemporaryDirectory(prefix="floorp-macos-product-")
    sandbox = Path(temporary.name)
    try:
        yield sandbox
    finally:
        try:
            temporary.cleanup()
        except PermissionError as error:
            # macOS may protect Downloads inside the disposable runner's HOME.
            # Never suppress errors from the product checks or DMG detach.
            if (
                os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
                or error.filename != str(sandbox / "home" / "Downloads")
            ):
                raise
            print(
                "::warning::Temporary HOME/Downloads cleanup denied on hosted macOS",
                file=sys.stderr,
            )


def main():
    parser = argparse.ArgumentParser(
        description="Verify a private native macOS Runtime artifact"
    )
    parser.add_argument("--dmg", type=Path, required=True)
    parser.add_argument("--arch", choices=("x86_64", "aarch64"), required=True)
    parser.add_argument("--flavor", choices=FLAVOR_TRAINS, required=True)
    parser.add_argument("--expected-build-id", required=True)
    parser.add_argument("--artifact-id", type=int, required=True)
    parser.add_argument("--artifact-digest", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        expected = "arm64" if args.arch == "aarch64" else args.arch
        if platform.system() != "Darwin" or platform.machine() != expected:
            raise ValueError(f"expected a native macOS {expected} verifier")
        artifact_id = positive_id(args.artifact_id, "artifact ID")
        digest = match(args.artifact_digest, r"sha256:[0-9a-f]{64}", "artifact digest")
        with product_sandbox() as sandbox:
            mount = sandbox / "mount"
            mount.mkdir()
            subprocess.run(
                [
                    "/usr/bin/hdiutil",
                    "attach",
                    "-readonly",
                    "-nobrowse",
                    "-mountpoint",
                    str(mount),
                    str(args.dmg.resolve(strict=True)),
                ],
                check=True,
                timeout=90,
            )
            try:
                apps = list(mount.glob("*.app"))
                if len(apps) != 1:
                    raise ValueError("expected one product app on the disk image")
                source = apps[0]
                if not source.is_dir() or source.is_symlink():
                    raise ValueError("expected a regular app directory on the disk image")
                app = sandbox / source.name
                subprocess.run(
                    ["/usr/bin/ditto", source, app], check=True, timeout=180
                )
                subprocess.run(
                    ["/usr/bin/diff", "-qr", source, app], check=True, timeout=180
                )
            finally:
                subprocess.run(
                    ["/usr/bin/hdiutil", "detach", str(mount)], check=True, timeout=90
                )

            bundle_id, helper_ids, helpers = verify_macos_bundle(app, args.flavor)
            binary = app / "Contents/MacOS/floorp"
            for path in [binary, *helpers]:
                slices = subprocess.check_output(
                    ["/usr/bin/lipo", "-archs", path], text=True
                ).split()
                if set(slices) != {"arm64", "x86_64"}:
                    raise ValueError(
                        f"macOS runtime binary is not universal: {path.name}"
                    )

            env = os.environ.copy()
            for name in ("XUL_APP_FILE", "GH_TOKEN", "GITHUB_TOKEN"):
                env.pop(name, None)
            home = sandbox / "home"
            home.mkdir()
            env.update(
                HOME=str(home),
                CFFIXED_USER_HOME=str(home),
                MOZ_HEADLESS="1",
                MOZ_DISABLE_NONLOCAL_CONNECTIONS="1",
            )
            print("Checking staged --full-version", flush=True)
            version = subprocess.check_output(
                [binary, "--full-version"],
                cwd=sandbox,
                env=env,
                text=True,
                timeout=120,
            )
            full_version = verify_full_version(version, args.expected_build_id)
            print("Checking staged --xpcshell", flush=True)
            observation = subprocess.check_output(
                [binary, "--xpcshell", "-e", PROBE],
                cwd=sandbox,
                env=env,
                text=True,
                timeout=120,
            )
            app_ini = (app / "Contents/Resources/application.ini").read_text(
                encoding="utf-8"
            )
            channel = verify_native_product(
                observation, app_ini, args.flavor, full_version.application_build_id
            )
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(
                {
                    "platform": "Darwin",
                    "arch": args.arch,
                    "artifact_id": artifact_id,
                    "artifact_digest": digest,
                    "observed_build_id": full_version.application_build_id,
                    "observed_update_channel": channel,
                    "bundle_id": bundle_id,
                    "helper_ids": helper_ids,
                },
                output,
                indent=2,
            )
            output.write("\n")
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
