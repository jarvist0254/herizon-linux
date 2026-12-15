#!/usr/bin/env python3
"""Validate and copy a root-frozen, signed APT app-pack cache without APT."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import tempfile
from typing import Any

MANIFEST_SCHEMA = "herizon-frozen-app-pack-cache-v1"
VERSIONS_FILE = "app-pack-versions.tsv"
PACKAGES_STATUS = "VERIFIED_SIGNED_APT_CLOSURE"
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
PACK_NAME = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
VERSION_TOKEN = re.compile(r"^[A-Za-z0-9.+:~-]+$")
METADATA_LIMIT = 512 * 1024 * 1024
FILE_CHUNK = 1024 * 1024


class FrozenCacheInstallError(ValueError):
    """Frozen cache input failed closed validation."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with _open_readonly_regular(path) as stream:
        for chunk in iter(lambda: stream.read(FILE_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_readonly_regular(path: Path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise FrozenCacheInstallError("unable to open regular file without following symlinks") from exc
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise FrozenCacheInstallError("expected a regular file")
        return os.fdopen(descriptor, "rb")
    except Exception:
        os.close(descriptor)
        raise


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise FrozenCacheInstallError("unsafe relative path")
    if value.startswith("/") or PurePosixPath(value).is_absolute() or PureWindowsPath(value).drive:
        raise FrozenCacheInstallError("absolute path rejected")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise FrozenCacheInstallError("unsafe relative path")
    if PurePosixPath(value).as_posix() != value:
        raise FrozenCacheInstallError("non-canonical relative path rejected")
    return value


def _reject_symlink_components(path: Path) -> None:
    absolute = Path(os.path.abspath(os.fspath(path)))
    for component in list(reversed(absolute.parents)) + [absolute]:
        try:
            mode = component.lstat().st_mode
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise FrozenCacheInstallError("unable to inspect path component") from exc
        if stat.S_ISLNK(mode):
            raise FrozenCacheInstallError("symlink path rejected")


def _json_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise FrozenCacheInstallError("duplicate JSON object key")
        result[key] = value
    return result


def _read_json(path: Path, label: str, expected_sha256: str | None = None) -> dict[str, Any]:
    _reject_symlink_components(path)
    try:
        with _open_readonly_regular(path) as stream:
            raw = stream.read()
    except OSError as exc:
        raise FrozenCacheInstallError(f"{label} unavailable") from exc
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise FrozenCacheInstallError(f"{label} SHA-256 mismatch")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_no_duplicates)
    except FrozenCacheInstallError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrozenCacheInstallError(f"{label} must be UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise FrozenCacheInstallError(f"{label} must be a JSON object")
    return value


def _check_hash(value: Any, label: str) -> str:
    if not isinstance(value, str) or not HEX_SHA256.fullmatch(value):
        raise FrozenCacheInstallError(f"invalid {label} SHA-256")
    return value


def _check_size(value: Any, label: str, *, maximum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise FrozenCacheInstallError(f"invalid {label} byte count")
    if maximum is not None and value > maximum:
        raise FrozenCacheInstallError(f"{label} exceeds supported size bound")
    return value


def _read_catalog(path: Path) -> tuple[str, list[str], dict[tuple[str, str], None]]:
    _reject_symlink_components(path)
    try:
        info = path.stat()
    except OSError as exc:
        raise FrozenCacheInstallError("catalog unavailable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise FrozenCacheInstallError("catalog must be a regular file")
    with _open_readonly_regular(path) as stream:
        catalog_bytes = stream.read()
    digest = hashlib.sha256(catalog_bytes).hexdigest()
    try:
        catalog = json.loads(catalog_bytes.decode("utf-8"), object_pairs_hook=_json_no_duplicates)
    except FrozenCacheInstallError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrozenCacheInstallError("catalog must be UTF-8 JSON") from exc
    if not isinstance(catalog, dict) or catalog.get("schema_version") != 1:
        raise FrozenCacheInstallError("unsupported app catalog schema")
    packs, entries = catalog.get("packs"), catalog.get("entries")
    if not isinstance(packs, dict) or "core" not in packs or not isinstance(entries, list):
        raise FrozenCacheInstallError("app catalog pack or entry table is malformed")
    if type(catalog.get("selection_count")) is not int or catalog["selection_count"] != len(entries):
        raise FrozenCacheInstallError("app catalog selection count mismatch")
    if not isinstance(packs["core"], str):
        raise FrozenCacheInstallError("app catalog core pack description is malformed")
    for pack, label in packs.items():
        if not isinstance(pack, str) or not PACK_NAME.fullmatch(pack) or not isinstance(label, str):
            raise FrozenCacheInstallError("unsafe app catalog pack identifier")
    optional = [pack for pack in packs if pack != "core"]
    if len(optional) != 10:
        raise FrozenCacheInstallError("catalog must contain exactly ten optional packs")
    direct: dict[tuple[str, str], None] = {}
    seen_names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise FrozenCacheInstallError("app catalog entry must be an object")
        name, pack, core = entry.get("name"), entry.get("pack"), entry.get("core")
        if not isinstance(name, str) or not PACK_NAME.fullmatch(name):
            raise FrozenCacheInstallError("invalid Debian package name in app catalog")
        if name in seen_names or not isinstance(pack, str) or pack not in packs:
            raise FrozenCacheInstallError("duplicate package or unknown pack in app catalog")
        if type(core) is not bool or core != (pack == "core"):
            raise FrozenCacheInstallError("app catalog core flag does not match pack")
        seen_names.add(name)
        if not core:
            direct[(pack, name)] = None
    if not direct or {pack for pack, _ in direct} != set(optional):
        raise FrozenCacheInstallError("every optional catalog pack must contain direct packages")
    return digest, optional, direct


def _validate_catalog_binding(manifest: dict[str, Any], catalog_path: Path) -> tuple[list[str], dict[tuple[str, str], None]]:
    catalog_sha, catalog_packs, catalog_direct = _read_catalog(catalog_path)
    if manifest.get("catalog_sha256") != catalog_sha:
        raise FrozenCacheInstallError("catalog SHA-256 mismatch")
    pack_ids = manifest.get("pack_ids")
    if not isinstance(pack_ids, list) or any(not isinstance(pack, str) for pack in pack_ids):
        raise FrozenCacheInstallError("pack_ids must be a list of strings")
    if len(pack_ids) != len(set(pack_ids)) or set(pack_ids) != set(catalog_packs):
        raise FrozenCacheInstallError("pack_ids differ from the catalog's optional packs")
    return catalog_packs, catalog_direct


def _validate_manifest_files(manifest: dict[str, Any], input_root: Path, pack_ids: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise FrozenCacheInstallError("manifest has no cache files")
    by_path: dict[str, dict[str, Any]] = {}
    casefolded: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {"path", "bytes", "sha256"}:
            raise FrozenCacheInstallError("cache file entry must contain only path, bytes, and sha256")
        relative = _safe_relative(entry.get("path"))
        folded = relative.casefold()
        if relative in by_path or folded in casefolded:
            raise FrozenCacheInstallError("duplicate manifest file path")
        casefolded.add(folded)
        parts = relative.split("/")
        if relative == VERSIONS_FILE:
            pass
        elif len(parts) == 2 and parts[0] in pack_ids and parts[1].endswith(".deb") and parts[1] != ".deb":
            pass
        else:
            raise FrozenCacheInstallError("manifest contains a path outside the exact app-pack cache layout")
        size = _check_size(entry.get("bytes"), "cache file")
        digest = _check_hash(entry.get("sha256"), "cache file")
        source = input_root.joinpath(*parts)
        _reject_symlink_components(source)
        try:
            info = source.stat()
        except OSError as exc:
            raise FrozenCacheInstallError("declared cache file is missing") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            raise FrozenCacheInstallError("cache file type or byte count mismatch")
        if _sha256_file(source) != digest:
            raise FrozenCacheInstallError("file SHA-256 mismatch")
        by_path[relative] = {"path": relative, "bytes": size, "sha256": digest}
    if VERSIONS_FILE not in by_path:
        raise FrozenCacheInstallError("app-pack-versions.tsv missing from manifest")
    debs = {path: entry for path, entry in by_path.items() if path.endswith(".deb")}
    if not debs:
        raise FrozenCacheInstallError("manifest has no package archives")
    for pack in pack_ids:
        if not any(path.startswith(pack + "/") for path in debs):
            raise FrozenCacheInstallError(f"optional pack has no cached archives: {pack}")
    _verify_pack_directory_contents(input_root, pack_ids, set(debs))
    return by_path, debs


def _verify_pack_directory_contents(input_root: Path, pack_ids: list[str], declared_debs: set[str]) -> None:
    actual: set[str] = set()
    for pack in pack_ids:
        directory = input_root / pack
        _reject_symlink_components(directory)
        try:
            info = directory.stat()
        except OSError as exc:
            raise FrozenCacheInstallError(f"optional pack archive directory missing: {pack}") from exc
        if not stat.S_ISDIR(info.st_mode):
            raise FrozenCacheInstallError(f"optional pack archive path is not a directory: {pack}")
        for child in directory.iterdir():
            _reject_symlink_components(child)
            child_info = child.lstat()
            if not stat.S_ISREG(child_info.st_mode) or child.suffix != ".deb":
                raise FrozenCacheInstallError(f"unsafe or unexpected entry in app-pack cache: {pack}/{child.name}")
            actual.add(f"{pack}/{child.name}")
    if actual != declared_debs:
        raise FrozenCacheInstallError("missing or extra pack archive")


def _validate_signed_metadata(evidence: dict[str, Any], input_root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Path]]:
    if set(evidence) != {"status", "metadata", "direct_packages"} or evidence.get("status") != PACKAGES_STATUS:
        raise FrozenCacheInstallError("signed closure evidence is incomplete or not root-verified")
    metadata_rows = evidence.get("metadata")
    identities = evidence.get("direct_packages")
    if not isinstance(metadata_rows, list) or not metadata_rows or not isinstance(identities, list) or not identities:
        raise FrozenCacheInstallError("signed closure metadata or direct identity list is missing")
    metadata_by_sha: dict[str, dict[str, Any]] = {}
    metadata_paths: dict[str, Path] = {}
    seen_paths: set[str] = set()
    has_inrelease = False
    for row in metadata_rows:
        if not isinstance(row, dict) or set(row) != {"path", "role", "bytes", "sha256"}:
            raise FrozenCacheInstallError("signed metadata entry must contain path, role, bytes, and sha256")
        relative = _safe_relative(row.get("path"))
        if relative in seen_paths:
            raise FrozenCacheInstallError("duplicate signed metadata path")
        seen_paths.add(relative)
        role = row.get("role")
        if not isinstance(role, str) or role not in {"InRelease", "Packages"}:
            raise FrozenCacheInstallError("signed metadata role must be InRelease or plain Packages")
        size = _check_size(row.get("bytes"), "signed metadata", maximum=METADATA_LIMIT)
        digest = _check_hash(row.get("sha256"), "signed metadata")
        path = input_root.joinpath(*relative.split("/"))
        _reject_symlink_components(path)
        try:
            info = path.stat()
        except OSError as exc:
            raise FrozenCacheInstallError("signed metadata reference missing") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            raise FrozenCacheInstallError("signed metadata type or byte count mismatch")
        if _sha256_file(path) != digest:
            raise FrozenCacheInstallError("signed metadata SHA-256 mismatch")
        if role == "InRelease":
            has_inrelease = True
        if digest in metadata_by_sha and metadata_by_sha[digest]["role"] != role:
            raise FrozenCacheInstallError("signed metadata digest is assigned conflicting roles")
        metadata_by_sha[digest] = {"path": relative, "role": role, "bytes": size, "sha256": digest}
        metadata_paths[digest] = path
    if not has_inrelease or not any(row["role"] == "Packages" for row in metadata_by_sha.values()):
        raise FrozenCacheInstallError("signed evidence requires InRelease and plain Packages metadata")
    return metadata_by_sha, metadata_paths


def _parse_packages_indexes(identities: list[dict[str, Any]], metadata_by_sha: dict[str, dict[str, Any]], metadata_paths: dict[str, Path]) -> None:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for identity in identities:
        ref = identity["packages_metadata_sha256"]
        if ref not in metadata_by_sha or metadata_by_sha[ref]["role"] != "Packages":
            raise FrozenCacheInstallError("direct package does not reference bound Packages metadata")
        grouped.setdefault(ref, []).append(identity)

    required_fields = {"Package", "Version", "Architecture", "SHA256", "Size"}
    for metadata_sha, wanted_rows in grouped.items():
        wanted_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in wanted_rows:
            key = (row["package"], row["version"], row["architecture"])
            if key in wanted_by_key:
                raise FrozenCacheInstallError("duplicate direct package identity")
            wanted_by_key[key] = row
        found: set[tuple[str, str, str]] = set()
        current: dict[str, str] = {}
        metadata_digest = hashlib.sha256()
        metadata_bytes = 0
        with _open_readonly_regular(metadata_paths[metadata_sha]) as stream:
            for raw_line in stream:
                metadata_digest.update(raw_line)
                metadata_bytes += len(raw_line)
                try:
                    line = raw_line.decode("utf-8", errors="strict")
                except UnicodeDecodeError as exc:
                    raise FrozenCacheInstallError("plain Packages metadata must be UTF-8") from exc
                if line in ("\n", "\r\n"):
                    _check_packages_stanza(current, wanted_by_key, found)
                    current = {}
                    continue
                if line.startswith((" ", "\t")):
                    continue
                raw = line.rstrip("\n")
                if raw.endswith("\r"):
                    raw = raw[:-1]
                key, separator, value = raw.partition(": ")
                if not separator or not key:
                    raise FrozenCacheInstallError("malformed plain Packages metadata line")
                if key in required_fields:
                    if key in current:
                        raise FrozenCacheInstallError("duplicate required field in Packages stanza")
                    current[key] = value
            _check_packages_stanza(current, wanted_by_key, found)
        metadata_record = metadata_by_sha[metadata_sha]
        if metadata_bytes != metadata_record["bytes"] or metadata_digest.hexdigest() != metadata_sha:
            raise FrozenCacheInstallError("Packages metadata changed while validating direct identities")
        if found != set(wanted_by_key):
            raise FrozenCacheInstallError("direct package identity absent from referenced Packages metadata")


def _check_packages_stanza(stanza: dict[str, str], wanted: dict[tuple[str, str, str], dict[str, Any]], found: set[tuple[str, str, str]]) -> None:
    if "Package" not in stanza:
        return
    key = (stanza.get("Package", ""), stanza.get("Version", ""), stanza.get("Architecture", ""))
    row = wanted.get(key)
    if row is None:
        return
    if key in found:
        raise FrozenCacheInstallError("duplicate direct package stanza in Packages metadata")
    if set(stanza) & {"SHA256", "Size"} != {"SHA256", "Size"}:
        raise FrozenCacheInstallError("Packages stanza lacks direct archive hash or size")
    if stanza["SHA256"].lower() != row["sha256"] or not stanza["Size"].isdigit() or int(stanza["Size"]) != row["bytes"]:
        raise FrozenCacheInstallError("direct archive hash or size disagrees with Packages metadata")
    found.add(key)


def _validate_direct_identities(
    evidence: dict[str, Any],
    catalog_direct: dict[tuple[str, str], None],
    file_rows: dict[str, dict[str, Any]],
    version_rows: dict[tuple[str, str], str],
    metadata_by_sha: dict[str, dict[str, Any]],
    metadata_paths: dict[str, Path],
) -> None:
    identities = evidence["direct_packages"]
    if len(identities) != len(catalog_direct):
        raise FrozenCacheInstallError("direct package identity count differs from catalog")
    actual: dict[tuple[str, str], dict[str, Any]] = {}
    for row in identities:
        expected_keys = {"pack", "package", "version", "architecture", "path", "sha256", "packages_metadata_sha256"}
        if not isinstance(row, dict) or set(row) != expected_keys:
            raise FrozenCacheInstallError("direct package identity record is malformed")
        pack, name, version = row.get("pack"), row.get("package"), row.get("version")
        if not isinstance(pack, str) or not isinstance(name, str) or not PACK_NAME.fullmatch(name):
            raise FrozenCacheInstallError("direct package identity name or pack is malformed")
        if not isinstance(version, str) or not VERSION_TOKEN.fullmatch(version):
            raise FrozenCacheInstallError("direct package version is malformed")
        architecture = row.get("architecture")
        if not isinstance(architecture, str) or architecture not in {"amd64", "all"}:
            raise FrozenCacheInstallError("direct package architecture is not amd64 or all")
        relative = _safe_relative(row.get("path"))
        digest = _check_hash(row.get("sha256"), "direct archive")
        packages_sha = _check_hash(row.get("packages_metadata_sha256"), "Packages metadata reference")
        key = (pack, name)
        if key not in catalog_direct or key in actual:
            raise FrozenCacheInstallError("direct package identity is extra or duplicated")
        if version_rows.get(key) != version:
            raise FrozenCacheInstallError("version selection disagrees with APT Packages evidence")
        path_parts = relative.split("/")
        if len(path_parts) != 2 or path_parts[0] != pack:
            raise FrozenCacheInstallError("direct archive path does not match its package pack")
        filename = path_parts[1]
        if not filename.startswith(name + "_") or not filename.endswith(".deb"):
            raise FrozenCacheInstallError("direct archive path does not match its package identity")
        file_row = file_rows.get(relative)
        if file_row is None or file_row["sha256"] != digest:
            raise FrozenCacheInstallError("direct package identity does not match declared archive bytes")
        if packages_sha not in metadata_by_sha or metadata_by_sha[packages_sha]["role"] != "Packages":
            raise FrozenCacheInstallError("direct package does not reference bound Packages metadata")
        actual[key] = {**row, "bytes": file_row["bytes"]}
    if set(actual) != set(catalog_direct):
        raise FrozenCacheInstallError("direct package identities differ from catalog")
    _parse_packages_indexes(list(actual.values()), metadata_by_sha, metadata_paths)


def _parse_versions(path: Path, file_row: dict[str, Any], catalog_direct: dict[tuple[str, str], None]) -> dict[tuple[str, str], str]:
    with _open_readonly_regular(path) as stream:
        raw = stream.read()
    if len(raw) != file_row["bytes"] or hashlib.sha256(raw).hexdigest() != file_row["sha256"]:
        raise FrozenCacheInstallError("app-pack-versions.tsv changed during validation")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FrozenCacheInstallError("app-pack-versions.tsv must be UTF-8") from exc
    if "\r" in text or not text.endswith("\n"):
        raise FrozenCacheInstallError("app-pack-versions.tsv must use canonical LF lines")
    lines = text.splitlines()
    if not lines or lines[0] != "pack\tpackage\tversion":
        raise FrozenCacheInstallError("app-pack-versions.tsv header mismatch")
    versions: dict[tuple[str, str], str] = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 3:
            raise FrozenCacheInstallError("malformed app-pack-versions.tsv row")
        pack, package, version = parts
        key = (pack, package)
        if key not in catalog_direct or key in versions or not VERSION_TOKEN.fullmatch(version):
            raise FrozenCacheInstallError("version rows differ from catalog or contain duplicates")
        versions[key] = version
    if set(versions) != set(catalog_direct):
        raise FrozenCacheInstallError("version rows differ from catalog")
    return versions


def _copy_verified(source: Path, target: Path, row: dict[str, Any]) -> None:
    _reject_symlink_components(source)
    target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    _reject_symlink_components(target.parent)
    digest = hashlib.sha256()
    size = 0
    with _open_readonly_regular(source) as src, target.open("xb") as dst:
        while chunk := src.read(FILE_CHUNK):
            size += len(chunk)
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    if size != row["bytes"] or digest.hexdigest() != row["sha256"]:
        target.unlink(missing_ok=True)
        raise FrozenCacheInstallError("cache file changed while copying")
    os.chmod(target, 0o644)


def _safe_remove_stage(stage: Path, parent: Path, identity: tuple[int, int]) -> None:
    try:
        if not stage.exists() or stage.is_symlink():
            return
        current = stage.lstat()
        safe_parent = stage.resolve(strict=True).parent == parent.resolve(strict=True)
        owned = (current.st_dev, current.st_ino) == identity and stage.name.startswith(".herizon-frozen-app-cache-stage-")
        if safe_parent and owned:
            shutil.rmtree(stage)
    except OSError:
        pass


def install_frozen_app_pack_cache(input_root: Path | str, output: Path | str, manifest_sha256: str, catalog: Path | str) -> dict[str, Any]:
    """Verify all cache/evidence bytes, then atomically install a new cache directory."""
    if not isinstance(manifest_sha256, str) or not HEX_SHA256.fullmatch(manifest_sha256):
        raise FrozenCacheInstallError("invalid manifest SHA-256")
    root = Path(input_root)
    _reject_symlink_components(root)
    try:
        root_stat = root.stat()
    except OSError as exc:
        raise FrozenCacheInstallError("input root unavailable") from exc
    if not stat.S_ISDIR(root_stat.st_mode):
        raise FrozenCacheInstallError("input root must be a directory")
    manifest_path = root / "manifest.json"
    manifest = _read_json(manifest_path, "frozen cache manifest", manifest_sha256)
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise FrozenCacheInstallError("unexpected frozen cache manifest schema")
    catalog_path = Path(catalog)
    pack_ids, catalog_direct = _validate_catalog_binding(manifest, catalog_path)

    output_path = Path(os.path.abspath(os.fspath(output)))
    _reject_symlink_components(output_path)
    if output_path.exists() or output_path.is_symlink():
        raise FrozenCacheInstallError("output directory must be new")
    root_absolute = Path(os.path.abspath(os.fspath(root)))
    if output_path == root_absolute or root_absolute in output_path.parents or output_path in root_absolute.parents:
        raise FrozenCacheInstallError("input and output roots overlap")

    file_rows, deb_rows = _validate_manifest_files(manifest, root, pack_ids)
    evidence = manifest.get("signed_closure_evidence")
    if not isinstance(evidence, dict):
        raise FrozenCacheInstallError("signed closure evidence missing")
    metadata_by_sha, metadata_paths = _validate_signed_metadata(evidence, root)
    versions = _parse_versions(root / VERSIONS_FILE, file_rows[VERSIONS_FILE], catalog_direct)
    _validate_direct_identities(evidence, catalog_direct, file_rows, versions, metadata_by_sha, metadata_paths)

    parent = output_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_components(parent)
    stage = Path(tempfile.mkdtemp(prefix=".herizon-frozen-app-cache-stage-", dir=parent))
    stage_info = stage.lstat()
    stage_identity = (stage_info.st_dev, stage_info.st_ino)
    try:
        for relative, row in sorted(file_rows.items()):
            source = root.joinpath(*relative.split("/"))
            target = stage.joinpath(*relative.split("/"))
            _copy_verified(source, target, row)
        for pack in pack_ids:
            directory = stage / pack
            os.chmod(directory, 0o755)
        os.chmod(stage, 0o755)
        _reject_symlink_components(output_path)
        if output_path.exists() or output_path.is_symlink():
            raise FrozenCacheInstallError("output directory appeared during install")
        os.replace(stage, output_path)
    except Exception:
        _safe_remove_stage(stage, parent, stage_identity)
        raise
    return {
        "status": "FROZEN_CACHE_HASHES_VERIFIED_COPIED",
        "manifest_sha256": manifest_sha256,
        "catalog_sha256": manifest["catalog_sha256"],
        "signed_closure_status": PACKAGES_STATUS,
        "pack_ids": pack_ids,
        "archive_count": len(deb_rows),
        "direct_package_count": len(catalog_direct),
        "file_count": len(file_rows),
        "copied_files": [dict(row) for _, row in sorted(file_rows.items())],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    args = parser.parse_args(argv)
    if os.environ.get("HERIZON_IMAGE_BUILD") != "1":
        parser.error("HERIZON_IMAGE_BUILD=1 is required")
    try:
        result = install_frozen_app_pack_cache(args.input_root, args.output, args.manifest_sha256, args.catalog)
    except (FrozenCacheInstallError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
