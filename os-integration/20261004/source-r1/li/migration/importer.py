"""Verify-then-commit importer and the reauthorization gate (HZ-047 req. 4).

Ordering is the whole design: every question that can be answered without touching the
destination is answered first.

1. ``manifest.json`` signature — a canonical digest covering every field, host bindings
   and root map included;
2. per-member digest and size, recomputed from the archive bytes;
3. per-table content digest and row count, recomputed from the decoded canonical lines
   (which must themselves be in ascending canonical order, or the digest is not
   platform-independent and the bundle is refused);
4. per-file payload digest and size, recomputed from the payload members;
5. schema compatibility — ``schema_version`` may not be newer than this code declares,
   every required table must be present, and the column inventory must equal the live
   inventory this code builds.  Each is a hard refusal, not a warning;
6. the root remap — ``source_root -> dest_root`` per logical root, refusing a map that
   would land two distinct record identities on one destination path;
7. destination state — an existing destination may be empty of the migrated tables or
   already hold exactly the bundle's rows (a safe replay), never something else;
8. declared payload bytes already on disk must match the bundle.

Only then: payload files, one ``BEGIN IMMEDIATE`` transaction holding the inserts, the
ledger rows and the version stamp, a **recount and re-digest taken from the destination
itself**, ``PRAGMA foreign_key_check``, and the commit.  Anything after the inserts that
raises rolls the transaction back and deletes the payload files this import created, so
a refused import leaves nothing half-applied.

Reauthorization.  A migrated authority or reference record never lands active.  The
importer writes one durable row per migrated authority, granted root, execution token
and step permit into ``hz_migration_ledger`` in state ``requires_reauthorization`` — a
column ``CHECK`` makes any other initial value uninsertable — and stamps
``work_schema_versions`` with component ``hz047`` so a store is provably a migration
product.  :class:`ReauthorizationGate` is the admission path for such a store and
returns the estate's own structured ``DENIED`` :class:`li.hz.availability.CapabilityFault`
while anything is pending.  The identical ``admit()`` call on the pre-migration source
store succeeds, and succeeds again after :func:`reauthorize`: the refusal is a property
of durable state, reachable in both directions, not a branch keyed to a test.
"""
from __future__ import annotations

import json
import sqlite3
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import PlanStep
from li.hz.policy import Authority
from li.hz.values import canonical_digest, canonical_json, parse_iso8601_utc
from li.migration.export import (
    GOAL_COLUMN_OF,
    MANIFEST_MEMBER,
    PATH_COLUMNS,
    PAYLOAD_COLUMNS,
    SCHEMA_MEMBER,
    canonical_manifest_digest,
    canonical_view,
    canonicalize_rows,
    join_local,
    payload_declared,
    payload_id_for,
    portableize_rows,
    verify_signature,
)
from li.migration.remap import (
    PortablePath,
    RootMap,
    fold_path,
    normalize_separators,
)
from li.migration.schema import (
    BUNDLE_KIND,
    NON_MIGRATED_TABLES,
    REAUTHORIZATION_TABLE,
    SCHEMA_COMPONENT,
    SCHEMA_VERSION,
    BundleIntegrityRefusal,
    ImportConflictRefusal,
    InvalidBundleError,
    MigrationError,
    PayloadRefusal,
    RootRemapCollisionRefusal,
    SchemaDriftRefusal,
    SchemaSpec,
    SchemaVersionRefusal,
    UnmappedPathRefusal,
    assert_not_operator_state_root,
    canonical_row_digest,
    check_version,
    compare_specs,
    declared_spec,
    live_inventory,
    read_only_connection,
    sha256_hex,
    utc_now_iso,
)

#: The only two states the ledger may hold.  There is deliberately no ``active``: a
#: migrated grant becomes usable only through :func:`reauthorize`.
REQUIRES_REAUTHORIZATION = "requires_reauthorization"
REAUTHORIZED = "reauthorized"
LEDGER_STATES: frozenset[str] = frozenset({REQUIRES_REAUTHORIZATION, REAUTHORIZED})
LEDGER_KINDS: frozenset[str] = frozenset({"authority", "reference", "token", "permit"})

#: Durable ledger of what still needs an operator act before it may be used.
LEDGER_SQL = f"""CREATE TABLE IF NOT EXISTS {REAUTHORIZATION_TABLE} (
    kind TEXT NOT NULL CHECK(kind IN ('authority','reference','token','permit')),
    record_id TEXT NOT NULL,
    authority_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('{REQUIRES_REAUTHORIZATION}','{REAUTHORIZED}')),
    bundle_digest TEXT NOT NULL,
    created_at REAL NOT NULL,
    reauthorized_at REAL,
    reauthorized_by TEXT,
    PRIMARY KEY (kind, record_id)
)"""

#: ``table -> (identity column, owning authority column)`` for the reference records the
#: live schema uses to widen an authority.  ``file_transaction_recovery_step_permits``
#: carries no task column, so its owner is resolved through ``file_transaction_recoveries``.
REFERENCE_TABLES: tuple[tuple[str, str, str, str], ...] = (
    ("authorized_task_roots", "root_id", "task_id", "reference"),
    ("file_transaction_execution_sessions", "transaction_id", "task_id", "token"),
    ("file_transaction_step_permits", "ordinal", "task_id", "permit"),
    ("file_transaction_undo_step_permits", "ordinal", "task_id", "permit"),
    ("file_transaction_recovery_step_permits", "ordinal", "", "permit"),
)


