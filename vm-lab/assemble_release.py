#!/usr/bin/env python3
"""Verify and atomically assemble an ISO from hash-listed release parts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO

CHUNK_SIZE = 1024 * 1024
MAX_PART_BYTES = 2 * 1024**3  # GitHub Releases asset limit; manifests must be below it.
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class AssemblyError(ValueError):
    """Manifest, input, or output failed release assembly checks."""


def _safe_basename(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."}:
        raise AssemblyError(f"{field} must be a non-empty filename")
    if Path(value).name != value or "/" in value or "\\" in value or "\x00" in value:
        raise AssemblyError(f"{field} must be a plain filename with no path components")
    return value


def _load_manifest(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as stream:
            manifest = json.load(stream)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AssemblyError(f"cannot read manifest: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != "herizon-release-parts/v1":
        raise AssemblyError("unsupported release manifest format")

    artifact = _safe_basename(manifest.get("artifact"), "artifact")
    if not artifact.lower().endswith(".iso"):
        raise AssemblyError("artifact must be an ISO filename")
    full_digest = manifest.get("sha256")
    if not isinstance(full_digest, str) or not SHA256_RE.fullmatch(full_digest):
        raise AssemblyError("manifest sha256 must contain 64 hexadecimal characters")
    total_size = manifest.get("total_size")
    part_count = manifest.get("part_count")
    parts = manifest.get("parts")
    if not isinstance(total_size, int) or isinstance(total_size, bool) or total_size <= 0:
        raise AssemblyError("total_size must be a positive integer")
    if not isinstance(part_count, int) or isinstance(part_count, bool) or part_count <= 0:
        raise AssemblyError("part_count must be a positive integer")
    if not isinstance(parts, list) or len(parts) != part_count:
        raise AssemblyError("parts length must match part_count")

    names: set[str] = {artifact}
    clean_parts: list[dict] = []
    declared_sum = 0
    for expected_index, item in enumerate(parts, start=1):
        if not isinstance(item, dict):
            raise AssemblyError(f"part {expected_index} must be an object")
        index = item.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index != expected_index:
            raise AssemblyError("part indexes must be contiguous and start at 1")
        name = _safe_basename(item.get("filename"), f"part {index} filename")
        if name in names:
            raise AssemblyError(f"duplicate artifact or part filename: {name}")
        names.add(name)
        size = item.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise AssemblyError(f"part {index} size must be a positive integer")
        if size >= MAX_PART_BYTES:
            raise AssemblyError(f"part {index} must be smaller than 2 GiB")
        digest = item.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise AssemblyError(f"part {index} sha256 must contain 64 hexadecimal characters")
        clean_parts.append({"filename": name, "size": size, "sha256": digest.lower()})
        declared_sum += size
    if declared_sum != total_size:
        raise AssemblyError("part sizes do not add up to total_size")
    return {
        "artifact": artifact,
        "sha256": full_digest.lower(),
        "total_size": total_size,
        "parts": clean_parts,
    }


def _copy_verified_part(source: Path, destination: BinaryIO, expected: dict,
                        full_hash: "hashlib._Hash", full_size: int) -> int:
    if source.is_symlink() or not source.is_file():
        raise AssemblyError(f"part is missing, not a regular file, or is a symlink: {source.name}")
    part_hash = hashlib.sha256()
    copied = 0
    try:
        with source.open("rb") as stream:
            while block := stream.read(CHUNK_SIZE):
                copied += len(block)
                if copied > expected["size"]:
                    raise AssemblyError(f"part is larger than declared: {source.name}")
                part_hash.update(block)
                full_hash.update(block)
                destination.write(block)
    except OSError as exc:
        raise AssemblyError(f"cannot read part {source.name}: {exc}") from exc
    if copied != expected["size"]:
        raise AssemblyError(f"size mismatch for {source.name}: expected {expected['size']}, got {copied}")
    if part_hash.hexdigest() != expected["sha256"]:
        raise AssemblyError(f"SHA-256 mismatch for {source.name}")
    return full_size + copied


def assemble(manifest_path: Path, parts_dir: Path, output: Path) -> tuple[int, str]:
    manifest = _load_manifest(manifest_path)
    base = parts_dir.resolve(strict=True)
    if not base.is_dir():
        raise AssemblyError("parts directory is not a directory")
    output = output.absolute()
    output_parent = output.parent.resolve(strict=True)
    output = output_parent / output.name
    if os.path.lexists(output):
        raise AssemblyError(f"refusing to overwrite existing output: {output}")
    if output.name != manifest["artifact"]:
        raise AssemblyError(f"output filename must match manifest artifact {manifest['artifact']!r}")

    temp_path: Path | None = None
    full_hash = hashlib.sha256()
    full_size = 0
    try:
        fd, temp_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".partial", dir=output_parent)
        temp_path = Path(temp_name)
        with os.fdopen(fd, "wb") as destination:
            for item in manifest["parts"]:
                source = base / item["filename"]
                try:
                    if source.resolve(strict=True).parent != base:
                        raise AssemblyError(f"part escapes parts directory: {item['filename']}")
                except OSError as exc:
                    raise AssemblyError(f"part is missing: {item['filename']}") from exc
                full_size = _copy_verified_part(source, destination, item, full_hash, full_size)
            destination.flush()
            os.fsync(destination.fileno())

        if full_size != manifest["total_size"]:
            raise AssemblyError(f"total size mismatch: expected {manifest['total_size']}, got {full_size}")
        digest = full_hash.hexdigest()
        if digest != manifest["sha256"]:
            raise AssemblyError("assembled ISO SHA-256 does not match manifest")

        # A same-directory hard link commits the completed file atomically and
        # fails if another process created the destination in the meantime.
        try:
            os.link(temp_path, output)
        except FileExistsError as exc:
            raise AssemblyError(f"refusing to overwrite existing output: {output}") from exc
        except OSError as exc:
            raise AssemblyError(f"cannot atomically commit output on this filesystem: {exc}") from exc
        temp_path.unlink()
        temp_path = None
        return full_size, digest
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    assemble_parser = subparsers.add_parser("assemble", help="verify listed parts and create the ISO")
    assemble_parser.add_argument("--manifest", required=True, type=Path)
    assemble_parser.add_argument("--parts-dir", required=True, type=Path)
    assemble_parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        size, digest = assemble(args.manifest, args.parts_dir, args.output)
    except (AssemblyError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"ISO: {args.output.absolute()}\nBytes: {size}\nSHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
