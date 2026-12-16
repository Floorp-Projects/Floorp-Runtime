# SPDX-License-Identifier: MPL-2.0

import argparse
import hashlib
import json
import os
import stat
import subprocess
import tarfile
import zipfile
from configparser import ConfigParser
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from runtime_channel_manifest import FLAVOR_TRAINS, match, positive_id
from verify_full_version import verify_full_version

MARKER = "FLOORP_NATIVE_CHANNEL "
PROFILE_NAME = "floorp-runtime-identity-check"
LINUX_PACKAGE_NAME = "floorp-linux-x86_64-moz-artifact.tar.xz"
PRODUCER_METADATA = frozenset((
    "floorp-application.ini",
    "runtime-source-provenance.json",
))
MAX_LINUX_PACKAGE_BYTES = 2 * 1024**3
NATIVE_STDERR_LIMIT = 1024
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


def isolated_linux_environment(root):
    env = {
        "PATH": os.defpath,
        "MOZ_HEADLESS": "1",
        "MOZ_DISABLE_NONLOCAL_CONNECTIONS": "1",
    }
    for key, leaf in (
        ("HOME", "home"),
        ("TMPDIR", "tmp"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
    ):
        path = root / leaf
        path.mkdir()
        env[key] = str(path)
    return env


def observe_linux_profile(binary, flavor, directory):
    if flavor not in FLAVOR_TRAINS:
        raise ValueError("Invalid Runtime flavor")
    env = isolated_linux_environment(directory)
    namespace = "floorp" if flavor == "stable" else f"floorp-{flavor}"
    home = Path(env["HOME"])
    if flavor != "stable":
        (home / ".floorp").mkdir()
    subprocess.run(
        [binary, "-CreateProfile", PROFILE_NAME],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=directory,
        env=env,
    )
    config_root = Path(env["XDG_CONFIG_HOME"]) / namespace
    cache_root = Path(env["XDG_CACHE_HOME"]) / namespace
    registry = config_root / "profiles.ini"
    if not registry.is_file():
        raise ValueError(
            "Profile registration was not written to the expected XDG config root"
        )

    config = ConfigParser(interpolation=None)
    with registry.open(encoding="utf-8") as file:
        config.read_file(file)
    found = [entry for entry in config.values() if entry.get("Name") == PROFILE_NAME]
    if len(found) != 1 or found[0].get("IsRelative") != "1":
        raise ValueError(
            "Native profile registration did not record one relative profile"
        )
    leaf = found[0].get("Path", "")
    if not leaf or Path(leaf).parts != (leaf,) or leaf == "..":
        raise ValueError(
            "Native profile registration did not use a single path component"
        )
    if not (config_root / leaf).is_dir() or not (cache_root / leaf).is_dir():
        raise ValueError(
            "Native profile was not created in the expected XDG config and cache roots"
        )
    registries = set(directory.rglob("profiles.ini"))
    if registries != {registry}:
        raise ValueError(
            "Unexpected additional profile registration outside the flavor's XDG root"
        )
    return {"config_subdir": namespace, "cache_subdir": namespace}


def inspect_linux_zip(source):
    entries = source.infolist()
    if not 0 < len(entries) <= 8192:
        raise ValueError("Missing or excessive Runtime ZIP members")
    names = {}
    for entry in entries:
        name = entry.filename[:-1] if entry.is_dir() else entry.filename
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if (
            entry.orig_filename != entry.filename
            or any(part in ("", ".", "..") for part in name.split("/"))
            or any(char in "\\:" or ord(char) < 32 or ord(char) == 127 for char in name)
            or kind not in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG)
            or entry.flag_bits & 1
        ):
            raise ValueError(f"Runtime ZIP has an unsafe member: {entry.filename!r}")
        if name in names:
            raise ValueError(f"Runtime ZIP has a duplicate member: {entry.filename!r}")
        names[name] = entry
        if not (
            (
                not entry.is_dir()
                and (name == LINUX_PACKAGE_NAME or name in PRODUCER_METADATA)
            )
            or name.startswith("dist-host/")
            or (entry.is_dir() and name == "dist-host")
        ):
            raise ValueError(
                f"Runtime ZIP has an unexpected member: {entry.filename!r}"
            )
    files = {name for name, entry in names.items() if not entry.is_dir()}
    if any(
        files.intersection(str(parent) for parent in PurePosixPath(name).parents)
        for name in names
    ):
        raise ValueError("Runtime ZIP has an unsafe file used as a directory")
    package = names.get(LINUX_PACKAGE_NAME)
    if package is None or not 0 < package.file_size <= MAX_LINUX_PACKAGE_BYTES:
        raise ValueError(
            "Runtime ZIP is missing the exact root Linux package or it has invalid size"
        )
    return package, sorted(files.intersection(PRODUCER_METADATA)), len(entries)


