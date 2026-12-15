#!/usr/bin/env python3
"""Validate and copy only recipient ISO notice files into the installed image."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

MANIFEST_SCHEMA = "herizon-recipient-delivery-manifest-v1"
DELIVERY_SCHEMA = "herizon-recipient-delivery-instructions-v1"
ASSEMBLY_RECEIPT_SCHEMA = "herizon-recipient-delivery-receipt-v1"
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
TEXT_SUFFIXES = {".copyright", ".txt", ".md", ".json"}
PRIVATE_KEY_MARKERS = (
    b"-----begin private key-----",
    b"-----begin encrypted private key-----",
    b"-----begin rsa private key-----",
    b"-----begin ec private key-----",
    b"-----begin dsa private key-----",
    b"-----begin openssh private key-----",
)
CHUNK_BYTES = 1024 * 1024


class NoticeInstallError(ValueError):
    """Input or copy failed closed validation."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise NoticeInstallError("unsafe relative path")
    if value.startswith("/") or PurePosixPath(value).is_absolute() or PureWindowsPath(value).drive:
        raise NoticeInstallError("absolute path rejected")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts) or ":" in value:
        raise NoticeInstallError("non-canonical or drive-like path rejected")
    normalized = PurePosixPath(value).as_posix()
    if normalized != value:
        raise NoticeInstallError("non-canonical relative path rejected")
    return normalized


def _reject_symlink_components(path: Path) -> None:
    absolute = Path(os.path.abspath(os.fspath(path)))
    components = list(reversed(absolute.parents)) + [absolute]
    for component in components:
        try:
            mode = component.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise NoticeInstallError("symlink path rejected")