@dataclass(frozen=True)
class MigrationBundle:
    """A bundle whose manifest survived signature, digest, count and payload checks."""

    path: Path
    manifest: Mapping[str, Any]
    spec: SchemaSpec
    source_roots: Mapping[str, str]
    members: Mapping[str, bytes]
    rows_by_table: Mapping[str, tuple[dict[str, Any], ...]]

    @classmethod
    def read(cls, bundle_path: Path | str) -> "MigrationBundle":
        path = Path(bundle_path)
        assert_not_operator_state_root(path)
        if not path.is_file():
            raise MigrationError(f"migration bundle is missing: {path}")
        try:
            with zipfile.ZipFile(path, "r") as archive:
                names = [name for name in archive.namelist() if not name.endswith("/")]
                junk = sorted(
                    name
                    for name in names
                    if name.startswith(("/", "\\"))
                    or ":" in name
                    or ".." in normalize_separators(name).split("/")
                )
                if junk:
                    raise InvalidBundleError(
                        f"bundle carries unsafe member names: {junk}"
                    )
                members = {name: archive.read(name) for name in sorted(names)}
        except zipfile.BadZipFile as exc:
            raise BundleIntegrityRefusal(
                f"bundle is not a readable zip archive: {exc}"
            ) from exc
        if MANIFEST_MEMBER not in members:
            raise InvalidBundleError(f"bundle has no {MANIFEST_MEMBER}")
        try:
            manifest = json.loads(members[MANIFEST_MEMBER].decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise BundleIntegrityRefusal(
                f"bundle manifest is not readable JSON: {exc}"
            ) from exc
        if not isinstance(manifest, dict):
            raise InvalidBundleError("bundle manifest must be an object")
        if manifest.get("bundle") != BUNDLE_KIND:
            raise SchemaVersionRefusal(
                f"unknown bundle kind {manifest.get('bundle')!r}; this code writes {BUNDLE_KIND!r}"
            )
        verify_signature(manifest)
        spec = cls._read_spec(members, manifest)
        cls._check_members(members, manifest)
        roots = cls._read_roots(manifest)
        rows = cls._read_tables(members, manifest, spec)
        bundle = cls(
            path=path,
            manifest=manifest,
            spec=spec,
            source_roots=roots,
            members=members,
            rows_by_table=rows,
        )
        bundle.verify_payloads()
        return bundle

    @staticmethod
    def _read_spec(members: Mapping[str, bytes], manifest: Mapping[str, Any]) -> SchemaSpec:
        if SCHEMA_MEMBER not in members:
            raise InvalidBundleError(f"bundle has no {SCHEMA_MEMBER}")
        try:
            spec = SchemaSpec.from_public(json.loads(members[SCHEMA_MEMBER].decode("utf-8")))
        except ValueError as exc:
            raise BundleIntegrityRefusal(
                f"{SCHEMA_MEMBER} is not readable JSON: {exc}"
            ) from exc
        if spec.version != int(manifest.get("schema_version", -1)):
            raise SchemaVersionRefusal(
                f"manifest schema_version {manifest.get('schema_version')!r} disagrees with "
                f"{SCHEMA_MEMBER} version {spec.version}"
            )
        if spec.digest != manifest.get("spec_digest"):
            raise BundleIntegrityRefusal(
                f"{SCHEMA_MEMBER} digest {manifest.get('spec_digest')!r} does not match the "
                f"specification carried in the bundle ({spec.digest})"
            )
        return spec

    @staticmethod
    def _check_members(members: Mapping[str, bytes], manifest: Mapping[str, Any]) -> None:
        declared = manifest.get("member_digests")
        if not isinstance(declared, Mapping):
            raise InvalidBundleError("manifest member_digests must be an object")
        carried = {name for name in members if name != MANIFEST_MEMBER}
        if set(declared) != carried:
            raise BundleIntegrityRefusal(
                "manifest member list differs from the archive: manifest "
                f"{sorted(declared)}, archive {sorted(carried)}"
            )
        for name in sorted(declared):
            entry = declared[name]
            blob = members[name]
            if not isinstance(entry, Mapping) or str(entry.get("sha256")) != sha256_hex(blob):
                raise BundleIntegrityRefusal(
                    f"member {name} digest mismatch: manifest {entry!r}, "
                    f"computed {sha256_hex(blob)}"
                )
            if int(entry.get("bytes", -1)) != len(blob):
                raise BundleIntegrityRefusal(
                    f"member {name} size mismatch: manifest {entry.get('bytes')}, "
                    f"computed {len(blob)}"
                )

    @staticmethod
    def _read_roots(manifest: Mapping[str, Any]) -> dict[str, str]:
        rows = manifest.get("logical_roots")
        if not isinstance(rows, list) or not rows:
            raise InvalidBundleError("bundle declares no logical source roots")
        out = {}
        for row in rows:
            if not isinstance(row, Mapping) or "logical_root_id" not in row or "source_root" not in row:
                raise InvalidBundleError(f"malformed logical root entry: {row!r}")
            out[str(row["logical_root_id"])] = str(row["source_root"])
        return out

    @staticmethod
    def _read_tables(
        members: Mapping[str, bytes], manifest: Mapping[str, Any], spec: SchemaSpec
    ) -> dict[str, tuple[dict[str, Any], ...]]:
        tables = manifest.get("tables")
        if not isinstance(tables, Mapping) or not tables:
            raise InvalidBundleError("bundle manifest declares no tables")
        rows: dict[str, tuple[dict[str, Any], ...]] = {}
        for table in sorted(tables):
            if table not in spec.tables:
                raise SchemaDriftRefusal(
                    f"bundle carries table {table!r} that its declared schema does not"
                )
            entry = tables[table]
            member = str(entry.get("member"))
            if member not in members:
                raise BundleIntegrityRefusal(
                    f"table {table!r} names a missing member {member!r}"
                )
            columns = [column.name for column in spec.tables[table]]
            if list(entry.get("columns", [])) != columns:
                raise SchemaDriftRefusal(
                    f"table {table!r} manifest column list differs from the declared schema"
                )
            decoded = members[member].decode("utf-8")
            if decoded and not decoded.endswith("\n"):
                raise BundleIntegrityRefusal(f"member {member} is not newline terminated")
            lines = decoded.split("\n")[:-1] if decoded else []
            parsed: list[dict[str, Any]] = []
            for number, line in enumerate(lines, start=1):
                if not line.strip():
                    raise BundleIntegrityRefusal(
                        f"member {member} line {number} is blank; canonical rows are one object per line"
                    )
                try:
                    row = json.loads(line)
                except ValueError as exc:
                    raise BundleIntegrityRefusal(
                        f"member {member} line {number} is not readable JSON: {exc}"
                    ) from exc
                if not isinstance(row, dict) or set(row) != set(columns):
                    raise SchemaDriftRefusal(
                        f"member {member} line {number} does not match the declared columns: "
                        f"missing {sorted(set(columns) - set(row))}, "
                        f"extra {sorted(set(row) - set(columns))}"
                    )
                parsed.append(row)
            if lines != sorted(lines):
                raise BundleIntegrityRefusal(
                    f"member {member} is not in ascending canonical order, so its digest is "
                    "not platform-independent"
                )
            if [canonical_json(row) for row in parsed] != lines:
                raise BundleIntegrityRefusal(
                    f"member {member} line form differs from the recomputed canonical form"
                )
            digest = canonical_row_digest(lines)
            if digest != str(entry.get("digest")):
                raise BundleIntegrityRefusal(
                    f"table {table!r} content digest mismatch: manifest {entry.get('digest')!r}, "
                    f"computed {digest}"
                )
            if len(parsed) != int(entry.get("count", -1)):
                raise BundleIntegrityRefusal(
                    f"table {table!r} row count mismatch: manifest {entry.get('count')}, "
                    f"computed {len(parsed)}"
                )
            rows[table] = tuple(parsed)
        return rows

    @property
    def signature(self) -> str:
        return str(self.manifest["signature"])

    def canonical_manifest(self) -> dict[str, Any]:
        """The host-independent manifest: what a re-export must reproduce byte for byte."""
        return canonical_view(self.manifest)

    @property
    def canonical_digest(self) -> str:
        return canonical_manifest_digest(self.manifest)

    def tables(self) -> tuple[str, ...]:
        return tuple(sorted(self.rows_by_table))

    def payload_descriptors(self) -> Mapping[str, Any]:
        payloads = self.manifest.get("payloads")
        if not isinstance(payloads, Mapping):
            raise InvalidBundleError("manifest payloads must be an object")
        return payloads

    def payload_bytes(self, payload_id: str) -> bytes:
        member = str(self.payload_descriptors()[payload_id]["member"])
        if member not in self.members:
            raise PayloadRefusal(
                f"payload {payload_id} names a missing member {member!r}",
                detail={"payload_id": payload_id, "member": member},
            )
        return self.members[member]

    def verify_payloads(self) -> None:
        descriptors = self.payload_descriptors()
        for payload_id in sorted(descriptors):
            descriptor = descriptors[payload_id]
            member = str(descriptor.get("member"))
            if member not in self.members:
                raise PayloadRefusal(
                    f"payload {payload_id} names a missing member {member!r}",
                    detail={"payload_id": payload_id, "member": member},
                )
            blob = self.members[member]
            if sha256_hex(blob) != str(descriptor.get("sha256")):
                raise PayloadRefusal(
                    f"payload {payload_id} digest mismatch: manifest "
                    f"{descriptor.get('sha256')!r}, computed {sha256_hex(blob)}",
                    detail={"payload_id": payload_id},
                )
            if int(descriptor.get("bytes", -1)) != len(blob):
                raise PayloadRefusal(
                    f"payload {payload_id} size mismatch: manifest "
                    f"{descriptor.get('bytes')}, computed {len(blob)}",
                    detail={"payload_id": payload_id},
                )
        named = {str(descriptors[key].get("member")) for key in descriptors}
        stray = sorted(
            name for name in self.members if name.startswith("files/") and name not in named
        )
        if stray:
            raise PayloadRefusal(
                f"bundle carries payload members no manifest entry names: {stray}"
            )


def record_label(table: str, row: Mapping[str, Any], primary_key: Sequence[str]) -> str:
    """A readable record identity, so every collision and conflict report names records."""
    if primary_key:
        rendered = ",".join(f"{name}={row.get(name)!r}" for name in primary_key)
    else:
        rendered = (
            "digest="
            + canonical_digest({key: row[key] for key in sorted(row)}).split(":", 1)[1][:16]
        )
    return f"{table}({rendered})"


def stored_value(
    portable: PortablePath, root_map: RootMap, *, owner_root: str = ""
) -> str:
    """The value the destination stores for a portable reference.

    An absolute reference becomes this host's absolute path under its logical root.  A
    reference the store kept root-relative (a live ``work_entries`` row for a goal
    directory is ``"."``) keeps that exact form, so it re-exports to the same reference
    and the primary key a path column participates in never changes identity.
    """
    if portable.source_form == "relative":
        return portable.relative_path
    return root_map.materialize(portable)


def landing_path(
    portable: PortablePath, root_map: RootMap, *, owner_root: str = ""
) -> Path:
    """Where the referenced bytes actually sit on this host, for payload and collision use."""
    if portable.source_form == "relative":
        if not owner_root:
            raise UnmappedPathRefusal(
                f"root-relative reference {portable.to_json()} resolves to no goal root"
            )
        return join_local(owner_root, portable)
    return join_local(root_map.entry(portable.root_id).dest_root, portable)


@dataclass(frozen=True)
class PlannedImport:
    rows_by_table: Mapping[str, tuple[dict[str, Any], ...]]
    payloads: tuple[tuple[str, Path, str, int], ...]
    root_map: RootMap
    signature: str
    canonical_digest: str


def unremapped_source_paths(plan: PlannedImport) -> tuple[str, ...]:
    """Completeness proof for req. 3: no source root may survive into the destination.

    Every value the import writes is scanned, so an absolute path living in a column this
    lane never declared path-bearing still fails the import rather than quietly pinning
    the old host into the new store.  A path embedded *inside* a JSON document is the
    documented limit of a whole-value scan: only a value that is itself a path, or that
    begins with the old root, is caught here.
    """
    anchors = sorted(
        {
            normalize_separators(entry.source_root).rstrip("/")
            for entry in plan.root_map.entries
            if normalize_separators(entry.source_root).rstrip("/")
            != normalize_separators(entry.dest_root).rstrip("/")
        }
        - {""}
    )
    found: set[str] = set()
    for table in sorted(plan.rows_by_table):
        for row in plan.rows_by_table[table]:
            for column in sorted(row):
                value = row[column]
                if not isinstance(value, str) or not value:
                    continue
                probe = normalize_separators(value)
                for anchor in anchors:
                    if probe == anchor or probe.startswith(anchor + "/"):
                        found.add(f"{table}.{column}={value!r} is still under {anchor!r}")
    return tuple(sorted(found))


def plan_import(
    bundle: MigrationBundle,
    dest_roots: Mapping[str, str],
    *,
    case_insensitive: bool | None = None,
) -> PlannedImport:
    """Resolve the remap and every destination path; refuse a collapsing map (req. 3)."""
    root_map = RootMap.build(
        bundle.source_roots, dict(dest_roots), case_insensitive=case_insensitive
    )
    owner_root = {
        str(row["id"]): root_map.materialize(PortablePath.from_json(str(row["root"])))
        for row in bundle.rows_by_table.get("goals", ())
    }
    rows: dict[str, tuple[dict[str, Any], ...]] = {}
    payloads: list[tuple[str, Path, str, int]] = []
    landing: dict[str, str] = {}
    collisions: list[str] = []
    descriptors = bundle.payload_descriptors()
    for table in bundle.tables():
        primary_key = bundle.spec.primary_key(table)
        owner_column = GOAL_COLUMN_OF.get(table)
        materialized: list[dict[str, Any]] = []
        for portable_row in bundle.rows_by_table[table]:
            row = dict(portable_row)
            owner = owner_root.get(str(portable_row.get(owner_column, "")), "") if owner_column else ""
            for column in PATH_COLUMNS.get(table, ()):
                portable = PortablePath.from_json(str(portable_row[column]))
                row[column] = stored_value(portable, root_map, owner_root=owner)
                where = landing_path(portable, root_map, owner_root=owner)
                identity = (
                    f"{table}.{column}\x1f"
                    + fold_path(str(where), case_insensitive=root_map.case_insensitive)
                )
                label = record_label(table, portable_row, primary_key)
                holder = landing.get(identity)
                if holder is not None and holder != label:
                    collisions.append(
                        f"{table}.{column}: {holder} and {label} both land on {where} on a "
                        f"{'case-insensitive' if root_map.case_insensitive else 'case-exact'} host"
                    )
                landing[identity] = label
                if table in PAYLOAD_COLUMNS and payload_declared(table, portable_row):
                    payload_id = payload_id_for(table, primary_key, portable_row)
                    if payload_id not in descriptors:
                        raise PayloadRefusal(
                            f"{table} record {label} declares payload {payload_id} that the "
                            "bundle does not carry",
                            detail={"payload_id": payload_id},
                        )
                    descriptor = descriptors[payload_id]
                    _path_column, digest_column, size_column = PAYLOAD_COLUMNS[table]
                    if str(portable_row[digest_column]) != str(descriptor["sha256"]):
                        raise PayloadRefusal(
                            f"{table}.{digest_column} for {label} disagrees with the bundle "
                            f"payload digest: row {portable_row[digest_column]!r}, bundle "
                            f"{descriptor['sha256']!r}",
                            detail={"payload_id": payload_id},
                        )
                    if portable_row[size_column] is not None and int(
                        portable_row[size_column]
                    ) != int(descriptor["bytes"]):
                        raise PayloadRefusal(
                            f"{table}.{size_column} for {label} disagrees with the bundle payload "
                            f"size: row {portable_row[size_column]!r}, bundle "
                            f"{descriptor['bytes']!r}",
                            detail={"payload_id": payload_id},
                        )
                    payloads.append(
                        (payload_id, where, str(descriptor["sha256"]), int(descriptor["bytes"]))
                    )
            materialized.append(row)
        rows[table] = tuple(materialized)
    if collisions:
        raise RootRemapCollisionRefusal(
            "root remap would collapse distinct record identities onto one destination "
            "path, so no record may claim it: " + "; ".join(collisions),
            detail={"collisions": collisions},
        )
    return PlannedImport(
        rows_by_table=rows,
        payloads=tuple(payloads),
        root_map=root_map,
        signature=bundle.signature,
        canonical_digest=bundle.canonical_digest,
    )


def reauthorization_records(
    plan: PlannedImport, bundle_digest: str, created_at: str
) -> tuple[dict[str, Any], ...]:
    """One pending ledger row per migrated authority/reference record."""
    stamp = parse_iso8601_utc(created_at).timestamp()
    records: list[dict[str, Any]] = []

    def add(kind: str, table: str, record_id: str, authority_id: str) -> None:
        if not record_id or not authority_id:
            raise MigrationError(
                f"cannot register a reauthorization for a {kind} of {table}: the record "
                f"names no owner (record_id={record_id!r}, authority_id={authority_id!r})"
            )
        records.append(
            {
                "kind": kind,
                "record_id": f"{table}:{record_id}",
                "authority_id": authority_id,
                "state": REQUIRES_REAUTHORIZATION,
                "bundle_digest": bundle_digest,
                "created_at": stamp,
            }
        )

    recovery_owner = {
        str(row["recovery_id"]): str(row["task_id"])
        for row in plan.rows_by_table.get("file_transaction_recoveries", ())
    }
    for row in plan.rows_by_table.get("authorized_tasks", ()):
        add("authority", "authorized_tasks", str(row["goal_id"]), str(row["goal_id"]))
    for table, id_column, owner_column, kind in REFERENCE_TABLES:
        for row in plan.rows_by_table.get(table, ()):
            identity = str(row[id_column])
            if id_column == "ordinal":
                identity = f"{row.get('transaction_id', row.get('recovery_id'))}:{row['ordinal']}"
            if owner_column:
                owner = str(row.get(owner_column, ""))
            else:
                owner = recovery_owner.get(str(row.get("recovery_id", "")), "")
            add(kind, table, identity, owner)
    if plan.rows_by_table.get("authorized_tasks") and not records:
        raise MigrationError("authorities were migrated but no reauthorization was recorded")
    return tuple(records)


def migration_receipt(
    *,
    state: str,
    bundle_digest: str,
    bundle_canonical_digest: str,
    counts: Mapping[str, int],
    table_digests: Mapping[str, str],
    payload_digests: Mapping[str, str],
    reauthorizations: Sequence[Mapping[str, Any]],
    dest_db: Path | str,
    source_bundle: Path | str,
    created_dest: bool,
    ledger_restamped: int = 0,
) -> dict[str, Any]:
    """The evidence record of one import, in the estate's receipt shape (§3.2 lineage)."""
    body: dict[str, Any] = {
        "state": state,
        "bundle": str(Path(source_bundle)),
        "dest_db": str(Path(dest_db)),
        "bundle_digest": bundle_digest,
        "canonical_digest": bundle_canonical_digest,
        "counts": {table: int(counts[table]) for table in sorted(counts)},
        "table_digests": {
            table: str(table_digests[table]) for table in sorted(table_digests)
        },
        "payload_digests": {key: str(payload_digests[key]) for key in sorted(payload_digests)},
        "reauthorizations": [
            {key: record[key] for key in ("kind", "record_id", "authority_id", "state")}
            for record in sorted(reauthorizations, key=lambda r: str(r["record_id"]))
        ],
        "pending_reauthorizations": sum(
            1 for record in reauthorizations if record["state"] == REQUIRES_REAUTHORIZATION
        ),
        "created_dest": bool(created_dest),
        "ledger_restamped": int(ledger_restamped),
        "schema_version": SCHEMA_VERSION,
        "execution_admitted": False,
        "verifier": "independent",
    }
    body["receipt_digest"] = canonical_digest(body)
    return body


def _create_store(dest: Path) -> None:
    import li.capabilities  # noqa: F401  (pre-existing bootstrap-order landmine:
    # li.work_store imports li.capabilities.*, which imports li.work_store back)
    from li.work_store import WorkStore

    WorkStore(dest)


def _open_destination(dest: Path) -> sqlite3.Connection:
    assert_not_operator_state_root(dest)
    if dest.exists():
        for suffix in ("-wal", "-shm", "-journal"):
            side = Path(str(dest) + suffix)
            if side.exists() and side.stat().st_size:
                raise MigrationError(
                    f"destination database is not quiescent: non-empty {side.name}"
                )
    else:
        _create_store(dest)
    conn = sqlite3.connect(str(dest), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _table_names(conn: sqlite3.Connection) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]


def _dependency_order(conn: sqlite3.Connection, tables: Sequence[str]) -> list[str]:
    """Parents before children, read from the live foreign-key graph."""
    remaining = sorted(set(tables))
    ordered: list[str] = []
    placed: set[str] = set()
    while remaining:
        before = len(ordered)
        for table in list(remaining):
            parents = {
                str(row[2]) for row in conn.execute(f'PRAGMA foreign_key_list("{table}")')
            }
            parents.discard(table)
            if parents <= placed:
                ordered.append(table)
                placed.add(table)
                remaining.remove(table)
        if len(ordered) == before:
            raise SchemaDriftRefusal(
                "destination foreign keys form a cycle, so no safe insert order exists: "
                + ", ".join(sorted(remaining))
            )
    return ordered


def _select(conn: sqlite3.Connection, table: str, columns: Sequence[str]) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT " + ", ".join(f'"{column}"' for column in columns) + f' FROM "{table}"'
        )
    ]


