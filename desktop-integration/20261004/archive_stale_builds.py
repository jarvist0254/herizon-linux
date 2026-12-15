#!/usr/bin/env python3
"""Create hash-verified, non-destructive archives from an explicit approved plan.

This program never deletes, moves, or modifies source files. It intentionally
accepts no globs. Plan shape::

    {"schema":"herizon-archive-plan-v1", "approved":true,
     "allowed_root":"E:\\JE_Horizon\\herizon-linux",
     "protected_newest_iso":{"path":"relative/path.iso","sha256":"64 hex"},
     "protected_paths":["relative/source", "relative/training"],
     "archives":[{"name":"stale-output.zip",
                   "paths":["relative/build-dir", "relative/log.txt"]}]}

Every selected directory is recursively inventoried. Any symlink/reparse
point aborts the plan. Archive output is fixed under archives/20261004.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO


CHUNK_SIZE = 1024 * 1024
ARCHIVE_RELATIVE_DIR = Path("archives") / "20261004"
EXPECTED_ALLOWED_ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.zip\Z")
FORBIDDEN_COMPONENTS = {
    ".git", ".hg", ".svn", "models", "training", "current-controller",
    "current_controller", "controller-current", "controller-r2", "models-r2",
    "herizon-hz001-014-source",
}


class PlanError(ValueError):
    pass


@dataclass(frozen=True)
class FileRecord:
    relative: str
    path: Path
    size: int
    sha256: str


def _hash_stream(stream: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    while True:
        block = stream.read(CHUNK_SIZE)
        if not block:
            break
        size += len(block)
        digest.update(block)
    return size, digest.hexdigest()


def _hash_file(path: Path) -> tuple[int, str]:
    with path.open("rb") as stream:
        return _hash_stream(stream)


def _reject_reparse(path: Path) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise PlanError(f"Cannot inspect path {path}: {exc}") from exc
    attrs = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if stat.S_ISLNK(info.st_mode) or (attrs & reparse):
        raise PlanError(f"Symlink/reparse point is not allowed: {path}")
    return info


def _relative_parts(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"{label} must be a non-empty relative path")
    win = PureWindowsPath(value)
    if win.is_absolute() or win.drive or win.root or ".." in win.parts:
        raise PlanError(f"{label} must stay beneath the allowed root: {value!r}")
    # Path on the executing OS accepts '/' on Windows and POSIX. Reject empty,
    # dot, and colon components so alternate streams and ambiguous spellings
    # cannot enter either the filesystem path or the ZIP member name.
    raw_parts = tuple(p for p in re.split(r"[\\/]", value) if p)
    invalid_chars = set('<>:"|?*')
    if not raw_parts or any(p in {".", ".."} or any(ch in invalid_chars or ord(ch) < 32 for ch in p)
                            or p.endswith((" ", ".")) for p in raw_parts):
        raise PlanError(f"Invalid relative path for {label}: {value!r}")
    return raw_parts


def _path_key(parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(part.rstrip(" .").casefold() for part in parts)


def _overlaps(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    a, b = _path_key(left), _path_key(right)
    common = min(len(a), len(b))
    return a[:common] == b[:common]


def _check_components(root: Path, parts: tuple[str, ...], *, allow_missing_leaf: bool = False) -> Path:
    current = root
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = _reject_reparse(current)
        except PlanError:
            if allow_missing_leaf and index == len(parts) - 1 and not current.exists():
                continue
            raise
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise PlanError(f"Path component is not a directory: {current}")
    return current


def _ensure_output_dir(root: Path) -> Path:
    out = root / ARCHIVE_RELATIVE_DIR
    current = root
    for part in ARCHIVE_RELATIVE_DIR.parts:
        current = current / part
        if current.exists():
            info = _reject_reparse(current)
            if not stat.S_ISDIR(info.st_mode):
                raise PlanError(f"Archive output component is not a directory: {current}")
        else:
            current.mkdir()
    return out


def _expand_target(root: Path, value: Any, protected: list[tuple[str, ...]]) -> list[FileRecord]:
    parts = _relative_parts(value, "archive source")
    lowered = _path_key(parts)
    if any(part in FORBIDDEN_COMPONENTS for part in lowered):
        raise PlanError(f"Source targets a protected source/model/controller/training path: {value}")
    if any(_overlaps(parts, protected_path) for protected_path in protected):
        raise PlanError(f"Source overlaps a protected path: {value}")

    source = _check_components(root, parts)
    info = _reject_reparse(source)
    candidates: list[Path]
    if stat.S_ISDIR(info.st_mode):
        candidates = []
        # Do not follow links/reparse points, even when nested several levels
        # below an explicitly selected directory.
        for walk_root, dirs, files in os.walk(source, topdown=True, followlinks=False):
            base = Path(walk_root)
            dirs.sort(key=str.casefold)
            files.sort(key=str.casefold)
            for name in list(dirs):
                child = base / name
                child_info = _reject_reparse(child)
                if not stat.S_ISDIR(child_info.st_mode):
                    raise PlanError(f"Non-directory encountered during directory walk: {child}")
            for name in files:
                child = base / name
                child_info = _reject_reparse(child)
                if not stat.S_ISREG(child_info.st_mode):
                    raise PlanError(f"Non-regular file is not archivable: {child}")
                candidates.append(child)
    elif stat.S_ISREG(info.st_mode):
        candidates = [source]
    else:
        raise PlanError(f"Archive source must be a regular file or directory: {source}")

    records: list[FileRecord] = []
    for path in candidates:
        relative = path.relative_to(root).as_posix()
        file_parts = tuple(relative.split("/"))
        if any(_overlaps(file_parts, protect) for protect in protected):
            raise PlanError(f"Expanded file overlaps a protected path: {relative}")
        file_info = _reject_reparse(path)
        if not stat.S_ISREG(file_info.st_mode):
            raise PlanError(f"Archive member is not a regular file: {path}")
        size, digest = _hash_file(path)
        if size != file_info.st_size:
            raise PlanError(f"Source changed while being inventoried: {relative}")
        records.append(FileRecord(relative, path, size, digest))
    return records


def _load_plan(path: Path, root: Path) -> tuple[dict[str, Any], str, list[tuple[str, ...]], list[dict[str, Any]]]:
    if not path.is_file() or path.is_symlink():
        raise PlanError("Plan must be an existing regular JSON file")
    raw = path.read_bytes()
    try:
        plan = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PlanError(f"Invalid UTF-8 JSON plan: {exc}") from exc
    if not isinstance(plan, dict) or plan.get("schema") != "herizon-archive-plan-v1":
        raise PlanError("Plan schema must be 'herizon-archive-plan-v1'")
    if plan.get("approved") is not True:
        raise PlanError("Plan must explicitly contain approved: true")
    supplied_root = Path(str(plan.get("allowed_root", ""))).resolve(strict=True)
    if os.path.normcase(str(supplied_root)) != os.path.normcase(str(root)):
        raise PlanError(f"allowed_root must equal this script's workspace root: {root}")
    plan_hash = hashlib.sha256(raw).hexdigest()

    protected_values = plan.get("protected_paths")
    if not isinstance(protected_values, list) or not protected_values:
        raise PlanError("Plan must list protected_paths explicitly (source, models, active controller, training)")
    protected = [_relative_parts(value, "protected path") for value in protected_values]
    # These known live trees cannot be overridden by omitting them from the
    # plan. Additional deployment-specific paths belong in protected_paths.
    protected.extend((
        ("herizon-hz001-014-source",),
        ("os-integration", "20261004", "models-r2"),
        ("desktop-integration", "20261004", "controller-r2"),
        ("desktop-integration", "20261004", "route-head-r2"),
        tuple(ARCHIVE_RELATIVE_DIR.parts),
    ))

    iso = plan.get("protected_newest_iso")
    if not isinstance(iso, dict) or not isinstance(iso.get("sha256"), str):
        raise PlanError("Plan must identify protected_newest_iso with path and SHA-256")
    iso_parts = _relative_parts(iso.get("path"), "protected newest ISO")
    iso_hash_expected = iso["sha256"].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", iso_hash_expected):
        raise PlanError("protected_newest_iso.sha256 must be 64 lowercase/uppercase hex digits")
    iso_path = _check_components(root, iso_parts)
    iso_info = _reject_reparse(iso_path)
    if not stat.S_ISREG(iso_info.st_mode):
        raise PlanError("Protected newest ISO must be a regular file")
    iso_size, iso_hash_actual = _hash_file(iso_path)
    if iso_hash_actual != iso_hash_expected:
        raise PlanError("Newest ISO is missing or its SHA-256 does not match the approved plan")

    if any(_overlaps(iso_parts, item) for item in protected):
        raise PlanError("Do not include the protected newest ISO in protected_paths; its path is guarded separately")
    targets = plan.get("archives")
    if not isinstance(targets, list) or not targets:
        raise PlanError("Plan must contain a non-empty archives list")
    return plan, plan_hash, protected, targets


def _archive_one(root: Path, out_dir: Path, archive_spec: dict[str, Any], records: list[FileRecord],
                 plan_hash: str, iso_path: str, iso_hash: str) -> dict[str, Any]:
    if not isinstance(archive_spec, dict):
        raise PlanError("Each archives entry must be an object")
    name = archive_spec.get("name")
    if not isinstance(name, str) or not ARCHIVE_NAME_RE.fullmatch(name):
        raise PlanError("Archive name must be a simple .zip filename with no path components")
    archive_path = out_dir / name
    sidecar = Path(str(archive_path) + ".sha256")
    receipt = Path(str(archive_path) + ".receipt.json")
    for destination in (archive_path, sidecar, receipt):
        if destination.exists() or destination.is_symlink():
            raise PlanError(f"Refusing to overwrite existing archive artifact: {destination}")

    member_receipts: list[dict[str, Any]] = []
    # 'xb' prevents overwrite if another process creates the path after the
    # no-overwrite preflight. ZIP64 is enabled per member and by ZipFile.
    with archive_path.open("xb") as raw_archive:
        with zipfile.ZipFile(raw_archive, mode="w", allowZip64=True) as archive:
            for record in records:
                compression = zipfile.ZIP_STORED if Path(record.relative).suffix.casefold() in {".iso", ".vdi"} else zipfile.ZIP_DEFLATED
                info = zipfile.ZipInfo(record.relative)
                info.compress_type = compression
                info.create_system = 0
                info.external_attr = 0
                with record.path.open("rb") as source, archive.open(info, mode="w", force_zip64=True) as member:
                    written_size = 0
                    written_hash = hashlib.sha256()
                    while True:
                        chunk = source.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        member.write(chunk)
                        written_size += len(chunk)
                        written_hash.update(chunk)
                if written_size != record.size or written_hash.hexdigest() != record.sha256:
                    raise PlanError(f"Source changed while writing archive member: {record.relative}")
                member_receipts.append({"path": record.relative, "size": record.size, "sha256": record.sha256})

    with zipfile.ZipFile(archive_path, mode="r", allowZip64=True) as archive:
        names = set(archive.namelist())
        if names != {record.relative for record in records} or len(names) != len(records):
            raise PlanError(f"Archive member list mismatch after write: {name}")
        for record in records:
            with archive.open(record.relative, "r") as member:
                read_size, read_hash = _hash_stream(member)
            if read_size != record.size or read_hash != record.sha256:
                raise PlanError(f"Read-back verification failed for {record.relative}")

    archive_size, archive_hash = _hash_file(archive_path)
    sidecar_payload = f"{archive_hash}  {name}\n"
    with sidecar.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(sidecar_payload)
        stream.flush()
        os.fsync(stream.fileno())
    if sidecar.read_text(encoding="ascii") != sidecar_payload:
        raise PlanError(f"Archive SHA-256 sidecar read-back verification failed: {sidecar}")
    receipt_data = {
        "schema": "herizon-archive-receipt-v1",
        "plan_sha256": plan_hash,
        "archive": name,
        "archive_size": archive_size,
        "archive_sha256": archive_hash,
        "sha256_sidecar": sidecar.name,
        "protected_newest_iso": {"path": iso_path, "sha256": iso_hash},
        "members": member_receipts,
        "member_count": len(member_receipts),
        "verified": True,
        "sources_removed": False,
    }
    with receipt.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(receipt_data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    return receipt_data


def run_plan(plan_path: Path) -> list[dict[str, Any]]:
    root = EXPECTED_ALLOWED_ROOT.resolve(strict=True)
    plan, plan_hash, protected, archive_specs = _load_plan(plan_path, root)
    # Validate the complete plan and all output names before writing anything.
    output_names: set[str] = set()
    if len(archive_specs) == 0:
        raise PlanError("Plan has no archive groups")
    prepared: list[tuple[dict[str, Any], list[FileRecord]]] = []
    output_dir = root / ARCHIVE_RELATIVE_DIR
    iso_parts = _relative_parts(plan["protected_newest_iso"]["path"], "protected newest ISO")
    for spec in archive_specs:
        if not isinstance(spec, dict):
            raise PlanError("Each archives entry must be an object")
        name = spec.get("name")
        if not isinstance(name, str) or not ARCHIVE_NAME_RE.fullmatch(name):
            raise PlanError("Archive name must be a simple .zip filename")
        if name.casefold() in output_names:
            raise PlanError(f"Duplicate archive output name: {name}")
        output_names.add(name.casefold())
        source_values = spec.get("paths")
        if not isinstance(source_values, list) or not source_values:
            raise PlanError(f"Archive {name} must have an explicit non-empty paths list")
        records: list[FileRecord] = []
        seen: set[str] = set()
        for value in source_values:
            parts = _relative_parts(value, "archive source")
            if _overlaps(parts, iso_parts):
                raise PlanError(f"Archive source overlaps protected newest ISO: {value}")
            for record in _expand_target(root, value, protected):
                member_key = record.relative.casefold()
                if member_key in seen:
                    raise PlanError(f"Duplicate archive member path in {name}: {record.relative}")
                seen.add(member_key)
                records.append(record)
        if not records:
            raise PlanError(f"Archive {name} expands to no files")
        destinations = (output_dir / name, Path(str(output_dir / name) + ".sha256"),
                        Path(str(output_dir / name) + ".receipt.json"))
        for destination in destinations:
            if destination.exists() or destination.is_symlink():
                raise PlanError(f"Refusing to overwrite existing archive artifact: {destination}")
        prepared.append((spec, records))
    out_dir = _ensure_output_dir(root)

    iso = plan["protected_newest_iso"]
    iso_parts = _relative_parts(iso["path"], "protected newest ISO")
    iso_path = _check_components(root, iso_parts)
    _reject_reparse(iso_path)
    iso_size, iso_hash = _hash_file(iso_path)
    if iso_hash != str(iso["sha256"]).lower():
        raise PlanError("Newest ISO changed after plan validation; no archive was started")
    receipts = []
    for spec, records in prepared:
        receipts.append(_archive_one(root, out_dir, spec, records, plan_hash, iso["path"], iso_hash))
    return receipts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path, help="Approved UTF-8 JSON archive plan")
    args = parser.parse_args(argv)
    try:
        receipts = run_plan(args.plan)
    except (PlanError, OSError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for receipt in receipts:
        print(json.dumps({"archive": receipt["archive"], "sha256": receipt["archive_sha256"],
                          "receipt": str(ARCHIVE_RELATIVE_DIR / (receipt["archive"] + ".receipt.json"))},
                         sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