def _read_json(path: Path, label: str) -> dict[str, Any]:
    _reject_symlink_components(path)
    if not path.is_file():
        raise NoticeInstallError(f"{label} missing")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NoticeInstallError(f"{label} is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise NoticeInstallError(f"{label} must be a JSON object")
    return value


def _validate_digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or not HEX_SHA256.fullmatch(value):
        raise NoticeInstallError(f"invalid {label} SHA-256")
    return value


def _validate_manifest(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise NoticeInstallError("unexpected recipient manifest schema")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise NoticeInstallError("recipient manifest has no file entries")
    by_destination: dict[str, dict[str, Any]] = {}
    iso: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise NoticeInstallError("manifest file entry must be an object")
        dest = _safe_relative(entry.get("destination"))
        _safe_relative(entry.get("source_path"))
        if dest in by_destination:
            raise NoticeInstallError("duplicate manifest destination")
        size = entry.get("bytes")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise NoticeInstallError("invalid manifest file size")
        digest = _validate_digest(entry.get("sha256"), "manifest file")
        channel = entry.get("channel")
        if channel == "ISO_NOTICE":
            if not dest.startswith("iso-notices/"):
                raise NoticeInstallError("ISO_NOTICE destination is outside iso-notices")
            iso[dest] = entry
        elif channel == "SOURCE_SIDECAR":
            if not dest.startswith("corresponding-source/"):
                raise NoticeInstallError("SOURCE_SIDECAR destination is outside corresponding-source")
        else:
            raise NoticeInstallError("unknown recipient file channel")
        by_destination[dest] = {**entry, "bytes": size, "sha256": digest}
    if not iso:
        raise NoticeInstallError("manifest has no ISO notice files")
    source_offer = manifest.get("debian_source_offer")
    if not isinstance(source_offer, dict) or source_offer.get("binding_status") != "VERIFIED_SIGNED_SOURCES_BINDING":
        raise NoticeInstallError("manifest lacks verified source binding metadata")
    for field in ("manifest_sha256", "binding_receipt_sha256", "payload_equivalence_receipt_sha256"):
        _validate_digest(source_offer.get(field), f"source offer {field}")
    if not isinstance(source_offer.get("source_objects"), int) or source_offer["source_objects"] <= 0:
        raise NoticeInstallError("invalid source object count")
    if not isinstance(source_offer.get("planned_bytes"), int) or source_offer["planned_bytes"] <= 0:
        raise NoticeInstallError("invalid source byte count")
    base_offer = manifest.get("installed_base_source_offer")
    if not isinstance(base_offer, dict):
        raise NoticeInstallError("manifest lacks installed-base corresponding-source metadata")
    for field in ("manifest_sha256", "binding_receipt_sha256", "initial_download_receipt_sha256", "completion_receipt_sha256", "inventory_sha256"):
        _validate_digest(base_offer.get(field), f"installed-base source offer {field}")
    for field in ("source_objects", "source_versions", "planned_bytes"):
        value = base_offer.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise NoticeInstallError(f"invalid installed-base source {field}")
    compiled_offer = manifest.get("compiled_dependencies_source_offer")
    if not isinstance(compiled_offer, dict) or compiled_offer.get("status") != "VERIFIED_SIGNED_SOURCES_BINDING":
        raise NoticeInstallError("manifest lacks verified compiled-dependencies corresponding-source metadata")
    for field in ("manifest_sha256", "binding_receipt_sha256", "initial_download_receipt_sha256", "completion_receipt_sha256"):
        _validate_digest(compiled_offer.get(field), f"compiled-dependencies source offer {field}")
    for field in ("source_objects", "source_versions", "planned_bytes"):
        value = compiled_offer.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise NoticeInstallError(f"invalid compiled-dependencies source {field}")
    return iso


def _expected_delivery_record(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: entry[key] for key in ("destination", "bytes", "sha256", "channel", "role")}


def _validate_delivery(delivery: dict[str, Any], manifest: dict[str, Any], manifest_sha256: str) -> None:
    if delivery.get("schema") != DELIVERY_SCHEMA or delivery.get("recipient_manifest_sha256") != manifest_sha256:
        raise NoticeInstallError("DELIVERY.json is not bound to the recipient manifest")
    if delivery.get("delivery_status") != "LOCAL_SOURCE_PAYLOAD_HASH_VERIFIED_PUBLIC_ACCESS_PENDING":
        raise NoticeInstallError("delivery status does not report local-only source availability")
    if delivery.get("source_delivery_status") != "LOCAL_SIGNED_INDEX_BOUND_SOURCE_OBJECTS_HASH_VERIFIED_NOT_PUBLIC":
        raise NoticeInstallError("source delivery status is not the expected local-only state")
    availability = delivery.get("source_availability")
    source_offer = manifest["debian_source_offer"]
    if not isinstance(availability, dict):
        raise NoticeInstallError("source availability metadata missing")
    partial_receipt_sha256 = _validate_digest(
        availability.get("partial_download_receipt_sha256"), "partial source download receipt"
    )
    completion_receipt_sha256 = _validate_digest(
        availability.get("download_completion_receipt_sha256"), "source download completion receipt"
    )
    for field, canonical in (
        ("partial_download_receipt_sha256", partial_receipt_sha256),
        ("download_completion_receipt_sha256", completion_receipt_sha256),
    ):
        if field in delivery:
            alias = _validate_digest(delivery[field], f"legacy top-level {field}")
            if alias != canonical:
                raise NoticeInstallError("top-level source receipt pin conflicts with source_availability")
    expected_availability = {
        "local_status": "COMPLETE_HASH_VERIFIED",
        "public_access_status": "NOT_PUBLIC_PENDING_M20",
        "release_url": None,
        "release_url_status": "PLANNED_PENDING_ACTIVATION",
        "offer_sha256": source_offer["manifest_sha256"],
        "binding_receipt_sha256": source_offer["binding_receipt_sha256"],
        "offer_equivalence_receipt_sha256": source_offer["payload_equivalence_receipt_sha256"],
        "partial_download_receipt_sha256": partial_receipt_sha256,
        "download_completion_receipt_sha256": completion_receipt_sha256,
        "expected_object_count": source_offer["source_objects"],
        "expected_bytes": source_offer["planned_bytes"],
    }
    if any(availability.get(key) != value for key, value in expected_availability.items()):
        raise NoticeInstallError("source availability metadata disagrees with the manifest or promises public access")
    base_offer = manifest["installed_base_source_offer"]
    source_sets = delivery.get("source_sets")
    if not isinstance(source_sets, list) or len(source_sets) != 3 or any(not isinstance(item, dict) for item in source_sets):
        raise NoticeInstallError("delivery must enumerate all three source sets")
    app_set, base_set, compiled_set = source_sets
    expected_app_set = {
        "id": "app-packs", "offer_sha256": source_offer["manifest_sha256"],
        "binding_receipt_sha256": source_offer["binding_receipt_sha256"],
        "partial_download_receipt_sha256": partial_receipt_sha256,
        "completion_receipt_sha256": completion_receipt_sha256,
        "source_objects": source_offer["source_objects"], "planned_bytes": source_offer["planned_bytes"],
        "status": "LOCAL_COMPLETE_HASH_VERIFIED_NOT_PUBLIC",
    }
    expected_base_set = {
        "id": "installed-base", "offer_sha256": base_offer["manifest_sha256"],
        "binding_receipt_sha256": base_offer["binding_receipt_sha256"],
        "initial_download_receipt_sha256": base_offer["initial_download_receipt_sha256"],
        "completion_receipt_sha256": base_offer["completion_receipt_sha256"],
        "source_objects": base_offer["source_objects"], "source_versions": base_offer["source_versions"],
        "planned_bytes": base_offer["planned_bytes"], "inventory_sha256": base_offer["inventory_sha256"],
        "status": "LOCAL_COMPLETE_HASH_VERIFIED_NOT_PUBLIC",
    }
    if any(app_set.get(key) != value for key, value in expected_app_set.items()) or any(base_set.get(key) != value for key, value in expected_base_set.items()):
        raise NoticeInstallError("delivery source-set metadata disagrees with the pinned manifest")
    compiled_offer = manifest["compiled_dependencies_source_offer"]
    expected_compiled_set = {
        "id": "compiled-dependencies", "offer_sha256": compiled_offer["manifest_sha256"],
        "binding_receipt_sha256": compiled_offer["binding_receipt_sha256"],
        "initial_download_receipt_sha256": compiled_offer["initial_download_receipt_sha256"],
        "completion_receipt_sha256": compiled_offer["completion_receipt_sha256"],
        "source_objects": compiled_offer["source_objects"], "source_versions": compiled_offer["source_versions"],
        "planned_bytes": compiled_offer["planned_bytes"], "status": "LOCAL_COMPLETE_HASH_VERIFIED_NOT_PUBLIC",
    }
    if any(compiled_set.get(key) != value for key, value in expected_compiled_set.items()):
        raise NoticeInstallError("compiled-dependencies source-set metadata disagrees with the pinned manifest")
    for key, label in (("offer_bytes", "base source offer"), ("initial_receipt_bytes", "base initial receipt"), ("completion_receipt_bytes", "base completion receipt"), ("inventory_summary_bytes", "sanitized base inventory")):
        if not isinstance(base_set.get(key), int) or isinstance(base_set.get(key), bool) or base_set[key] <= 0:
            raise NoticeInstallError(f"invalid {label} byte count")
    _validate_digest(base_set.get("inventory_summary_sha256"), "sanitized installed-base inventory")
    records = delivery.get("files")
    if not isinstance(records, list):
        raise NoticeInstallError("DELIVERY.json file list missing")
    seen: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict):
            raise NoticeInstallError("DELIVERY.json file entry must be an object")
        dest = _safe_relative(record.get("path"))
        if dest in seen:
            raise NoticeInstallError("duplicate DELIVERY.json file entry")
        seen[dest] = record
    expected = {path: _expected_delivery_record(entry) for path, entry in ((x["destination"], x) for x in manifest["files"])}
    if set(seen) != set(expected):
        raise NoticeInstallError("DELIVERY.json file set differs from recipient manifest")
    for path, want in expected.items():
        got = seen[path]
        actual = {"destination": path, "bytes": got.get("bytes"), "sha256": got.get("sha256"), "channel": got.get("channel"), "role": got.get("role")}
        if actual != want:
            raise NoticeInstallError("DELIVERY.json entry differs from recipient manifest")


def _validate_assembly_receipt(receipt: dict[str, Any], manifest: dict[str, Any], manifest_sha256: str, delivery: dict[str, Any], delivery_bytes: int, delivery_sha256: str) -> None:
    if receipt.get("schema") != ASSEMBLY_RECEIPT_SCHEMA or receipt.get("recipient_manifest_sha256") != manifest_sha256:
        raise NoticeInstallError("assembly receipt is not bound to the recipient manifest")
    if receipt.get("source_payload_status") != "LOCAL_VERIFIED_COMPLETE" or receipt.get("source_public_access_status") != "NOT_PUBLIC_PENDING_M20":
        raise NoticeInstallError("assembly receipt does not report local-only verified source status")
    if receipt.get("source_release_url") is not None or receipt.get("source_release_url_status") != "PLANNED_PENDING_ACTIVATION":
        raise NoticeInstallError("assembly receipt claims an unactivated source URL")
    if receipt.get("source_delivery_status") != "LOCAL_SIGNED_INDEX_BOUND_SOURCE_OBJECTS_HASH_VERIFIED_NOT_PUBLIC":
        raise NoticeInstallError("assembly receipt has unexpected source delivery status")
    entries = receipt.get("files")
    if not isinstance(entries, list):
        raise NoticeInstallError("assembly receipt file list missing")
    by_path: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise NoticeInstallError("assembly receipt file entry must be an object")
        path = _safe_relative(entry.get("destination"))
        if path in by_path:
            raise NoticeInstallError("duplicate assembly receipt destination")
        by_path[path] = entry
    if receipt.get("file_count") != len(entries) or receipt.get("verified_bytes") != sum(entry.get("bytes", -1) for entry in entries):
        raise NoticeInstallError("assembly receipt file count or verified byte total mismatch")
    source_offer = manifest["debian_source_offer"]
    expected_objects = source_offer["source_objects"]
    expected_source_bytes = source_offer["planned_bytes"]
    object_prefix = "corresponding-source/debian/objects/sha256/"
    object_entries = {path: entry for path, entry in by_path.items() if path.startswith(object_prefix)}
    if len(object_entries) != expected_objects or sum(entry.get("bytes", -1) for entry in object_entries.values()) != expected_source_bytes:
        raise NoticeInstallError("assembly receipt source object count or byte total mismatch")
    object_digests: set[str] = set()
    for path, entry in object_entries.items():
        digest = _validate_digest(entry.get("sha256"), "source object")
        if path != object_prefix + digest or digest in object_digests or entry.get("status") != "COPIED_AND_HASH_VERIFIED":
            raise NoticeInstallError("assembly receipt contains an invalid source object record")
        object_digests.add(digest)
    partial_path = "corresponding-source/debian/download-attempt-partial-receipt.json"
    complete_path = "corresponding-source/debian/download-completion-receipt.json"
    availability = delivery["source_availability"]
    receipt_pins = (
        (partial_path, availability["partial_download_receipt_sha256"]),
        (complete_path, availability["download_completion_receipt_sha256"]),
    )
    for path, expected_sha256 in receipt_pins:
        entry = by_path.get(path)
        if not entry or entry.get("sha256") != expected_sha256 or not isinstance(entry.get("bytes"), int) or entry["bytes"] <= 0 or entry.get("status") != "COPIED_AND_HASH_VERIFIED":
            raise NoticeInstallError("assembly receipt download-receipt references mismatch")
    if receipt.get("source_sets") != delivery.get("source_sets"):
        raise NoticeInstallError("assembly receipt source sets differ from DELIVERY.json")
    base_offer = manifest["installed_base_source_offer"]
    base_set = delivery["source_sets"][1]
    base_prefix = "corresponding-source/debian/installed-base/objects/sha256/"
    base_objects = {path: entry for path, entry in by_path.items() if path.startswith(base_prefix)}
    if len(base_objects) != base_offer["source_objects"] or sum(entry.get("bytes", -1) for entry in base_objects.values()) != base_offer["planned_bytes"]:
        raise NoticeInstallError("installed-base source object count or byte total mismatch")
    for path, entry in base_objects.items():
        digest = _validate_digest(entry.get("sha256"), "installed-base source object")
        if (path != base_prefix + digest or not isinstance(entry.get("bytes"), int)
                or isinstance(entry.get("bytes"), bool) or entry["bytes"] <= 0
                or entry.get("status") != "COPIED_AND_HASH_VERIFIED"):
            raise NoticeInstallError("assembly receipt contains an invalid installed-base object record")
    compiled_offer = manifest["compiled_dependencies_source_offer"]
    compiled_set = delivery["source_sets"][2]
    compiled_prefix = "corresponding-source/debian/compiled-dependencies/objects/sha256/"
    compiled_objects = {path: entry for path, entry in by_path.items() if path.startswith(compiled_prefix)}
    if len(compiled_objects) != compiled_offer["source_objects"] or sum(entry.get("bytes", -1) for entry in compiled_objects.values()) != compiled_offer["planned_bytes"]:
        raise NoticeInstallError("compiled-dependencies source object count or byte total mismatch")
    for path, entry in compiled_objects.items():
        digest = _validate_digest(entry.get("sha256"), "compiled-dependencies source object")
        if (path != compiled_prefix + digest or not isinstance(entry.get("bytes"), int)
                or isinstance(entry.get("bytes"), bool) or entry["bytes"] <= 0
                or entry.get("status") != "COPIED_AND_HASH_VERIFIED"):
            raise NoticeInstallError("assembly receipt contains an invalid compiled-dependencies source object record")
    base_meta = {
        "corresponding-source/debian/installed-base/source-offer-manifest.json": (base_offer["manifest_sha256"], base_set["offer_bytes"]),
        "corresponding-source/debian/installed-base/initial-download-receipt.json": (base_offer["initial_download_receipt_sha256"], base_set["initial_receipt_bytes"]),
        "corresponding-source/debian/installed-base/download-completion-receipt.json": (base_offer["completion_receipt_sha256"], base_set["completion_receipt_bytes"]),
        "corresponding-source/debian/installed-base/installed-package-source-inventory.json": (base_set["inventory_summary_sha256"], base_set["inventory_summary_bytes"]),
    }
    for path, (digest, size) in base_meta.items():
        entry = by_path.get(path)
        if not entry or entry.get("sha256") != digest or entry.get("bytes") != size or entry.get("status") not in {"COPIED_AND_HASH_VERIFIED", "GENERATED_FROM_PINNED_INVENTORY"}:
            raise NoticeInstallError("installed-base source metadata receipt mismatch")
    compiled_meta = {
        "corresponding-source/debian/compiled-dependencies/source-offer-manifest.json": (compiled_offer["manifest_sha256"], compiled_set.get("offer_bytes")),
        "corresponding-source/debian/compiled-dependencies/initial-download-receipt.json": (compiled_offer["initial_download_receipt_sha256"], compiled_set.get("initial_receipt_bytes")),
        "corresponding-source/debian/compiled-dependencies/download-completion-receipt.json": (compiled_offer["completion_receipt_sha256"], compiled_set.get("completion_receipt_bytes")),
    }
    for path, (digest, size) in compiled_meta.items():
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise NoticeInstallError("invalid compiled-dependencies metadata byte count")
        entry = by_path.get(path)
        if not entry or entry.get("sha256") != digest or entry.get("bytes") != size or entry.get("status") != "COPIED_AND_HASH_VERIFIED":
            raise NoticeInstallError("compiled-dependencies source metadata receipt mismatch")
    wanted = {x["destination"]: {**x, "status": "COPIED_AND_HASH_VERIFIED"} for x in manifest["files"]}
    wanted["iso-notices/DELIVERY.json"] = {"bytes": delivery_bytes, "sha256": delivery_sha256, "status": "GENERATED_HASH_BOUND_INSTRUCTIONS"}
    wanted.update({path: {"status": "COPIED_AND_HASH_VERIFIED"} for path in object_entries})
    wanted.update({path: {"status": "COPIED_AND_HASH_VERIFIED"} for path in base_objects})
    wanted.update({path: {"status": "COPIED_AND_HASH_VERIFIED"} for path in compiled_objects})
    wanted[partial_path] = {"status": "COPIED_AND_HASH_VERIFIED", "sha256": availability["partial_download_receipt_sha256"]}
    wanted[complete_path] = {"status": "COPIED_AND_HASH_VERIFIED", "sha256": availability["download_completion_receipt_sha256"]}
    wanted.update({path: {"status": "COPIED_AND_HASH_VERIFIED", "sha256": digest, "bytes": size} for path, (digest, size) in base_meta.items() if path != "corresponding-source/debian/installed-base/installed-package-source-inventory.json"})
    inventory_path = "corresponding-source/debian/installed-base/installed-package-source-inventory.json"
    wanted[inventory_path] = {"status": "GENERATED_FROM_PINNED_INVENTORY", "sha256": base_set["inventory_summary_sha256"], "bytes": base_set["inventory_summary_bytes"]}
    wanted.update({path: {"status": "COPIED_AND_HASH_VERIFIED", "sha256": digest, "bytes": size} for path, (digest, size) in compiled_meta.items()})
    if set(by_path) != set(wanted):
        raise NoticeInstallError("assembly receipt file set differs from manifest and source payload records")
    for path, expected in wanted.items():
        entry = by_path[path]
        if "bytes" in expected and entry.get("bytes") != expected["bytes"]:
            raise NoticeInstallError("assembly receipt file size mismatch")
        if "sha256" in expected and entry.get("sha256") != expected["sha256"]:
            raise NoticeInstallError("assembly receipt file digest mismatch")
        if entry.get("status") != expected["status"]:
            raise NoticeInstallError("assembly receipt copy status mismatch")
    wanted_iso = {path for path in wanted if path.startswith("iso-notices/")}
    actual_iso = {path for path in by_path if path.startswith("iso-notices/")}
    if actual_iso != wanted_iso:
        raise NoticeInstallError("assembly receipt ISO file set differs from notice manifest")


def _scan_private_key_markers(path: Path) -> None:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return
    tail = b""
    carry = max(len(marker) for marker in PRIVATE_KEY_MARKERS) - 1
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(CHUNK_BYTES)
            if not chunk:
                return
            lowered = (tail + chunk).lower()
            if any(marker in lowered for marker in PRIVATE_KEY_MARKERS):
                raise NoticeInstallError("private-key marker found in text notice")
            tail = lowered[-carry:]


def _verify_file(path: Path, expected_size: int, expected_sha256: str, scan_text: bool) -> None:
    _reject_symlink_components(path)
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise NoticeInstallError("ISO notice file missing") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_size != expected_size:
        raise NoticeInstallError("ISO notice file type or size mismatch")
    if _sha256_file(path) != expected_sha256:
        raise NoticeInstallError("ISO notice file SHA-256 mismatch")
    if scan_text:
        _scan_private_key_markers(path)


def _list_iso_files(iso_root: Path) -> set[str]:
    _reject_symlink_components(iso_root)
    if not iso_root.is_dir():
        raise NoticeInstallError("iso-notices directory missing")
    actual: set[str] = set()
    for current, directories, files in os.walk(iso_root, followlinks=False):
        current_path = Path(current)
        for name in list(directories):
            child = current_path / name
            if child.is_symlink():
                raise NoticeInstallError("symlink directory under iso-notices")
        for name in files:
            child = current_path / name
            if child.is_symlink() or not child.is_file():
                raise NoticeInstallError("symlink or non-file under iso-notices")
            actual.add(child.relative_to(iso_root.parent).as_posix())
    return actual


def _copy_verified(source: Path, destination: Path, expected_size: int, expected_sha256: str) -> dict[str, Any]:
    _reject_symlink_components(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_components(destination.parent)
    temporary = destination.with_name(destination.name + ".part")
    if temporary.exists() or temporary.is_symlink() or destination.exists() or destination.is_symlink():
        raise NoticeInstallError("unexpected file in fresh staging directory")
    digest = hashlib.sha256()
    size = 0
    try:
        with source.open("rb") as src, temporary.open("xb") as dst:
            while True:
                chunk = src.read(CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        if size != expected_size or digest.hexdigest() != expected_sha256:
            raise NoticeInstallError("copy size or SHA-256 mismatch")
        os.replace(temporary, destination)
    except Exception:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise
    return {"path": destination.name, "bytes": size, "sha256": digest.hexdigest()}


def _write_json_new(path: Path, value: dict[str, Any]) -> tuple[int, str]:
    raw = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode("utf-8")
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return len(raw), hashlib.sha256(raw).hexdigest()


def install_source_notices(input_root: Path | str, output: Path | str, manifest_sha256: str, receipt_sha256: str) -> dict[str, Any]:
    """Validate the assembled packet and atomically copy only ISO_NOTICE data."""
    manifest_sha256 = _validate_digest(manifest_sha256.lower() if isinstance(manifest_sha256, str) else manifest_sha256, "recipient manifest")
    receipt_sha256 = _validate_digest(receipt_sha256.lower() if isinstance(receipt_sha256, str) else receipt_sha256, "assembly receipt")
    source_root = Path(input_root)
    _reject_symlink_components(source_root)
    if not source_root.is_dir():
        raise NoticeInstallError("input packet root missing")
    manifest_path = source_root / "recipient-delivery-manifest.json"
    receipt_path = source_root / "DELIVERY-RECEIPT.json"
    delivery_path = source_root / "iso-notices" / "DELIVERY.json"
    for path in (manifest_path, receipt_path, delivery_path):
        _reject_symlink_components(path)
        if not path.is_file():
            raise NoticeInstallError("required packet metadata missing")
    actual_manifest_sha = _sha256_file(manifest_path)
    actual_receipt_sha = _sha256_file(receipt_path)
    if actual_manifest_sha != manifest_sha256:
        raise NoticeInstallError("recipient manifest SHA-256 mismatch")
    if actual_receipt_sha != receipt_sha256:
        raise NoticeInstallError("assembly receipt SHA-256 mismatch")
    manifest = _read_json(manifest_path, "recipient manifest")
    iso_entries = _validate_manifest(manifest)
    delivery = _read_json(delivery_path, "DELIVERY.json")
    _validate_delivery(delivery, manifest, manifest_sha256)
    delivery_bytes = delivery_path.stat().st_size
    delivery_sha = _sha256_file(delivery_path)
    receipt = _read_json(receipt_path, "assembly receipt")
    _validate_assembly_receipt(receipt, manifest, manifest_sha256, delivery, delivery_bytes, delivery_sha)
    wanted = set(iso_entries) | {"iso-notices/DELIVERY.json"}
    actual = _list_iso_files(source_root / "iso-notices")
    if actual != wanted:
        raise NoticeInstallError("iso-notices tree has missing or unlisted files")
    total_bytes = 0
    for destination, entry in iso_entries.items():
        relative = _safe_relative(destination)
        source = source_root.joinpath(*relative.split("/"))
        scan = source.suffix.lower() in TEXT_SUFFIXES
        _verify_file(source, entry["bytes"], entry["sha256"], scan)
        total_bytes += entry["bytes"]
    _verify_file(delivery_path, delivery_bytes, delivery_sha, True)
    total_bytes += delivery_bytes
    output_path = Path(os.path.abspath(os.fspath(output)))
    _reject_symlink_components(output_path)
    if output_path.exists() or output_path.is_symlink():
        raise NoticeInstallError("output directory must be new")
    parent = output_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_components(parent)
    stage = Path(tempfile.mkdtemp(prefix=".herizon-source-supplement-stage-", dir=parent))
    stage_stat = stage.lstat()
    stage_identity = (stage_stat.st_dev, stage_stat.st_ino)
    token = uuid.uuid4().hex
    marker = stage / ".stage-owner"
    marker.write_text(token, encoding="ascii")
    try:
        copied: list[dict[str, Any]] = []
        for name, source, size, digest in (
            ("recipient-delivery-manifest.json", manifest_path, manifest_path.stat().st_size, manifest_sha256),
            ("DELIVERY-RECEIPT.json", receipt_path, receipt_path.stat().st_size, receipt_sha256),
        ):
            rec = _copy_verified(source, stage / name, size, digest)
            rec["path"] = name
            copied.append(rec)
        for destination, entry in sorted(iso_entries.items()):
            relative = _safe_relative(destination)
            source = source_root.joinpath(*relative.split("/"))
            target = stage.joinpath(*relative.split("/"))
            rec = _copy_verified(source, target, entry["bytes"], entry["sha256"])
            rec["path"] = relative
            copied.append(rec)
        delivery_copy = stage / "iso-notices" / "DELIVERY.json"
        copied_delivery = _copy_verified(delivery_path, delivery_copy, delivery_bytes, delivery_sha)
        copied_delivery["path"] = "iso-notices/DELIVERY.json"
        copied.append(copied_delivery)
        copy_receipt = {
            "schema": "herizon-source-notice-copy-receipt-v1",
            "recipient_manifest_sha256": manifest_sha256,
            "assembly_receipt_sha256": receipt_sha256,
            "iso_notice_file_count": len(iso_entries) + 1,
            "iso_notice_bytes": total_bytes,
            "source_payload_status": "LOCAL_VERIFIED_COMPLETE",
            "source_public_access_status": "NOT_PUBLIC_PENDING_M20",
            "source_release_url": None,
            "source_release_url_status": "PLANNED_PENDING_ACTIVATION",
            "copied_files": sorted(copied, key=lambda item: item["path"]),
        }
        _write_json_new(stage / "SOURCE-NOTICE-COPY-RECEIPT.json", copy_receipt)
        marker.unlink()
        os.replace(stage, output_path)
        return copy_receipt
    except Exception:
        try:
            if stage.exists() and not stage.is_symlink():
                current = stage.lstat()
                safe_parent = stage.resolve(strict=True).parent == parent.resolve(strict=True)
                owned = (current.st_dev, current.st_ino) == stage_identity and stage.name.startswith(".herizon-source-supplement-stage-")
                if safe_parent and owned:
                    shutil.rmtree(stage)
        except Exception:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--receipt-sha256", required=True)
    args = parser.parse_args()
    if os.environ.get("HERIZON_IMAGE_BUILD") != "1":
        parser.error("HERIZON_IMAGE_BUILD=1 is required")
    result = install_source_notices(args.input_root, args.output, args.manifest_sha256, args.receipt_sha256)
    print(json.dumps({"iso_notice_file_count": result["iso_notice_file_count"], "iso_notice_bytes": result["iso_notice_bytes"], "source_payload_status": result["source_payload_status"], "source_public_access_status": result["source_public_access_status"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
