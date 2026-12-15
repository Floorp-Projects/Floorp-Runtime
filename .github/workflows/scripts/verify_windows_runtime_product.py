# SPDX-License-Identifier: MPL-2.0

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import zipfile
from configparser import ConfigParser
from configparser import Error as ConfigError
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime_channel_manifest import FLAVOR_TRAINS, match, positive_id
from verify_full_version import validate_expected_build_id, verify_full_version
from verify_runtime_product import PROBE, verify_native_product

PACKAGE_NAME = "floorp-windows-x86_64-moz-artifact.zip"
INSTALLER_NAME = "floorp-windows-x86_64-validation-installer.exe"
APP_INI = "floorp-application.ini"
SOURCE_PROVENANCE = "runtime-source-provenance.json"
EXECUTABLES = {"floorp.exe", "floorp-daylight.exe", "floorp-starlight.exe"}
AMD64 = (0x8664, 0x20B)
I386 = (0x14C, 0x10B)
MAX_EXPANDED = 4 * 1024**3
DEVICES = re.compile(r"(?i)(CON|PRN|AUX|NUL|(?:COM|LPT)[0-9\u00b9\u00b2\u00b3])")


def file_digest(path):
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def archive_path(name):
    name = name.rstrip("/")
    if any(
        not part
        or part != part.rstrip(" .")
        or DEVICES.fullmatch(part.split(".", 1)[0])
        or any(ord(char) < 32 or char in '\\:<>"|?*' for char in part)
        for part in name.split("/")
    ):
        raise ValueError(f"Unsafe archive member: {name!r}")
    return name


def unique_path(name, seen):
    path = archive_path(name)
    folded = path.casefold()
    if folded in seen:
        raise ValueError(f"Duplicate archive member: {name!r}")
    seen.add(folded)
    return path


def zip_members(archive):
    seen = set()
    files = {}
    total = 0
    for entry in archive.infolist():
        if (
            entry.orig_filename != entry.filename
            or entry.flag_bits & 1
            or stat.S_IFMT(entry.external_attr >> 16)
            not in (0, stat.S_IFREG, stat.S_IFDIR)
        ):
            raise ValueError(f"Unsafe archive member: {entry.orig_filename!r}")
        name = unique_path(entry.filename, seen)
        if not entry.is_dir():
            total += entry.file_size
            if total > MAX_EXPANDED:
                raise ValueError("Windows artifact ZIP exceeds extraction budget")
            files[name] = entry
    return files


