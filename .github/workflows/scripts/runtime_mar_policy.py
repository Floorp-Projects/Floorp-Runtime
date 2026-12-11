# SPDX-License-Identifier: MPL-2.0

import argparse
import hashlib
import json
import re
import subprocess
from configparser import ConfigParser
from configparser import Error as ConfigError
from pathlib import Path

from runtime_channel_manifest import FLAVOR_TRAINS

CERTIFICATE_NAME = "floorp-staging-mar.der"
STAGING_VARIABLES = re.compile(
    r"\s*(?:export\s+)?(?:FLOORP_RUNTIME_STAGING_MAR|MAR_CHANNEL_ID|ACCEPTED_MAR_CHANNEL_IDS)="
)
VERIFICATION_OPTION = re.compile(
    r"\s*ac_add_options\s+--(?:enable|disable)-unverified-updates(?:\s+.*|=.*)?"
)
ARTIFACT_OPTION = re.compile(
    r"\s*ac_add_options\s+--(?:enable-artifact-builds|disable-compile-environment)(?:\s+.*|=.*)?"
)


def _staging_channel(flavor):
    if flavor not in FLAVOR_TRAINS:
        raise ValueError("invalid staging Runtime flavor")
    return f"test-floorp-{flavor}"


def _pinned_certificate(certificate, expected_sha256):
    data = certificate.read_bytes()
    if not data or hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("certificate SHA-256 differs from the approved pin")
    return data


def configure_staging_mar_trust(mozconfig, updater_source, flavor, certificate, digest):
    accepted = _staging_channel(flavor)
    certificate_data = _pinned_certificate(certificate, digest)
    lines = mozconfig.read_text(encoding="utf-8").splitlines()
    channel = "release" if flavor == "stable" else flavor
    observed_channels = [
        match.group(1)
        for line in lines
        if (
            match := re.fullmatch(
                r"\s*ac_add_options\s+--enable-update-channel=(\S+)\s*", line
            )
        )
    ]
    if observed_channels != [channel]:
        raise ValueError(f"compiled update channel must be {channel}")
    if any(ARTIFACT_OPTION.fullmatch(line) for line in lines):
        raise ValueError("staging MAR trust requires a native compile build")
    lines = [
        line
        for line in lines
        if not STAGING_VARIABLES.match(line) and not VERIFICATION_OPTION.fullmatch(line)
    ]
    lines.extend((
        "ac_add_options --disable-unverified-updates",
        f"export MAR_CHANNEL_ID={accepted}",
        f"export ACCEPTED_MAR_CHANNEL_IDS={accepted}",
        f"export FLOORP_RUNTIME_STAGING_MAR={accepted}",
    ))
    (updater_source / CERTIFICATE_NAME).write_bytes(certificate_data)
    mozconfig.write_bytes(("\n".join(lines) + "\n").encode())
    return accepted


def _native_output(updater, option):
    executable = updater.resolve(strict=True)
    result = subprocess.run(
        [executable, option],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=executable.parent,
    )
    if result.returncode != 0:
        diagnostic = result.stderr.strip() or result.stdout.strip() or "no output"
        raise ValueError(
            f"native updater {option} exited with status {result.returncode} "
            f"({diagnostic[:1000]!r})"
        )
    return result.stdout.strip()


def verify_staging_mar_artifact(
    updater, settings, platform, flavor, certificate, digest
):
    accepted = _staging_channel(flavor)
    certificate_data = _pinned_certificate(certificate, digest)
    updater_data = updater.read_bytes()
    if certificate_data not in updater_data:
        raise ValueError("native updater does not contain the approved certificate")

    settings_data = settings.read_bytes()
    if platform == "mac":
        if (accepted.encode() + b"\0") not in settings_data:
            raise ValueError(
                "UpdateSettings framework does not contain the accepted MAR channel"
            )
    elif platform in ("linux", "windows"):
        config = ConfigParser(interpolation=None)
        try:
            config.read_string(settings_data.decode("utf-8-sig"))
            actual = config["Settings"]["ACCEPTED_MAR_CHANNEL_IDS"]
        except (ConfigError, KeyError, UnicodeDecodeError) as error:
            raise ValueError(
                "missing or invalid accepted MAR channel setting"
            ) from error
        if config.defaults() or actual != accepted:
            raise ValueError(
                "update-settings.ini differs from the accepted MAR channel"
            )
    else:
        raise ValueError("unknown updater platform")

    if (
        _native_output(updater, "--floorp-staging-mar-channel")
        != f"Floorp staging MAR: '{accepted}'"
    ):
        raise ValueError(
            "native signature verification does not report the exact staging ID"
        )
    if (
        platform == "mac"
        and _native_output(updater, "--channels-allowed")
        != f"Channels Allowed: '{accepted}'"
    ):
        raise ValueError(
            "native macOS framework does not report the exact accepted MAR channel"
        )

    return {
        "platform": platform,
        "flavor": flavor,
        "accepted_mar_channel_id": accepted,
        "certificate_sha256": digest,
        "updater_sha256": hashlib.sha256(updater_data).hexdigest(),
        "settings_sha256": hashlib.sha256(settings_data).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Prepare or verify a native staging MAR policy"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    configure = commands.add_parser("configure")
    configure.add_argument("--mozconfig", type=Path, required=True)
    configure.add_argument("--updater-source", type=Path, required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--updater", type=Path, required=True)
    verify.add_argument("--settings", type=Path, required=True)
    verify.add_argument(
        "--platform", choices=("linux", "windows", "mac"), required=True
    )
    for command in (configure, verify):
        command.add_argument("--flavor", choices=FLAVOR_TRAINS, required=True)
        command.add_argument("--certificate", type=Path, required=True)
        command.add_argument("--certificate-sha256", required=True)
    args = parser.parse_args()
    try:
        if args.command == "configure":
            print(
                configure_staging_mar_trust(
                    args.mozconfig,
                    args.updater_source,
                    args.flavor,
                    args.certificate,
                    args.certificate_sha256,
                )
            )
        else:
            print(
                json.dumps(
                    verify_staging_mar_artifact(
                        args.updater,
                        args.settings,
                        args.platform,
                        args.flavor,
                        args.certificate,
                        args.certificate_sha256,
                    ),
                    indent=2,
                )
            )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
