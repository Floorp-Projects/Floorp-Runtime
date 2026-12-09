# SPDX-License-Identifier: MPL-2.0

import argparse
import json
import re
import shutil
from pathlib import Path

from runtime_channel_manifest import FLAVOR_TRAINS


def configure_validation_product(mozconfig, branding_root, flavor, upstream_ref):
    train = {"refs/heads/release": "release", "refs/heads/beta": "beta"}.get(
        upstream_ref
    )
    if train not in FLAVOR_TRAINS.get(flavor, ()):
        raise ValueError("Runtime product flavor does not match the upstream train")

    channel = "release" if flavor == "stable" else flavor
    branding = branding_root / "floorp-official"
    config = [
        line
        for line in mozconfig.read_text(encoding="utf-8").splitlines()
        if not re.fullmatch(
            r"\s*ac_add_options\s+--enable-update-channel(?:\s|=).*", line
        )
        and not line.startswith("export FLOORP_RUNTIME_APP_PROFILE=")
    ]
    config.append(f"ac_add_options --enable-update-channel={channel}")
    if flavor != "stable":
        suffix = flavor.title()
        if flavor == "daylight":
            branding = branding_root / "floorp-daylight"
        destination = branding_root / f"floorp-{flavor}-validation"
        shutil.copytree(branding, destination, dirs_exist_ok=True)
        with (destination / "configure.sh").open("a", encoding="utf-8") as output:
            output.write(
                f'\nMOZ_APP_DISPLAYNAME="Floorp {suffix}"\n'
                f'MOZ_APP_NAME="floorp"\n'
                f'MOZ_APP_REMOTINGNAME="floorp-{flavor}"\n'
                f'MOZ_MACBUNDLE_ID="Floorp{suffix}"\n'
            )
        config.append(f"export FLOORP_RUNTIME_APP_PROFILE=Floorp-{suffix}")
        branding = destination

    mozconfig.write_bytes(("\n".join(config) + "\n").encode())
    return branding


def main():
    parser = argparse.ArgumentParser(
        description="Configure a nonpublishing Runtime product"
    )
    parser.add_argument("--mozconfig", type=Path, required=True)
    parser.add_argument("--branding-root", type=Path, required=True)
    parser.add_argument("--upstream-pin", type=Path, required=True)
    parser.add_argument("--flavor", choices=FLAVOR_TRAINS, required=True)
    args = parser.parse_args()
    try:
        pin = json.loads(args.upstream_pin.read_text(encoding="utf-8"))
        print(
            configure_validation_product(
                args.mozconfig,
                args.branding_root,
                args.flavor,
                pin["upstream"]["tracking_ref"],
            ).as_posix()
        )
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