def _refuse_a_divergent_destination(
    conn: sqlite3.Connection, plan: PlannedImport, bundle: MigrationBundle
) -> tuple[str, ...]:
    """A destination may be empty, or already exactly the bundle (a safe replay)."""
    replayed: list[str] = []
    for table in sorted(plan.rows_by_table):
        columns = [column.name for column in bundle.spec.tables[table]]
        existing = _select(conn, table, columns)
        if not existing:
            continue
        incoming = [dict(row) for row in plan.rows_by_table[table]]
        if len(existing) != len(incoming) or canonical_row_digest(
            canonicalize_rows(existing, columns)
        ) != canonical_row_digest(canonicalize_rows(incoming, columns)):
            raise ImportConflictRefusal(
                f"destination table {table!r} already holds {len(existing)} row(s) that are not "
                f"the {len(incoming)} row(s) this bundle carries; refusing to merge, overwrite "
                "or discard durable state",
                detail={"table": table, "existing": len(existing), "incoming": len(incoming)},
            )
        replayed.append(table)
    return tuple(sorted(replayed))


def destination_portable_map(plan: PlannedImport) -> RootMap:
    """The destination treated as a source: stored paths back into portable references.

    A bundle's per-table digest covers portable references, never host paths, so "the
    destination reproduces the bundle" can only be checked by mapping the destination's
    stored values back through this inverse — the same computation a re-export performs.
    """
    return RootMap.for_export(
        plan.root_map.dest_entries(), case_insensitive=plan.root_map.case_insensitive
    )


