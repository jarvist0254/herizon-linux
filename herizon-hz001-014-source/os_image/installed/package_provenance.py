#!/usr/bin/env python3
"""Turn dpkg package rows and copyright files into cautious provenance records.

This helper reads already-collected metadata only. It never invokes APT, installs
packages, downloads source, or asserts that a source archive is available.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from urllib.parse import quote
from pathlib import Path, PurePosixPath
from typing import Any

PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?$")
VERSION_RE = re.compile(r"^[0-9][A-Za-z0-9.+:~\-]*$")
ARCHIVE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+~_%+\-]*\.deb$")
SOURCE_FIELD_RE = re.compile(r"^([a-z0-9][a-z0-9+.-]*)(?:\s+\(([^()]+)\))?$")


class ProvenanceError(ValueError):
    """Input metadata is malformed or points outside its declared tree."""


def _nonempty(value: str, field: str) -> str:
    value = value.strip()
    if not value or "\x00" in value:
        raise ProvenanceError(f"{field} must be non-empty text")
    return value


def parse_package_rows(text: str, *, origin: str) -> list[dict[str, str]]:
    """Parse tab-separated `dpkg-query`/`dpkg-deb` fields.

    Installed rows have binary package, binary version, source package, source
    version, architecture, and dpkg status. Cached rows have the first five
    fields and may append pack, archive filename, and archive SHA-256. The
    source field may be a raw Debian `Source` value, including its optional
    parenthesized source version. An absent source name falls back to the binary
    package name; an absent source version falls back to the binary version and
    is marked as such in the record.
    """
    if origin not in {"installed-dpkg-query", "cached-deb"}:
        raise ProvenanceError("origin must be installed-dpkg-query or cached-deb")
    records: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        fields = line.split("\t")
        valid_lengths = {6} if origin == "installed-dpkg-query" else {5, 8}
        if len(fields) not in valid_lengths:
            expected = "6" if origin == "installed-dpkg-query" else "5 or 8"
            raise ProvenanceError(f"line {line_number}: expected {expected} tab-separated fields")
        binary = _nonempty(fields[0], "binary package")
        version = _nonempty(fields[1], "binary version")
        if not PACKAGE_RE.fullmatch(binary):
            raise ProvenanceError(f"line {line_number}: invalid binary package name")
        if not VERSION_RE.fullmatch(version):
            raise ProvenanceError(f"line {line_number}: invalid binary version")
        raw_source = fields[2].strip()
        source_field = SOURCE_FIELD_RE.fullmatch(raw_source) if raw_source else None
        if raw_source and not source_field:
            raise ProvenanceError(f"line {line_number}: invalid Debian Source field")
        source = source_field.group(1) if source_field else binary.split(":", 1)[0]
        source_field_version = source_field.group(2) if source_field else None
        explicit_source_version = fields[3].strip()
        if explicit_source_version and not VERSION_RE.fullmatch(explicit_source_version):
            raise ProvenanceError(f"line {line_number}: invalid source version")
        if source_field_version and not VERSION_RE.fullmatch(source_field_version):
            raise ProvenanceError(f"line {line_number}: invalid version in Debian Source field")
        if (source_field_version and explicit_source_version
                and source_field_version != explicit_source_version):
            raise ProvenanceError(f"line {line_number}: conflicting source versions")
        if explicit_source_version:
            source_version = explicit_source_version
            source_version_basis = "explicit-source-version"
        elif source_field_version:
            source_version = source_field_version
            source_version_basis = "source-field-version"
        else:
            source_version = version
            source_version_basis = "binary-version-fallback"
        architecture = _nonempty(fields[4], "architecture")
        if not PACKAGE_RE.fullmatch(source):
            raise ProvenanceError(f"line {line_number}: invalid source package name")
        status = fields[5].strip() if origin == "installed-dpkg-query" else "cached-deb"
        archive_info: dict[str, str] = {}
        if origin == "cached-deb" and len(fields) == 8:
            pack_name, archive_name, archive_hash = (field.strip() for field in fields[5:8])
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", pack_name):
                raise ProvenanceError(f"line {line_number}: invalid cache pack name")
            if not ARCHIVE_RE.fullmatch(archive_name):
                raise ProvenanceError(f"line {line_number}: archive name must be a plain .deb filename")
            if not re.fullmatch(r"[a-fA-F0-9]{64}", archive_hash):
                raise ProvenanceError(f"line {line_number}: invalid archive SHA-256")
            archive_info = {
                "cache_pack": pack_name,
                "archive_filename": archive_name,
                "archive_sha256": archive_hash.lower(),
            }
        if origin == "installed-dpkg-query" and not status.startswith("ii"):
            continue
        key = (binary, version, architecture)
        if key in seen and origin == "installed-dpkg-query":
            raise ProvenanceError(f"line {line_number}: duplicate binary package/version/architecture")
        seen.add(key)
        records.append({
            "origin": origin,
            "binary_package": binary,
            "binary_version": version,
            "source_package": source,
            "source_version": source_version,
            "source_version_basis": source_version_basis,
            "architecture": architecture,
            "dpkg_status": status,
            **archive_info,
        })
    return records


def parse_dep5_license_fields(text: str) -> list[str]:
    """Return raw first-line values of DEP-5 `License:` fields.

    Values are deliberately not converted to SPDX. DEP-5 references and prose
    can have syntax that is not an SPDX expression.
    """
    values: list[str] = []
    current_key: str | None = None
    for line in text.splitlines() + [""]:
        if not line.strip():
            current_key = None
            continue
        if line[:1].isspace():
            continue
        if ":" not in line:
            current_key = None
            continue
        key, value = line.split(":", 1)
        current_key = key.casefold()
        if current_key == "license":
            raw = value.strip()
            if raw and raw not in values:
                values.append(raw)
    return values


def _inside_root(root: Path, candidate: Path) -> Path:
    """Resolve symlinks without allowing absolute or relative escape from root."""
    root = root.resolve(strict=True)
    current = candidate
    for _ in range(16):
        if not current.is_symlink():
            resolved = current.resolve(strict=True)
            if not resolved.is_relative_to(root):
                raise ProvenanceError("copyright path resolves outside the declared root")
            return resolved
        link = os.readlink(current)
        if os.path.isabs(link):
            target = Path(link)
            if target.drive:
                current = target
            else:
                current = root / target.relative_to(target.anchor)
        else:
            current = current.parent / link
        normalized = Path(os.path.abspath(current))
        if not normalized.is_relative_to(root):
            raise ProvenanceError("copyright symlink escapes the declared root")
        current = normalized
    raise ProvenanceError("copyright symlink depth exceeded")


def copyright_record(record: dict[str, str], root: Path) -> dict[str, Any]:
    """Attach the target copyright path, digest, and raw DEP-5 labels."""
    root = Path(root).resolve(strict=True)
    binary_name = record["binary_package"].split(":", 1)[0]
    package_copyright = PurePosixPath("usr/share/doc") / binary_name / "copyright"
    if record["origin"] == "cached-deb":
        archive_sha256 = record.get("archive_sha256", "")
        if re.fullmatch(r"[a-fA-F0-9]{64}", archive_sha256):
            relative = PurePosixPath("cached-by-sha256") / archive_sha256.lower() / package_copyright
            candidate = root.joinpath(*relative.parts)
        else:
            candidate = root / "__missing_archive_hash__"
        if not candidate.exists():
            relative = PurePosixPath("cached") / binary_name / record["binary_version"] / package_copyright
            candidate = root.joinpath(*relative.parts)
        if not candidate.exists():
            relative = package_copyright
            candidate = root.joinpath(*relative.parts)
    else:
        relative = package_copyright
        candidate = root.joinpath(*relative.parts)
    result: dict[str, Any] = {
        **record,
        "copyright_path": "/" + relative.as_posix(),
        "copyright_status": "NOT_FOUND",
        "copyright_sha256": None,
        "license_declarations_raw": [],
        "source_archive_status": "NOT_CHECKED",
        "source_identity": f"{record['source_package']}={record['source_version']}",
        # This is a deterministic lookup reference only. It does not establish
        # that the source index/archive is available, signed, or byte-verified.
        "source_reference_url": (
            "https://sources.debian.org/src/"
            f"{quote(record['source_package'], safe='')}/"
            f"{quote(record['source_version'], safe='+~:')}"
            "/"
        ),
        "source_reference_status": "NOT_CHECKED",
        "source_reference_note": (
            "Version-specific Debian Sources URL constructed from package metadata; "
            "source publication, signature, completeness, and archive hash were not checked."
        ),
    }
    try:
        resolved = _inside_root(root, candidate)
        payload = resolved.read_bytes()
    except FileNotFoundError:
        return result
    except ProvenanceError:
        result["copyright_status"] = "PATH_REJECTED"
        return result
    except OSError:
        result["copyright_status"] = "UNREADABLE"
        return result
    result.update(
        copyright_status="READ",
        copyright_sha256=hashlib.sha256(payload).hexdigest(),
        license_declarations_raw=parse_dep5_license_fields(payload.decode("utf-8", "replace")),
    )
    return result


def build_inventory(text: str, *, origin: str, copyright_root: Path) -> dict[str, Any]:
    rows = parse_package_rows(text, origin=origin)
    packages = [copyright_record(row, copyright_root) for row in rows]
    return {
        "schema": "herizon-package-provenance-v1",
        "origin": origin,
        "package_count": len(packages),
        "source_availability": "NOT_CHECKED",
        "source_availability_note": (
            "Source name/version fields identify a source package only. No signed Sources index, "
            "source descriptor, or source archive was retrieved or verified by this tool."
        ),
        "packages": packages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="tab-separated dpkg metadata")
    parser.add_argument("--origin", required=True, choices=("installed-dpkg-query", "cached-deb"))
    parser.add_argument("--copyright-root", required=True, type=Path, help="read-only root containing usr/share/doc")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        text = args.input.read_text(encoding="utf-8")
        report = build_inventory(text, origin=args.origin, copyright_root=args.copyright_root)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, UnicodeError, ProvenanceError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Recorded {report['package_count']} package records; source availability remains NOT_CHECKED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
