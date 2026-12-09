# SPDX-License-Identifier: MPL-2.0

import argparse
import json
import re
import shutil
from pathlib import Path

from runtime_channel_manifest import FLAVOR_TRAINS


def configure_validation_product(
    mozconfig, branding_root, flavor, upstream_ref, *, platform="linux"
):
    train = {"refs/heads/release": "release", "refs/heads/beta": "beta"}.get(
        upstream_ref
    )
    if train not in FLAVOR_TRAINS.get(flavor, ()):
        raise ValueError("Runtime product flavor does not match the upstream train")
    if platform not in ("linux", "mac", "windows"):
        raise ValueError("Invalid Runtime validation platform")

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
        app_name = f"floorp-{flavor}" if platform == "windows" else "floorp"
        settings = {
            "MOZ_APP_DISPLAYNAME": f"Floorp {suffix}",
            "MOZ_APP_NAME": app_name,
            "MOZ_APP_REMOTINGNAME": f"floorp-{flavor}",
            "MOZ_MACBUNDLE_ID": f"Floorp{suffix}",
        }
        configure = destination / "configure.sh"
        # Gecko parses these assignments and rejects repeated definitions.
        lines = [
            line
            for line in configure.read_text(encoding="utf-8").splitlines()
            if line.split("=", 1)[0].strip() not in settings
        ]
        lines.extend(f'{name}="{value}"' for name, value in settings.items())
        configure.write_bytes(("\n".join(lines) + "\n").encode())
        config.append(f"export FLOORP_RUNTIME_APP_PROFILE=Floorp-{suffix}")
        if platform == "windows":
            config = [
                line
                for line in config
                if not re.match(r"\s*ac_add_options\s+--with-app-name(?:\s|=|$)", line)
            ]
            config.append(f"ac_add_options --with-app-name={app_name}")
            configure_windows_installer(destination / "branding.nsi", flavor)
        branding = destination

    mozconfig.write_bytes(("\n".join(config) + "\n").encode())
    return branding


def configure_windows_installer(path, flavor):
    product = f"Ablaze Floorp {flavor.title()}"
    settings = {
        "BrandFullNameInternal": product,
        "BrandFullName": product,
        "Channel": flavor,
        "URLStubDownloadX86": "",
        "URLStubDownloadAMD64": "",
        "URLStubDownloadAArch64": "",
        "URLManualDownload": "",
        "FLOORP_EXPERIMENTAL_WIN_INSTALLER": None,
    }
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        define = re.match(r"\s*!define\s+(\w+)\b", line)
        if not define or define[1] not in settings:
            lines.append(line)
    lines.extend(
        f'!define {key} "{value}"' if value is not None else f"!define {key}"
        for key, value in settings.items()
    )
    path.write_bytes(("\n".join(lines) + "\n").encode())


def main():
    parser = argparse.ArgumentParser(
        description="Configure a nonpublishing Runtime product"
    )
    parser.add_argument("--mozconfig", type=Path, required=True)
    parser.add_argument("--branding-root", type=Path, required=True)
    parser.add_argument("--upstream-pin", type=Path, required=True)
    parser.add_argument("--flavor", choices=FLAVOR_TRAINS, required=True)
    parser.add_argument(
        "--platform", choices=("linux", "mac", "windows"), required=True
    )
    args = parser.parse_args()
    try:
        pin = json.loads(args.upstream_pin.read_text(encoding="utf-8"))
        print(
            configure_validation_product(
                args.mozconfig,
                args.branding_root,
                args.flavor,
                pin["upstream"]["tracking_ref"],
                platform=args.platform,
            ).as_posix()
        )
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