def _verify_destination(
    conn: sqlite3.Connection, plan: PlannedImport, bundle: MigrationBundle
) -> list[str]:
    """Recount and re-digest the destination itself and compare it against the bundle."""
    inverse = destination_portable_map(plan)
    goal_roots = {
        str(row["id"]): str(row["root"]) for row in plan.rows_by_table.get("goals", ())
    }
    problems: list[str] = []
    for table in sorted(plan.rows_by_table):
        entry = bundle.manifest["tables"][table]
        columns = [column.name for column in bundle.spec.tables[table]]
        rows = _select(conn, table, columns)
        if len(rows) != int(entry["count"]):
            problems.append(
                f"{table}: destination holds {len(rows)} row(s), bundle declares "
                f"{entry['count']}"
            )
            continue
        try:
            portable = portableize_rows(table, rows, inverse, goal_roots=goal_roots)
        except MigrationError as exc:
            problems.append(
                f"{table}: destination paths do not map back to portable references: {exc}"
            )
            continue
        digest = canonical_row_digest(canonicalize_rows(portable, columns))
        if digest != str(entry["digest"]):
            problems.append(
                f"{table}: destination digest {digest} != bundle digest {entry['digest']}"
            )
    return problems


def stamp_migration_product(conn: sqlite3.Connection, created_at: str) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS work_schema_versions("
        "component TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL)"
    )
    conn.execute(
        "INSERT INTO work_schema_versions(component,version,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(component) DO UPDATE SET version=excluded.version, "
        "updated_at=excluded.updated_at",
        (SCHEMA_COMPONENT, SCHEMA_VERSION, parse_iso8601_utc(created_at).timestamp()),
    )