def copy_zip_member(archive, entry, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(entry) as data, path.open("xb") as out:
        shutil.copyfileobj(data, out, 1024**2)


def parse_installer_members(listing):
    seen = set()
    files = set()
    for raw in listing.strip().split("\n\n"):
        fields = dict(
            line.split(" = ", 1) for line in raw.splitlines() if " = " in line
        )
        if not fields:
            continue
        if "Path" not in fields or "Attributes" not in fields:
            raise ValueError("Unexpected 7-Zip installer inventory")
        if any(
            fields.get(key)
            for key in ("Symbolic Link", "Hard Link", "Alternate Stream")
        ):
            raise ValueError("Installer inventory contains a link or stream")
        name = unique_path(fields["Path"].replace("\\", "/"), seen)
        attributes = fields["Attributes"].split()
        if not attributes or fields.get("Encrypted") == "+":
            raise ValueError("Invalid installer member attributes")
        if not attributes[0].startswith("D") and fields.get("Folder") != "+":
            files.add(name)
    if not files:
        raise ValueError("Empty 7-Zip installer inventory")
    return files


def list_installer_members(seven_zip, installer):
    listing = subprocess.check_output(
        [seven_zip, "l", "-slt", "-ba", "-sccUTF-8", "--", installer],
        encoding="utf-8",
        timeout=60,
    )
    return parse_installer_members(listing)


def extract_installer_members(seven_zip, installer, destination, members):
    # NSIS packages use solid compression. Read the payload once, selecting
    # only files from the already verified inventory.
    selection = destination.parent / "members.txt"
    selection.write_text("\n".join(sorted(members)), encoding="utf-8")
    subprocess.run(
        [
            seven_zip, "x", "-spd", "-scsUTF-8", "-aos", f"-o{destination}",
            f"-i@{selection}", "--", installer,
        ],
        check=True,
        timeout=300,
        stdout=subprocess.DEVNULL,
    )


def check_pe(stream, architectures, label):
    header = stream.read(64)
    if len(header) == 64 and header[:2] == b"MZ":
        offset = struct.unpack_from("<I", header, 60)[0]
        if 64 <= offset <= 1024**2:
            stream.seek(offset)
            coff = stream.read(26)
            if len(coff) == 26 and coff[:4] == b"PE\0\0":
                machine = struct.unpack_from("<H", coff, 4)[0]
                magic = struct.unpack_from("<H", coff, 24)[0]
                if (machine, magic) in architectures:
                    return
    expected = "AMD64 PE" if architectures == (AMD64,) else "Windows PE"
    raise ValueError(f"Expected {expected} for {label}")


def reject_other_executables(names, executable):
    if any(
        name.rsplit("/", 1)[-1].casefold() in EXECUTABLES - {executable}
        for name in names
    ):
        raise ValueError("Windows product contains a foreign executable")


def verify_windows_artifact(
    archive_path,
    flavor,
    build_id,
    artifact_id,
    artifact_digest,
    scratch,
    native_probe,
    list_installer,
    extract_installer,
):
    positive_id(artifact_id, "artifact ID")
    match(artifact_digest, r"sha256:[0-9a-f]{64}", "artifact digest")
    validate_expected_build_id(build_id)
    if flavor not in FLAVOR_TRAINS:
        raise ValueError("Invalid Runtime flavor")
    if file_digest(archive_path) != artifact_digest:
        raise ValueError(
            "Windows artifact ZIP digest does not match the producer digest"
        )
    app_name = "floorp" if flavor == "stable" else f"floorp-{flavor}"
    executable = f"{app_name}.exe"
    required = (
        executable,
        "application.ini",
        "platform.ini",
        "updater.exe",
        "uninstall/helper.exe",
    )

    with TemporaryDirectory(prefix="floorp-win-identity-", dir=scratch) as directory:
        root = Path(directory)
        with zipfile.ZipFile(archive_path) as raw:
            entries = zip_members(raw)
            required_outer = {PACKAGE_NAME, INSTALLER_NAME, APP_INI, SOURCE_PROVENANCE}
            if not required_outer <= entries.keys() or any(
                not (name in required_outer or name.startswith("dist-host/"))
                for name in entries
            ):
                raise ValueError("Unexpected Windows artifact inventory")
            for name in (PACKAGE_NAME, INSTALLER_NAME, APP_INI):
                copy_zip_member(raw, entries[name], root / name)

        with zipfile.ZipFile(root / PACKAGE_NAME) as package:
            entries = zip_members(package)
            reject_other_executables(entries, executable)
            if not entries or any(
                not name.startswith(f"{app_name}/") for name in entries
            ):
                raise ValueError("Unexpected Windows Runtime package root")
            package_names = {name.removeprefix(f"{app_name}/") for name in entries}
            if not set(required) <= package_names:
                raise ValueError(
                    "Windows Runtime package is missing required binary or INI"
                )
            for name, entry in entries.items():
                copy_zip_member(package, entry, root / name)

        app = root / app_name
        for name, architectures in (
            (executable, (AMD64,)),
            ("updater.exe", (AMD64,)),
            ("uninstall/helper.exe", (I386, AMD64)),
        ):
            with app.joinpath(name).open("rb") as stream:
                check_pe(stream, architectures, name)
        platform_ini = ConfigParser(interpolation=None)
        platform_ini.read_string(
            app.joinpath("platform.ini").read_text(encoding="utf-8")
        )
        if platform_ini.get("Build", "BuildID", fallback=None) != build_id:
            raise ValueError(
                "Windows platform.ini BuildID does not match the expected BuildID"
            )

        installer = root / INSTALLER_NAME
        with installer.open("rb") as stream:
            check_pe(stream, (I386, AMD64), INSTALLER_NAME)
        members = list_installer(installer)
        reject_other_executables(members, executable)
        if members != {"setup.exe", *(f"core/{name}" for name in package_names)}:
            raise ValueError(
                "Installer inventory differs from the Windows Runtime package"
            )
        extracted = root / "installer-payload"
        extracted.mkdir()
        extract_installer(installer, extracted, members)
        with (extracted / "setup.exe").open("rb") as stream:
            check_pe(stream, (I386, AMD64), "installer setup.exe")
        digests = {"setup.exe": file_digest(extracted / "setup.exe")}
        for name in sorted(package_names):
            member = f"core/{name}"
            digest = file_digest(extracted / member)
            if digest != file_digest(app / name):
                raise ValueError(f"Installer member differs from package: {member}")
            digests[member] = digest

        full_version, channel_output = native_probe(app / executable, root)
        identity = verify_full_version(full_version, build_id)
        application_ini = app.joinpath("application.ini").read_text(encoding="utf-8")
        channel = verify_native_product(
            channel_output, application_ini, flavor, identity.application_build_id
        )
        if file_digest(app / "application.ini") != file_digest(root / APP_INI):
            raise ValueError(
                "Packaged application.ini differs from the producer diagnostic"
            )
        values = ConfigParser(interpolation=None)
        values.read_string(application_ini)
        observation = {
            "platform": "Windows",
            "arch": "x86_64",
            "artifact_id": artifact_id,
            "artifact_digest": artifact_digest,
            "observed_build_id": identity.application_build_id,
            "observed_update_channel": channel,
        }
        return observation, {
            **observation,
            "profile": values["App"]["Profile"],
            "remoting_name": values["App"]["RemotingName"],
            "executable": executable,
            "installer_sha256": file_digest(installer),
            "installer_members": sorted(members),
            "installer_member_digests": digests,
        }


def run_windows_probe(binary, scratch):
    sandbox = scratch / "probe"
    sandbox.mkdir()
    env = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH")
        if key in os.environ
    }
    for role in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP"):
        path = sandbox / role.lower()
        path.mkdir()
        env[role] = str(path)
    env.update(MOZ_HEADLESS="1", MOZ_DISABLE_NONLOCAL_CONNECTIONS="1")

    def run(arguments):
        # CreateProcess receives redirected handles even though Floorp is a GUI PE.
        try:
            return subprocess.run(
                [binary, *arguments],
                cwd=binary.parent,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=30,
                check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).stdout
        except subprocess.CalledProcessError as error:
            if (error.returncode & 0xFFFFFFFF) != 0xC0000135:
                raise
            raise ValueError(
                f"{binary.name} {arguments[0]} failed with STATUS_DLL_NOT_FOUND "
                "(0xC0000135). A required Windows DLL is missing."
            ) from error

    return run(["--full-version"]), run(["--xpcshell", "-e", PROBE])


def main():
    parser = argparse.ArgumentParser(
        description="Verify an isolated Windows Runtime and installer"
    )
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--flavor", choices=FLAVOR_TRAINS, required=True)
    parser.add_argument("--expected-build-id", required=True)
    parser.add_argument("--artifact-id", type=int, required=True)
    parser.add_argument("--artifact-digest", required=True)
    parser.add_argument("--seven-zip", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--installer-report", type=Path, required=True)
    args = parser.parse_args()
    try:
        if sys.platform != "win32" or platform.machine().lower() != "amd64":
            raise ValueError("This proof requires a native Windows x86_64 runner")
        seven_zip = args.seven_zip.resolve(strict=True)

        observation, report = verify_windows_artifact(
            args.archive,
            args.flavor,
            args.expected_build_id,
            args.artifact_id,
            args.artifact_digest,
            args.scratch,
            run_windows_probe,
            partial(list_installer_members, seven_zip),
            partial(extract_installer_members, seven_zip),
        )
        for path, value in (
            (args.output, observation),
            (args.installer_report, report),
        ):
            with path.open("x", encoding="utf-8") as out:
                json.dump(value, out, indent=2)
                out.write("\n")
    except (
        OSError,
        ValueError,
        ConfigError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
