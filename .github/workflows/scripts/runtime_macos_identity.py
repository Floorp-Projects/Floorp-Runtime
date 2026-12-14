# SPDX-License-Identifier: MPL-2.0

import argparse
import plistlib
from pathlib import Path

LEGACY_IDS = {
    "updater": "org.mozilla.updater",
    "dmgInstallHelper": "org.mozilla.dmgInstallHelper",
}
UPDATER = ("updater",)
DMG_HELPER = ("dmgInstallHelper",)
BOTH = UPDATER + DMG_HELPER
HELPER_SOURCES = {
    "browser/app/moz.build": BOTH,
    "browser/installer/allowed-dupes.mn": UPDATER,
    "build/moz.configure/update-programs.configure": BOTH,
    "python/mozbuild/mozbuild/artifacts.py": BOTH,
    "toolkit/mozapps/dmgInstallHelper/Info.plist.in": DMG_HELPER,
    "toolkit/mozapps/dmgInstallHelper/Launchd.plist": DMG_HELPER,
    "toolkit/mozapps/dmgInstallHelper/dmgInstallHelper.mm": DMG_HELPER,
    "toolkit/mozapps/dmgInstallHelper/moz.build": DMG_HELPER,
    "toolkit/mozapps/update/common/elevation_type.cpp": UPDATER,
    "toolkit/mozapps/update/common/updatecommon.cpp": UPDATER,
    "toolkit/mozapps/update/tests/data/xpcshellUtilsAUS.js": UPDATER,
    "toolkit/mozapps/update/tests/gtest/ElevationTypeTests.cpp": UPDATER,
    "toolkit/mozapps/update/updater/Launchd.plist": UPDATER,
    "toolkit/mozapps/update/updater/UpdaterHelperProtocol.h": UPDATER,
    "toolkit/mozapps/update/updater/macbuild/Contents/Info.plist.in": UPDATER,
    "toolkit/mozapps/update/updater/moz.build": UPDATER,
    "toolkit/mozapps/update/updater/updater-xpcshell/moz.build": UPDATER,
    "toolkit/xre/MacLaunchHelper.mm": UPDATER,
    "toolkit/xre/MacRunFromDmgUtils.mm": DMG_HELPER,
    "toolkit/xre/nsCommandLineServiceMac.mm": UPDATER,
    "toolkit/xre/nsUpdateDriver.h": UPDATER,
    "toolkit/xre/test/marionette/test_relaunch_dock_overlap.py": UPDATER,
}


def helper_ids(flavor):
    if flavor == "stable":
        return LEGACY_IDS.copy()
    if flavor not in ("daylight", "starlight"):
        raise ValueError("unsupported macOS Runtime product")
    return {role: f"app.floorp.Floorp{flavor.title()}.{role}" for role in LEGACY_IDS}


def configure_macos_helpers(source, flavor):
    ids = helper_ids(flavor)
    if flavor == "stable":
        return ids
    outputs = {}
    for name, roles in HELPER_SOURCES.items():
        path = source / name
        content = path.read_bytes()
        # Stage all changes before writing. A branch with shifted Gecko identity
        # sources requires review rather than producing a partly renamed build.
        for role, legacy in LEGACY_IDS.items():
            original = legacy.encode("ascii")
            if (original in content) != (role in roles):
                raise ValueError(f"unexpected macOS helper source in {name}")
            if role in roles:
                content = content.replace(original, ids[role].encode("ascii"))
        outputs[path] = content
    for path, content in outputs.items():
        path.write_bytes(content)
    return ids


def verify_macos_bundle(app, flavor):
    ids = helper_ids(flavor)
    suffix = "" if flavor == "stable" else flavor.title()
    bundle_id = f"app.floorp.Floorp{suffix}"
    contents = app / "Contents"
    updater = contents / "MacOS/updater.app/Contents"
    with (contents / "Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if info.get("CFBundleIdentifier") != bundle_id:
        raise ValueError("unexpected Floorp macOS app bundle ID")
    if set(info.get("SMPrivilegedExecutables", {})) != set(ids.values()):
        raise ValueError("unexpected set of macOS privileged helpers")
    with (updater / "Info.plist").open("rb") as stream:
        updater_info = plistlib.load(stream)
    if any(
        updater_info.get(key) != ids["updater"]
        for key in (
            "CFBundleIdentifier",
            "CFBundleExecutable",
        )
    ):
        raise ValueError("unexpected macOS updater bundle or executable ID")
    helpers = [
        contents / "Library/LaunchServices" / identity for identity in ids.values()
    ]
    helpers.append(updater / "MacOS" / ids["updater"])
    if not all(path.is_file() and not path.is_symlink() for path in helpers):
        raise ValueError("macOS bundle is missing a named product helper executable")
    return bundle_id, ids, helpers


def main():
    parser = argparse.ArgumentParser(
        description="Isolate macOS helper identities for a private Runtime"
    )
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--flavor", choices=("stable", "daylight", "starlight"), required=True
    )
    args = parser.parse_args()
    try:
        ids = configure_macos_helpers(args.source, args.flavor)
        print(f"macOS updater ID: {ids['updater']}")
        print(f"macOS disk-image helper ID: {ids['dmgInstallHelper']}")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
