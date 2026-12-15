"""Migration bundle writer (HZ-047 req. 2).

A bundle is a deterministic, host-independent archive.  Members (names sorted, zip
timestamps pinned, no compression so a byte difference in the content is a byte
difference in the archive):

* ``manifest.json``                 - ``schema_version``, the PRAGMA-derived column
  inventory, per-table row counts, per-table content digest, per-member digest,
  per-file digest for every referenced payload, ``created_at`` in UTC, the declared
  logical source roots, the secret-redaction ledger, and a canonical digest that
  signs the manifest.
* ``schema.json``                   - :class:`li.migration.schema.SchemaSpec`.
* ``tables/<table>.jsonl``          - one canonical JSON object per line, lines sorted
  ascending by their own bytes so the stream is identical on Windows and Linux.
* ``files/<index>-<sha>-<id>.bin``  - the payload bytes a migrated row references.

Path columns never carry a host path: export turns a stored absolute path into a
:class:`li.migration.remap.PortablePath` (logical root id + relative location), so a
table digest is the same whether the store lives on ``D:\\...`` or ``/srv/...``.  A
stored value that is already root-relative (a real ``work_entries`` row for a goal root
is ``"."``) keeps that form and is attributed to the goal's own root.

Secret material is excluded two ways: by *name* (only the declared, non-secret columns
are ever selected, and a secret-shaped table is never a migratable table) and by
*value* (any literal listed in ``forbidden_values`` is a hard refusal if it appears in
the rendered bundle bytes, and the bundle is deleted rather than shipped).
"""
from __future__ import annotations

import json
import os
import sqlite3
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from li.hz.values import canonical_digest, canonical_json, parse_iso8601_utc, stable_id
from li.migration.remap import (
    PortablePath,
    RootMap,
    is_absolute_form,
    normalize_separators,
)
from li.migration.schema import (
    BUNDLE_KIND,
    NON_MIGRATED_TABLES,
    REAUTHORIZATION_TABLE,
    SCHEMA_COMPONENT,
    BundleIntegrityRefusal,
    ColumnInfo,
    MigrationError,
    PayloadRefusal,
    SchemaDriftRefusal,
    SchemaSpec,
    SecretMaterialRefusal,
    UnmappedPathRefusal,
    assert_not_operator_state_root,
    canonical_row_digest,
    compare_specs,
    declared_spec,
    is_secret_column,
    is_secret_table,
    live_inventory,
    migratable_tables,
    read_only_connection,
    sha256_hex,
    utc_now_iso,
)

MANIFEST_MEMBER = "manifest.json"
SCHEMA_MEMBER = "schema.json"
TABLE_MEMBER_PREFIX = "tables/"
PAYLOAD_MEMBER_PREFIX = "files/"

#: The stored-path columns of the live schema — the same inventory the inherited
#: ``work_archive_migration`` treats as path-bearing.
PATH_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "goals": ("root",),
    "work_entries": ("path",),
    "task_artifacts": ("path",),
}

#: table -> (path column, declared digest column, declared size column).  A row whose
#: digest column is non-NULL names a payload whose bytes must be present and must
#: match what the row itself declares; export proves that instead of trusting the row.
PAYLOAD_COLUMNS: Mapping[str, tuple[str, str, str]] = {
    "work_entries": ("path", "sha256", "bytes"),
    "task_artifacts": ("path", "sha256", "bytes"),
}

#: Which column of a path-bearing table names its owning goal, so a root-relative
#: stored path can be attributed to the right logical root.
GOAL_COLUMN_OF: Mapping[str, str] = {
    "work_entries": "goal_id",
    "task_artifacts": "task_id",
}

#: Manifest fields excluded from the canonical view: a timestamp and the blocks that
#: bind a bundle to the host it came from.  The signature still covers all of them.
VOLATILE_MANIFEST_FIELDS: frozenset[str] = frozenset(
    {"signature", "created_at", "source_host", "logical_roots"}
)

ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class ExportResult:
    bundle_path: Path
    signature: str
    canonical_digest: str
    counts: Mapping[str, int]
    table_digests: Mapping[str, str]
    payload_digests: Mapping[str, str]
    redacted: Mapping[str, Any]
    created_at: str
    members: int

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "bundle_path": str(self.bundle_path),
            "signature": self.signature,
            "canonical_digest": self.canonical_digest,
            "counts": {table: int(self.counts[table]) for table in sorted(self.counts)},
            "table_digests": {
                table: str(self.table_digests[table]) for table in sorted(self.table_digests)
            },
            "payload_digests": {
                key: str(self.payload_digests[key]) for key in sorted(self.payload_digests)
            },
            "redacted": json.loads(canonical_json(dict(self.redacted))),
            "created_at": self.created_at,
            "members": self.members,
        }