def extract_linux_runtime_zip(archive, destination, expected_digest):
    with archive.open("rb") as raw:
        if (
            "sha256:" + hashlib.file_digest(raw, "sha256").hexdigest()
            != expected_digest
        ):
            raise ValueError(
                "Runtime ZIP digest differs from the producer artifact digest"
            )
        raw.seek(0)
        with zipfile.ZipFile(raw) as source:
            entry, metadata, count = inspect_linux_zip(source)
            package = destination / LINUX_PACKAGE_NAME
            package_hash = hashlib.sha256()
            package_bytes = 0
            with source.open(entry) as stream, package.open("xb") as output:
                while block := stream.read(1024**2):
                    package_hash.update(block)
                    package_bytes += len(block)
                    output.write(block)
            if package_bytes != entry.file_size:
                raise ValueError("Runtime ZIP Linux package is truncated")
    return package, {
        "zip_members": count,
        "package_name": LINUX_PACKAGE_NAME,
        "package_bytes": package_bytes,
        "package_sha256": "sha256:" + package_hash.hexdigest(),
        "producer_metadata_members": metadata,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Verify a native nonpublishing Linux Runtime"
    )
    input_type = parser.add_mutually_exclusive_group(required=True)
    input_type.add_argument("--binary", type=Path)
    input_type.add_argument("--artifact-zip", type=Path)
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
        with TemporaryDirectory(prefix="floorp-runtime-identity-") as directory:
            root = Path(directory)
            archive_observation = {}
            if args.artifact_zip is not None:
                package, observed = extract_linux_runtime_zip(
                    args.artifact_zip, root, digest
                )
                extracted_root = root / "runtime"
                with tarfile.open(package, "r:xz") as archive:
                    archive.extractall(extracted_root, filter="data")
                binaries = [
                    path
                    for path in extracted_root.rglob("floorp")
                    if not path.is_symlink()
                    and path.is_file()
                    and os.access(path, os.X_OK)
                ]
                if len(binaries) != 1:
                    raise ValueError(
                        "Runtime package must contain exactly one native executable named floorp"
                    )
                binary = binaries[0]
                archive_observation = {"observed_linux_archive": observed}
            else:
                binary = args.binary.resolve(strict=True)
            probe_root = root / "identity"
            probe_root.mkdir()
            env = isolated_linux_environment(probe_root)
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
            profile_root = root / "profile"
            profile_root.mkdir()
            profile = observe_linux_profile(binary, args.flavor, profile_root)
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
        print(
            json.dumps(
                {
                    "artifact_id": artifact_id,
                    "artifact_digest": digest,
                    "observed_linux_profile": profile,
                    **archive_observation,
                },
                indent=2,
            )
        )
    except subprocess.CalledProcessError as error:
        diagnostic = str(error)
        if error.stderr:
            excerpt = ascii(error.stderr[:NATIVE_STDERR_LIMIT])
            diagnostic += f" stderr: {excerpt[:NATIVE_STDERR_LIMIT]}"
            if (
                len(error.stderr) > NATIVE_STDERR_LIMIT
                or len(excerpt) > NATIVE_STDERR_LIMIT
            ):
                diagnostic += " (truncated)"
        parser.error(diagnostic)
    except (
        OSError,
        ValueError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        tarfile.TarError,
    ) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