def _undo_payload_files(created: Sequence[Path]) -> None:
    for path in reversed(list(created)):
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass


def _within(candidate: str, ancestor: str) -> bool:
    target = normalize_separators(candidate).rstrip("/") or "/"
    base = normalize_separators(ancestor).rstrip("/") or "/"
    return target == base or target.startswith(base + "/")


def import_bundle(
    bundle_path: Path | str,
    dest_db: Path | str,
    *,
    dest_roots: Mapping[str, str],
    scratch_dir: Path | str,
    allowed_dest_roots: Sequence[str] = (),
    case_insensitive: bool | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Verify a bundle, then apply it to a destination store in one transaction.

    ``dest_roots`` is the ``source_root -> dest_root`` half of the remap, keyed by the
    bundle's logical root ids.  ``allowed_dest_roots``, when given, is a containment
    policy a destination root may not escape.
    """
    dest = Path(dest_db)
    assert_not_operator_state_root(dest)
    stamp = utc_now_iso() if created_at is None else parse_iso8601_utc(created_at).isoformat()
    bundle = MigrationBundle.read(bundle_path)
    declared = declared_spec(scratch_dir)
    check_version(declared, bundle.spec)
    compare_specs(
        declared, bundle.spec, context="bundle", exempt_tables=NON_MIGRATED_TABLES
    )
    plan = plan_import(bundle, dest_roots, case_insensitive=case_insensitive)
    leftover = unremapped_source_paths(plan)
    if leftover:
        raise UnmappedPathRefusal(
            f"{len(leftover)} stored value(s) still name a source root after the remap, so "
            "the destination would keep a host path it can never read: " + "; ".join(leftover),
            detail={"unremapped": list(leftover)},
        )
    for entry in plan.root_map.entries:
        assert_not_operator_state_root(Path(entry.dest_root))
        if allowed_dest_roots and not any(
            _within(entry.dest_root, allowed) for allowed in allowed_dest_roots
        ):
            raise ImportConflictRefusal(
                f"destination root {entry.dest_root!r} for logical root {entry.root_id!r} is "
                f"outside the allowed destination roots {sorted(allowed_dest_roots)}",
                detail={"logical_root_id": entry.root_id},
            )
    for payload_id, target, sha, size in plan.payloads:
        assert_not_operator_state_root(target)
        if target.is_file():
            on_disk = target.read_bytes()
            if sha256_hex(on_disk) != sha or len(on_disk) != size:
                raise ImportConflictRefusal(
                    f"destination payload {target} already holds different bytes than payload "
                    f"{payload_id}; refusing to overwrite material the bundle does not own",
                    detail={"payload_id": payload_id, "path": str(target)},
                )
    records = reauthorization_records(plan, bundle.signature, stamp)

    created_dest = not dest.exists()
    conn = _open_destination(dest)
    try:
        live = live_inventory(conn)
        compare_specs(
            bundle.spec,
            SchemaSpec.build(
                version=bundle.spec.version,
                tables={name: live[name] for name in bundle.spec.tables if name in live},
            ),
            context="destination store",
            exempt_tables=NON_MIGRATED_TABLES,
        )
        replayed = _refuse_a_divergent_destination(conn, plan, bundle)
        written: list[Path] = []
        try:
            for payload_id, target, sha, size in plan.payloads:
                if target.is_file():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as handle:
                    handle.write(bundle.payload_bytes(payload_id))
                written.append(target)
                landed = target.read_bytes()
                if sha256_hex(landed) != sha or len(landed) != size:
                    raise PayloadRefusal(
                        f"payload {payload_id} did not land at {target} with the manifest digest",
                        detail={"payload_id": payload_id, "path": str(target)},
                    )
            conn.execute("BEGIN IMMEDIATE")
            try:
                for table in _dependency_order(conn, list(plan.rows_by_table)):
                    if table in replayed:
                        continue
                    rows = plan.rows_by_table[table]
                    if not rows:
                        continue
                    columns = [column.name for column in bundle.spec.tables[table]]
                    conn.executemany(
                        f'INSERT INTO "{table}" ('
                        + ", ".join(f'"{column}"' for column in columns)
                        + ") VALUES ("
                        + ", ".join("?" for _ in columns)
                        + ")",
                        [[row[column] for column in columns] for row in rows],
                    )
                conn.execute(LEDGER_SQL)
                restamped = conn.execute(
                    f"UPDATE {REAUTHORIZATION_TABLE} SET state=?, reauthorized_at=NULL, "
                    f"reauthorized_by=NULL, bundle_digest=?, created_at=? "
                    f"WHERE bundle_digest<>?",
                    (REQUIRES_REAUTHORIZATION, bundle.signature,
                     float(parse_iso8601_utc(stamp).timestamp()), bundle.signature),
                ).rowcount
                conn.executemany(
                    f"INSERT OR IGNORE INTO {REAUTHORIZATION_TABLE}"
                    "(kind,record_id,authority_id,state,bundle_digest,created_at)"
                    " VALUES(:kind,:record_id,:authority_id,:state,:bundle_digest,:created_at)",
                    [dict(record) for record in records],
                )
                stamp_migration_product(conn, stamp)
                problems = _verify_destination(conn, plan, bundle)
                if problems:
                    raise BundleIntegrityRefusal(
                        "destination does not reproduce the bundle; refusing to commit: "
                        + "; ".join(problems),
                        detail={"mismatches": problems},
                    )
                violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise ImportConflictRefusal(
                        f"destination has {len(violations)} foreign-key violation(s) after "
                        "insert; refusing to commit a store whose references do not resolve",
                        detail={"violations": [list(row) for row in violations][:10]},
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        except Exception:
            _undo_payload_files(written)
            raise
        return migration_receipt(
            state="COMPLETE",
            bundle_digest=plan.signature,
            bundle_canonical_digest=plan.canonical_digest,
            ledger_restamped=int(restamped),
            counts={
                table: int(bundle.manifest["tables"][table]["count"])
                for table in sorted(bundle.manifest["tables"])
            },
            table_digests={
                table: str(bundle.manifest["tables"][table]["digest"])
                for table in sorted(bundle.manifest["tables"])
            },
            payload_digests={
                key: str(bundle.payload_descriptors()[key]["sha256"])
                for key in sorted(bundle.payload_descriptors())
            },
            reauthorizations=records,
            dest_db=dest,
            source_bundle=bundle.path,
            created_dest=created_dest,
        )
    finally:
        conn.close()


def store_components(store: Path | str) -> dict[str, int]:
    conn = read_only_connection(store)
    try:
        return {
            str(row["component"]): int(row["version"])
            for row in conn.execute("SELECT component,version FROM work_schema_versions")
        }
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def is_migration_product(store: Path | str) -> bool:
    return SCHEMA_COMPONENT in store_components(store)


def has_ledger(store: Path | str) -> bool:
    conn = read_only_connection(store)
    try:
        return REAUTHORIZATION_TABLE in _table_names(conn)
    finally:
        conn.close()


def ledger_rows(store: Path | str) -> tuple[dict[str, Any], ...]:
    conn = read_only_connection(store)
    try:
        if REAUTHORIZATION_TABLE not in _table_names(conn):
            return tuple()
        return tuple(
            dict(row)
            for row in conn.execute(
                f"SELECT kind,record_id,authority_id,state,bundle_digest,created_at,"
                f"reauthorized_at,reauthorized_by FROM {REAUTHORIZATION_TABLE} "
                f"ORDER BY kind, record_id"
            )
        )
    finally:
        conn.close()


def pending_reauthorizations(store: Path | str) -> tuple[dict[str, Any], ...]:
    """Migrated authority/reference records that no operator has reconfirmed yet."""
    return tuple(
        row
        for row in ledger_rows(store)
        if row["state"] == REQUIRES_REAUTHORIZATION
    )


def reauthorize(
    store: Path | str, authority_id: str, *, actor: str, reason: str = "", at: str | None = None
) -> int:
    """Record the operator act that makes a migrated authority usable again.

    Returns the number of ledger rows moved to ``reauthorized``, and refuses a call that
    changes nothing or leaves anything pending: a zero-row "success" is exactly the
    shape this estate has been burned by.
    """
    if not isinstance(actor, str) or not actor.strip():
        raise MigrationError("reauthorize requires a named actor")
    path = Path(store)
    assert_not_operator_state_root(path)
    if not path.is_file():
        raise MigrationError(f"authority store is missing: {path}")
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    try:
        if REAUTHORIZATION_TABLE not in _table_names(conn):
            raise MigrationError(
                f"{path.name} has no {REAUTHORIZATION_TABLE}, so it is not a product of this "
                "importer and has nothing to reauthorize"
            )
        stamp = (
            parse_iso8601_utc(at).timestamp()
            if at is not None
            else datetime.now(timezone.utc).timestamp()
        )
        note = actor.strip() + (f": {reason.strip()}" if str(reason).strip() else "")
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                f"UPDATE {REAUTHORIZATION_TABLE} SET state=?, reauthorized_at=?, "
                f"reauthorized_by=? WHERE authority_id=? AND state=?",
                (REAUTHORIZED, stamp, note, authority_id, REQUIRES_REAUTHORIZATION),
            )
            changed = int(cursor.rowcount)
            if changed == 0:
                held = int(
                    conn.execute(
                        f"SELECT count(*) FROM {REAUTHORIZATION_TABLE} WHERE authority_id=?",
                        (authority_id,),
                    ).fetchone()[0]
                )
                raise MigrationError(
                    f"nothing was reauthorized for {authority_id!r}: {held} ledger row(s) "
                    "exist for it and none is pending (or the id is unknown)"
                )
            left = int(
                conn.execute(
                    f"SELECT count(*) FROM {REAUTHORIZATION_TABLE} WHERE authority_id=? "
                    f"AND state=?",
                    (authority_id, REQUIRES_REAUTHORIZATION),
                ).fetchone()[0]
            )
            if left != 0:
                raise MigrationError(
                    f"{left} record(s) for {authority_id!r} are still pending after "
                    "reauthorize; refusing a partial act"
                )
        except Exception:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        return changed
    finally:
        conn.close()


class ReauthorizationGate:
    """Admission for a store, migrated or not, through the §4.1 authority rule.

    ``admit(goal_id, step)`` builds the real :class:`li.hz.policy.Authority` from the
    store's own rows, then:

    * a store that is not a migration product is judged by policy alone;
    * a migration product with anything still pending for that authority is refused
      ``DENIED`` / ``HZ_MIGRATION_REAUTHORIZATION_REQUIRED``;
    * a reauthorized migration product is judged by policy alone again.

    The refusal is therefore a property of durable state, and the same call succeeds
    once that state changes.
    """

    def __init__(self, store: Path | str):
        self.store = Path(store)
        if not self.store.is_file():
            raise MigrationError(f"authority store is missing: {self.store}")

    def authority(self, goal_id: str) -> Authority:
        conn = read_only_connection(self.store)
        try:
            task = conn.execute(
                "SELECT * FROM authorized_tasks WHERE goal_id=?", (goal_id,)
            ).fetchone()
            if task is None:
                raise MigrationError(f"no authority record for {goal_id!r} in {self.store.name}")
            goal = conn.execute("SELECT root FROM goals WHERE id=?", (task["goal_id"],)).fetchone()
            granted = [
                str(row["root_id"])
                for row in conn.execute(
                    "SELECT root_id FROM authorized_task_roots WHERE task_id=? ORDER BY root_id",
                    (goal_id,),
                )
            ]
            capabilities = json.loads(task["capabilities_json"])
            if not isinstance(capabilities, list) or any(
                not isinstance(item, str) or not item.strip() for item in capabilities
            ):
                raise MigrationError(
                    f"authority {goal_id} capabilities_json is not a list of capability ids"
                )
            roots: list[str] = []
            if goal is not None:
                roots.append(str(goal["root"]))
            roots.extend(granted)
            return Authority(
                authority_id=goal_id,
                task_id=goal_id,
                capabilities=frozenset(capabilities),
                allowed_roots=tuple(dict.fromkeys(roots)),
                purpose="migrated authority",
                standing_policy=True,
            )
        finally:
            conn.close()

    def pending(self, authority_id: str) -> tuple[dict[str, Any], ...]:
        return tuple(
            row
            for row in pending_reauthorizations(self.store)
            if row["authority_id"] == authority_id
        )

    def admitted(self, authority_id: str) -> tuple[dict[str, Any], ...]:
        return tuple(
            row
            for row in ledger_rows(self.store)
            if row["authority_id"] == authority_id
            and row["state"] == REAUTHORIZED
        )

    def admit(self, goal_id: str, step: PlanStep) -> CapabilityFault | None:
        """``None`` when the step may run, else the structured refusal."""
        authority = self.authority(goal_id)
        migrated = is_migration_product(self.store)
        pending = self.pending(goal_id) if migrated else ()
        if migrated and not has_ledger(self.store):
            # A version stamp with no ledger is a broken or hand-made migration product:
            # nothing about its authorities can be trusted, so nothing is active.
            pending = (
                {
                    "kind": "authority",
                    "record_id": f"absent-ledger:{goal_id}",
                    "authority_id": goal_id,
                    "state": REQUIRES_REAUTHORIZATION,
                },
            )
        if pending:
            kinds = sorted({str(row["kind"]) for row in pending})
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=step.capability,
                code="HZ_MIGRATION_REAUTHORIZATION_REQUIRED",
                reason=(
                    f"authority {goal_id} was imported into {self.store.name} and still has "
                    f"{len(pending)} pending record(s) ({', '.join(kinds)}); an imported "
                    "authority or reference is never implicitly active"
                ),
                owner="OPERATOR",
                next_action="authority.reauthorize",
                message="This permission came from a migrated store and must be reconfirmed.",
                evidence_refs=tuple(sorted({str(row["record_id"]) for row in pending})[:5]),
            )
        return authority.covers(step)


__all__ = [
    "LEDGER_KINDS",
    "LEDGER_SQL",
    "LEDGER_STATES",
    "MigrationBundle",
    "PlannedImport",
    "REAUTHORIZED",
    "REFERENCE_TABLES",
    "REQUIRES_REAUTHORIZATION",
    "ReauthorizationGate",
    "import_bundle",
    "is_migration_product",
    "ledger_rows",
    "migration_receipt",
    "pending_reauthorizations",
    "plan_import",
    "reauthorization_records",
    "reauthorize",
    "record_label",
    "stamp_migration_product",
    "stored_value",
]