@dataclass(frozen=True)
class PreparedBundle:
    members: Mapping[str, bytes]
    manifest: Mapping[str, Any]


def table_member(table: str) -> str:
    return TABLE_MEMBER_PREFIX + table + ".jsonl"


def payload_member(index: int, payload_id: str, sha: str) -> str:
    """Deterministic member name — no ``hash()``, whose salt varies per process."""
    label = sha256_hex(canonical_json(payload_id).encode("utf-8"))[:24]
    return f"{PAYLOAD_MEMBER_PREFIX}{index:04d}-{sha[:32]}-{label}.bin"


def payload_id_for(table: str, primary_key: Sequence[str], row: Mapping[str, Any]) -> str:
    """Content-derived payload id, built from the record's own primary key."""
    if not primary_key:
        return f"{table}#" + stable_id("payload", canonical_json(dict(sorted(row.items()))))
    missing = [name for name in primary_key if name not in row]
    if missing:
        raise MigrationError(
            f"cannot name a {table} payload: primary key column(s) {missing} are absent"
        )
    return f"{table}#" + stable_id(
        "payload", canonical_json([str(row[name]) for name in primary_key])
    )


def payload_declared(table: str, row: Mapping[str, Any]) -> bool:
    """True when the row itself declares a payload digest, so bytes must be shipped."""
    spec = PAYLOAD_COLUMNS.get(table)
    if spec is None:
        return False
    digest_column = spec[1]
    return row.get(digest_column) is not None


def join_local(root: str, portable: PortablePath) -> Path:
    """The reading host's absolute path for a portable reference (lexical only)."""
    base = normalize_separators(root).rstrip("/") or normalize_separators(root)
    relative = portable.relative_path
    if not relative or relative == ".":
        return Path(os.path.normpath(normalize_separators(root)))
    return Path(os.path.normpath(base + "/" + relative))


def _select_list(columns: Sequence[ColumnInfo]) -> str:
    if not columns:
        raise SchemaDriftRefusal("declared schema offers no columns to select")
    return ", ".join(f'"{column.name}"' for column in columns)


def read_declared_rows(
    conn: sqlite3.Connection, table: str, columns: Sequence[ColumnInfo]
) -> list[dict[str, Any]]:
    """Select exactly the declared columns, so a secret-shaped column is never read."""
    names = [column.name for column in columns]
    cursor = conn.execute(f'SELECT {_select_list(columns)} FROM "{table}"')
    rows: list[dict[str, Any]] = []
    for values in cursor.fetchall():
        if len(values) != len(names):
            raise SchemaDriftRefusal(f"{table}: row width differs from the declared column list")
        rows.append(dict(zip(names, values)))
    return rows


