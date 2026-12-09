# SPDX-License-Identifier: MPL-2.0

import argparse
import json
import os
import subprocess
from configparser import ConfigParser
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime_channel_manifest import FLAVOR_TRAINS, match, positive_id
from verify_full_version import verify_full_version

MARKER = "FLOORP_NATIVE_CHANNEL "
PROBE = """const { AppConstants } = ChromeUtils.importESModule("resource://gre/modules/AppConstants.sys.mjs");
print("FLOORP_NATIVE_CHANNEL " + JSON.stringify([
  AppConstants.MOZ_UPDATE_CHANNEL,
  Services.prefs.getDefaultBranch("").getCharPref("app.update.channel", "")
]));"""


def verify_native_product(output, application_ini, flavor, build_id):
    if flavor not in FLAVOR_TRAINS:
        raise ValueError("Invalid Runtime flavor")
    channel = "release" if flavor == "stable" else flavor
    records = [
        line[len(MARKER) :] for line in output.splitlines() if line.startswith(MARKER)
    ]
    if len(records) != 1 or json.loads(records[0]) != [channel, channel]:
        raise ValueError(f"Native Runtime update channel does not match {channel}")

    config = ConfigParser(interpolation=None)
    config.read_string(application_ini)
    profile = "Floorp" if flavor == "stable" else f"Floorp-{flavor.title()}"
    remoting = "floorp" if flavor == "stable" else f"floorp-{flavor}"
    expected = {
        "BuildID": build_id,
        "Name": "Floorp",
        "Vendor": "Ablaze",
        "Profile": profile,
        "RemotingName": remoting,
    }
    for key, value in expected.items():
        if config.get("App", key, fallback=None) != value:
            raise ValueError(
                f"Runtime application.ini {key} does not match expected identity"
            )
    return channel


def main():
    parser = argparse.ArgumentParser(
        description="Verify a native nonpublishing Linux Runtime"
    )
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--flavor", choices=FLAVOR_TRAINS, required=True)
    parser.add_argument("--expected-build-id", required=True)
    parser.add_argument("--artifact-id", type=int, required=True)
    parser.add_argument("--artifact-digest", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        if os.uname().sysname != "Linux" or os.uname().machine != "x86_64":
            raise ValueError("This proof requires a native Linux x86_64 runner")
        artifact_id = positive_id(args.artifact_id, "artifact ID")
        digest = match(args.artifact_digest, r"sha256:[0-9a-f]{64}", "artifact digest")
        binary = args.binary.resolve(strict=True)
        with TemporaryDirectory(prefix="floorp-runtime-identity-") as directory:
            env = dict(os.environ)
            env.pop("XUL_APP_FILE", None)
            for role in ("CACHE", "CONFIG", "DATA", "STATE"):
                env[f"XDG_{role}_HOME"] = str(Path(directory) / role.lower())
            env.update(MOZ_HEADLESS="1", MOZ_DISABLE_NONLOCAL_CONNECTIONS="1")
            version = subprocess.run(
                [binary, "--full-version"],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
                cwd=directory,
                env=env,
            )
            full_version = verify_full_version(version.stdout, args.expected_build_id)
            result = subprocess.run(
                [binary, "--xpcshell", "-e", PROBE],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
                cwd=directory,
                env=env,
            )
        channel = verify_native_product(
            result.stdout,
            binary.with_name("application.ini").read_text(encoding="utf-8"),
            args.flavor,
            full_version.application_build_id,
        )
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(
                {
                    "platform": "Linux",
                    "arch": "x86_64",
                    "artifact_id": artifact_id,
                    "artifact_digest": digest,
                    "observed_build_id": full_version.application_build_id,
                    "observed_update_channel": channel,
                },
                file,
                indent=2,
            )
            file.write("\n")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
