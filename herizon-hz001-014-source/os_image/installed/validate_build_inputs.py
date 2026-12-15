#!/usr/bin/env python3
"""Read-only gate binding builder mounts to a captured Herizon source manifest."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+~:-]*$")
BUILD_INPUTS = {
    "build_iso.sh": "os_image/build_iso.sh",
    "boot_acceptance.py": "os_image/boot_acceptance.py",
    "isolinux.cfg": "os_image/isolinux.cfg",
    "grub.cfg": "os_image/grub.cfg",
    "grub-early.cfg": "os_image/grub-early.cfg",
    "herizon-archive-keyring.asc": "builder-context/herizon-archive-keyring.asc",
    "herizon-logo.svg": "builder-context/herizon-logo.svg",
    "herizon-wallpaper-official.png": "builder-context/herizon-wallpaper-official.png",
}
REQUIRED_SOURCE_FILES = {"os_image/Dockerfile", *BUILD_INPUTS.values()}
CHUNK_BYTES = 1024 * 1024


class BuildInputError(ValueError):
    """Captured or mounted build inputs are malformed or do not match."""


def _reject_reparse_or_symlink(path: Path) -> None:
    absolute = Path(os.path.abspath(os.fspath(path)))
    for component in (*reversed(absolute.parents), absolute):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise BuildInputError(f"symlink path rejected: {component}")
        attributes = getattr(info, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if attributes & reparse_flag:
            raise BuildInputError(f"reparse-point path rejected: {component}")


def _root(path: Path, label: str) -> Path:
    _reject_reparse_or_symlink(path)
    if not path.is_dir():
        raise BuildInputError(f"{label} directory missing")
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise BuildInputError(f"{label} is not a directory")
    return resolved


def _safe_relative(value: Any) -> str:
    if (not isinstance(value, str) or not value or "\x00" in value
            or "\\" in value or ":" in value):
        raise BuildInputError("non-canonical source path")
    posix = PurePosixPath(value)
    if (posix.is_absolute() or PureWindowsPath(value).drive
            or any(part in ("", ".", "..") for part in value.split("/"))
            or posix.as_posix() != value):
        raise BuildInputError("non-canonical or unsafe source path")
    return value


def _inside(root: Path, relative: str) -> Path:
    path = root.joinpath(*PurePosixPath(relative).parts)
    _reject_reparse_or_symlink(path)
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise BuildInputError(f"source path escapes its root: {relative}")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise BuildInputError(f"input is not a regular file: {relative}")
    return path


def _hash(path: Path) -> tuple[int, str]:
    before = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise BuildInputError(f"input is not a regular file: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK_BYTES), b""):
            digest.update(block)
    after = path.stat(follow_symlinks=False)
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (
            after.st_size, after.st_mtime_ns, after.st_ino):
        raise BuildInputError(f"input changed while validating: {path}")
    return after.st_size, digest.hexdigest()


def _inventory(root: Path) -> set[str]:
    found: set[str] = set()
    for parent, directories, files in os.walk(root, topdown=True, followlinks=False):
        parent_path = Path(parent)
        for name in list(directories):
            path = parent_path / name
            _reject_reparse_or_symlink(path)
            if not path.is_dir():
                raise BuildInputError(f"non-directory in input tree: {path}")
        for name in files:
            path = parent_path / name
            _reject_reparse_or_symlink(path)
            if not path.is_file():
                raise BuildInputError(f"non-regular file in input tree: {path}")
            found.add(path.relative_to(root).as_posix())
    return found


def validate_build_inputs(source: Path | str, build: Path | str, version: str,
                          package_version: str, manifest_sha256: str) -> dict[str, Any]:
    """Verify captured source and the exact files consumed from the build mount.

    This function is read-only. It does not run external commands, interpret the
    public key, install packages, write a receipt, or mutate the image tree.
    """
    if not isinstance(manifest_sha256, str) or not SHA256_RE.fullmatch(manifest_sha256):
        raise BuildInputError("source manifest SHA pin must be lowercase SHA-256")
    if (not isinstance(version, str) or not VERSION_RE.fullmatch(version)
            or not isinstance(package_version, str)
            or not VERSION_RE.fullmatch(package_version)):
        raise BuildInputError("invalid release/package version")

    source_root = _root(Path(source), "source")
    build_root = _root(Path(build), "build")
    if (source_root == build_root or source_root.is_relative_to(build_root)
            or build_root.is_relative_to(source_root)):
        raise BuildInputError("source and build input roots must be separate trees")

    manifest_path = _inside(source_root, "source-inputs.json")
    manifest_size, actual_manifest_sha = _hash(manifest_path)
    if actual_manifest_sha != manifest_sha256:
        raise BuildInputError("source manifest SHA pin mismatch")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BuildInputError("source manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != "herizon-source-v1":
        raise BuildInputError("source manifest schema is not herizon-source-v1")
    captured_version = manifest.get("release_version")
    if (not isinstance(captured_version, str) or not VERSION_RE.fullmatch(captured_version)
            or captured_version != version or captured_version != package_version):
        raise BuildInputError("release/package version does not match captured source version")
    rows = manifest.get("files")
    if not isinstance(rows, list):
        raise BuildInputError("source manifest file list is missing")

    expected: dict[str, tuple[int, str]] = {}
    folded_paths: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise BuildInputError("malformed source file row")
        relative = _safe_relative(row.get("path"))
        expected_size, expected_sha = row.get("bytes"), row.get("sha256")
        if (relative in expected or relative.casefold() in folded_paths
                or type(expected_size) is not int or expected_size < 0
                or not isinstance(expected_sha, str) or not SHA256_RE.fullmatch(expected_sha)):
            raise BuildInputError("duplicate or malformed source file row")
        expected[relative] = (expected_size, expected_sha)
        folded_paths.add(relative.casefold())

    missing_required = sorted(REQUIRED_SOURCE_FILES - expected.keys())
    if missing_required:
        raise BuildInputError(f"required captured source inputs missing: {missing_required}")

    expected_inventory = set(expected) | {"source-inputs.json"}
    actual_inventory = _inventory(source_root)
    if actual_inventory != expected_inventory:
        extra = sorted(actual_inventory - expected_inventory)
        missing = sorted(expected_inventory - actual_inventory)
        raise BuildInputError(f"source inventory mismatch: extra={extra[:3]} missing={missing[:3]}")

    for relative, (expected_size, expected_sha) in expected.items():
        path = _inside(source_root, relative)
        actual_size, actual_sha = _hash(path)
        if (actual_size, actual_sha) != (expected_size, expected_sha):
            raise BuildInputError(f"captured source input mismatch: {relative}")

    if _inventory(build_root) != set(BUILD_INPUTS):
        actual = _inventory(build_root)
        extra = sorted(actual - set(BUILD_INPUTS))
        missing = sorted(set(BUILD_INPUTS) - actual)
        raise BuildInputError(f"build input inventory mismatch: extra={extra[:3]} missing={missing[:3]}")

    bindings = []
    for build_name, source_relative in BUILD_INPUTS.items():
        if source_relative not in expected:
            raise BuildInputError(f"captured source does not include required build input: {source_relative}")
        source_path = _inside(source_root, source_relative)
        build_path = _inside(build_root, build_name)
        source_size, source_sha = _hash(source_path)
        build_size, build_sha = _hash(build_path)
        if (build_size, build_sha) != (source_size, source_sha):
            raise BuildInputError(f"build input mismatch against captured source: {build_name}")
        bindings.append({"build_path": build_name, "source_path": source_relative,
                         "bytes": build_size, "sha256": build_sha})

    key_path = _inside(build_root, "herizon-archive-keyring.asc")
    key_bytes = key_path.read_bytes()
    if (b"-----BEGIN PGP PUBLIC KEY BLOCK-----" not in key_bytes
            or b"-----END PGP PUBLIC KEY BLOCK-----" not in key_bytes
            or re.search(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----", key_bytes)):
        raise BuildInputError("archive key must contain only an armored public key")

    return {
        "status": "BUILD_INPUTS_VERIFIED",
        "release_version": captured_version,
        "package_version": package_version,
        "source_manifest_sha256": actual_manifest_sha,
        "source_manifest_bytes": manifest_size,
        "source_files_checked": len(expected),
        "build_files_checked": len(bindings),
        "build_file_bindings": bindings,
        "archive_key_check": "ARMORED_PUBLIC_KEY_ONLY",
        "commands_executed": [],
        "filesystem_mutated": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--package-version", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = validate_build_inputs(args.source, args.build, args.version,
                                       args.package_version, args.manifest_sha256)
    except (BuildInputError, OSError, TypeError, ValueError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