def _guard_value(column: str, value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise MigrationError(
            f"column {column!r} holds a BLOB, which a JSON bundle cannot carry "
            "losslessly; export refuses rather than substitute a digest for the bytes"
        )
    if isinstance(value, float) and value != value:
        raise MigrationError(f"column {column!r} holds NaN, which is not canonical")
    return value


def canonicalize_rows(rows: Iterable[Mapping[str, Any]], columns: Sequence[str]) -> list[str]:
    """Canonical line per row, sorted ascending — the ordering every digest uses."""
    lines: list[str] = []
    for row in rows:
        if set(row) != set(columns):
            raise SchemaDriftRefusal(
                "row columns do not match the declared inventory: missing "
                f"{sorted(set(columns) - set(row))}, extra {sorted(set(row) - set(columns))}"
            )
        lines.append(canonical_json({c: _guard_value(c, row[c]) for c in columns}))
    lines.sort()
    return lines


def portableize_rows(
    table: str,
    rows: Sequence[Mapping[str, Any]],
    root_map: RootMap,
    *,
    goal_roots: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Replace every declared stored path with its portable reference."""
    columns = PATH_COLUMNS.get(table, ())
    if not columns:
        return [dict(row) for row in rows]
    goal_column = GOAL_COLUMN_OF.get(table)
    out: list[dict[str, Any]] = []
    for row in rows:
        copy = dict(row)
        for column in columns:
            value = copy.get(column)
            if not isinstance(value, str) or not value:
                raise MigrationError(
                    f"{table}.{column} must hold a non-empty stored path, got {value!r}"
                )
            if is_absolute_form(value):
                copy[column] = root_map.match_source(
                    value, field=f"{table}.{column}"
                ).to_json()
                continue
            hint = None
            if goal_column is not None and goal_roots:
                hint = goal_roots.get(str(row.get(goal_column)))
            if hint is None:
                raise UnmappedPathRefusal(
                    f"{table}.{column} is neither absolute nor attributable to a goal root: "
                    f"{value!r}",
                    detail={"table": table, "column": column},
                )
            relative = normalize_separators(value)
            if any(segment == ".." for segment in relative.split("/")):
                raise UnmappedPathRefusal(
                    f"{table}.{column} contains a traversal segment: {value!r}",
                    detail={"table": table, "column": column},
                )
            portable = root_map.match_source(hint, field=f"{table}.{column}(goal root)")
            copy[column] = PortablePath(
                root_id=portable.root_id,
                relative_path=relative if relative != "." else ".",
                source_form="relative",
            ).to_json()
        out.append(copy)
    return out


def _live_secret_columns(
    declared: SchemaSpec, live_full: Mapping[str, Sequence[ColumnInfo]]
) -> dict[str, list[str]]:
    """A NOT NULL secret column cannot be dropped silently: excluding it from the
    projection would make the destination row uninsertable, so refuse up front."""
    blocked: dict[str, list[str]] = {}
    for table in sorted(live_full):
        if is_secret_table(table) or table not in declared.tables:
            continue
        offenders = sorted(
            column.name
            for column in live_full[table]
            if is_secret_column(column.name) and column.notnull
        )
        if offenders:
            blocked[table] = offenders
    if blocked:
        raise SecretMaterialRefusal(
            "secret-shaped column(s) are NOT NULL and cannot be excluded from a bundle "
            f"without breaking the destination row: {blocked}",
            detail={"blocked_columns": blocked},
        )
    return blocked


def _redaction_ledger(live_full: Mapping[str, Sequence[ColumnInfo]]) -> dict[str, Any]:
    return {
        "tables": sorted(name for name in live_full if is_secret_table(name)),
        "columns": {
            table: sorted(
                column.name for column in live_full[table] if is_secret_column(column.name)
            )
            for table in sorted(live_full)
            if not is_secret_table(table)
            and any(is_secret_column(c.name) for c in live_full[table])
        },
    }


def prepare_bundle(
    source_db: Path | str,
    *,
    logical_roots: Mapping[str, str],
    scratch_dir: Path | str,
    created_at: str | None = None,
) -> PreparedBundle:
    """Read one durable store into bundle members plus its signed manifest."""
    src = Path(source_db)
    assert_not_operator_state_root(src)
    stamp = utc_now_iso() if created_at is None else parse_iso8601_utc(created_at).isoformat()
    declared = declared_spec(scratch_dir)
    members: dict[str, bytes] = {}
    table_entries: dict[str, dict[str, Any]] = {}
    payloads: dict[str, dict[str, Any]] = {}
    with read_only_connection(src) as conn:
        live_full = live_inventory(conn, include_secrets=True)
        live = live_inventory(conn)
        _live_secret_columns(declared, live_full)
        tables = migratable_tables(live)
        compare_specs(
            declared,
            SchemaSpec.build(version=declared.version, tables=dict(live)),
            context="source store",
            exempt_tables=NON_MIGRATED_TABLES | {REAUTHORIZATION_TABLE},
        )
        orphans = conn.execute("PRAGMA foreign_key_check").fetchall()
        if orphans:
            raise SchemaDriftRefusal(
                f"source store has {len(orphans)} foreign-key violation(s); a store whose "
                "references do not resolve is not exportable",
                detail={"violations": [list(row) for row in orphans][:10]},
            )
        root_map = RootMap.for_export(logical_roots)
        goal_roots = {
            str(row["id"]): str(row["root"])
            for row in read_declared_rows(conn, "goals", list(declared.tables["goals"]))
        } if "goals" in tables else {}
        raw_rows = {
            table: read_declared_rows(conn, table, list(declared.tables[table]))
            for table in tables
        }
    for table in tables:
        if table not in declared.tables:
            raise SchemaDriftRefusal(f"source table {table!r} is not in the declared schema")
        columns = [column.name for column in declared.tables[table]]
        primary_key = declared.primary_key(table)
        rows = portableize_rows(table, raw_rows[table], root_map, goal_roots=goal_roots)
        for row in rows:
            if table in PAYLOAD_COLUMNS and payload_declared(table, row):
                path_column, digest_column, size_column = PAYLOAD_COLUMNS[table]
                portable = PortablePath.from_json(str(row[path_column]))
                payload_id = payload_id_for(table, primary_key, row)
                absolute = join_local(root_map.entry(portable.root_id).source_root, portable)
                assert_not_operator_state_root(absolute)
                if not absolute.is_file():
                    raise PayloadRefusal(
                        f"{table}.{path_column} names a payload that is not present: {absolute} "
                        f"(record {payload_id})",
                        detail={"payload_id": payload_id, "path": str(absolute)},
                    )
                blob = absolute.read_bytes()
                sha = sha256_hex(blob)
                if str(row[digest_column]) != sha:
                    raise PayloadRefusal(
                        f"{table}.{digest_column} disagrees with the payload bytes for "
                        f"{payload_id}: declared {row[digest_column]}, computed {sha}",
                        detail={"payload_id": payload_id},
                    )
                if row[size_column] is not None and int(row[size_column]) != len(blob):
                    raise PayloadRefusal(
                        f"{table}.{size_column} disagrees with the payload length for "
                        f"{payload_id}: declared {row[size_column]}, computed {len(blob)}",
                        detail={"payload_id": payload_id},
                    )
                known = payloads.get(payload_id)
                if known is not None and known["sha256"] != sha:
                    raise PayloadRefusal(
                        f"payload id {payload_id} names two different payloads; record identity "
                        "is not unique",
                        detail={"payload_id": payload_id},
                    )
                if known is None:
                    payloads[payload_id] = {
                        "sha256": sha,
                        "bytes": len(blob),
                        "table": table,
                        "column": path_column,
                        "member": "",
                    }
                    payloads[payload_id]["_blob"] = blob
        lines = canonicalize_rows(rows, columns)
        members[table_member(table)] = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
        table_entries[table] = {
            "count": len(rows),
            "digest": canonical_row_digest(lines),
            "member": table_member(table),
            "columns": columns,
        }
    for index, payload_id in enumerate(sorted(payloads)):
        entry = payloads[payload_id]
        entry["member"] = payload_member(index, payload_id, entry["sha256"])
        members[entry["member"]] = entry.pop("_blob")
    spec = SchemaSpec.build(
        version=declared.version,
        tables={table: declared.tables[table] for table in sorted(table_entries)},
    )
    members[SCHEMA_MEMBER] = (canonical_json(spec.to_public()) + "\n").encode("utf-8")
    member_digests = {
        name: {"sha256": sha256_hex(blob), "bytes": len(blob)}
        for name, blob in sorted(members.items())
    }
    manifest = render_manifest(
        spec=spec,
        created_at=stamp,
        root_map=root_map,
        tables=table_entries,
        payloads={key: dict(payloads[key]) for key in sorted(payloads)},
        member_digests=member_digests,
        redacted=_redaction_ledger(live_full),
    )
    return PreparedBundle(members=members, manifest=manifest)


def render_manifest(
    *,
    spec: SchemaSpec,
    created_at: str,
    root_map: RootMap,
    tables: Mapping[str, Mapping[str, Any]],
    payloads: Mapping[str, Mapping[str, Any]],
    member_digests: Mapping[str, Mapping[str, Any]],
    redacted: Mapping[str, Any],
) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "bundle": BUNDLE_KIND,
        "schema_component": SCHEMA_COMPONENT,
        "schema_version": spec.version,
        "spec_digest": spec.digest,
        "created_at": created_at,
        "source_host": {"os": os.name, "case_insensitive": root_map.case_insensitive},
        "logical_roots": [
            {"logical_root_id": entry.root_id, "source_root": entry.source_root}
            for entry in root_map.entries
        ],
        "row_order_rule": "canonical-json-line-ascending-utf8",
        "path_columns": {table: list(columns) for table, columns in sorted(PATH_COLUMNS.items())},
        "payload_columns": {
            table: list(columns) for table, columns in sorted(PAYLOAD_COLUMNS.items())
        },
        "tables": {
            table: {
                "count": int(tables[table]["count"]),
                "digest": str(tables[table]["digest"]),
                "member": str(tables[table]["member"]),
                "columns": [str(column) for column in tables[table]["columns"]],
            }
            for table in sorted(tables)
        },
        "payloads": {
            key: {name: payloads[key][name] for name in sorted(payloads[key]) if name != "_blob"}
            for key in sorted(payloads)
        },
        "member_digests": {key: dict(member_digests[key]) for key in sorted(member_digests)},
        "redacted": json.loads(canonical_json(dict(redacted))),
    }
    manifest["signature"] = canonical_digest(dict(manifest))
    return manifest


def canonical_view(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """The host-independent half of a manifest: what a re-export must reproduce."""
    if not isinstance(manifest, Mapping):
        raise BundleIntegrityRefusal("manifest must be an object")
    for field in ("signature", "created_at", "bundle", "schema_version", "tables", "payloads"):
        if field not in manifest:
            raise BundleIntegrityRefusal(f"manifest is missing required field {field!r}")
    return {key: value for key, value in manifest.items() if key not in VOLATILE_MANIFEST_FIELDS}


def verify_signature(manifest: Mapping[str, Any]) -> str:
    """The canonical digest covers every field, host bindings and root map included."""
    if not isinstance(manifest, Mapping):
        raise BundleIntegrityRefusal("manifest must be an object")
    claimed = manifest.get("signature")
    computed = canonical_digest(
        {key: value for key, value in manifest.items() if key != "signature"}
    )
    if claimed != computed:
        raise BundleIntegrityRefusal(
            f"manifest signature does not cover its contents: declared {claimed!r}, "
            f"computed {computed!r}",
            detail={"declared": claimed, "computed": computed},
        )
    return computed


def canonical_manifest_digest(manifest: Mapping[str, Any]) -> str:
    verify_signature(manifest)
    return canonical_digest(canonical_view(manifest))


def write_bundle(prepared: PreparedBundle, bundle_path: Path | str) -> Path:
    out = Path(bundle_path)
    assert_not_operator_state_root(out)
    if out.exists():
        raise MigrationError(f"refusing to overwrite an existing bundle: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = (canonical_json(dict(prepared.manifest)) + "\n").encode("utf-8")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
        for name in sorted(prepared.members):
            info = zipfile.ZipInfo(name, date_time=ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o600 << 16
            archive.writestr(info, prepared.members[name])
        info = zipfile.ZipInfo(MANIFEST_MEMBER, date_time=ZIP_EPOCH)
        info.compress_type = zipfile.ZIP_STORED
        info.external_attr = 0o600 << 16
        archive.writestr(info, manifest_bytes)
    return out


def export_bundle(
    source_db: Path | str,
    bundle_path: Path | str,
    *,
    logical_roots: Mapping[str, str],
    scratch_dir: Path | str,
    forbidden_values: Sequence[str] = (),
    created_at: str | None = None,
) -> ExportResult:
    """Export one durable store into a signed, host-independent migration bundle.

    ``logical_roots`` maps portable root ids to the absolute roots the source store
    actually uses; every stored absolute path must fall under exactly one of them, or
    export refuses rather than emit a bundle that cannot be remapped.
    """
    for value in forbidden_values:
        if not isinstance(value, str) or not value:
            raise MigrationError("forbidden_values entries must be non-empty strings")
    prepared = prepare_bundle(
        source_db, logical_roots=logical_roots, scratch_dir=scratch_dir, created_at=created_at
    )
    out = write_bundle(prepared, bundle_path)
    rendered = out.read_bytes()
    for value in forbidden_values:
        if value.encode("utf-8") in rendered:
            out.unlink()
            raise SecretMaterialRefusal(
                "a forbidden secret value appears in the rendered bundle bytes; the bundle "
                f"was deleted rather than shipped ({len(rendered)} bytes scanned)",
                detail={"bundle": str(out), "removed": True},
            )
    manifest = prepared.manifest
    tables = manifest["tables"]
    payloads = manifest["payloads"]
    return ExportResult(
        bundle_path=out,
        signature=str(manifest["signature"]),
        canonical_digest=canonical_manifest_digest(manifest),
        counts={table: int(tables[table]["count"]) for table in sorted(tables)},
        table_digests={table: str(tables[table]["digest"]) for table in sorted(tables)},
        payload_digests={key: str(payloads[key]["sha256"]) for key in sorted(payloads)},
        redacted=dict(manifest["redacted"]),
        created_at=str(manifest["created_at"]),
        members=len(prepared.members) + 1,
    )


__all__ = [
    "ExportResult",
    "GOAL_COLUMN_OF",
    "MANIFEST_MEMBER",
    "PATH_COLUMNS",
    "PAYLOAD_COLUMNS",
    "PreparedBundle",
    "SCHEMA_MEMBER",
    "VOLATILE_MANIFEST_FIELDS",
    "canonical_manifest_digest",
    "canonical_view",
    "canonicalize_rows",
    "export_bundle",
    "join_local",
    "payload_declared",
    "payload_id_for",
    "payload_member",
    "portableize_rows",
    "prepare_bundle",
    "read_declared_rows",
    "render_manifest",
    "table_member",
    "verify_signature",
    "write_bundle",
]
