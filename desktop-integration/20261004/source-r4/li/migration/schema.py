"""Declared migration schema version and the live-schema inventory (HZ-047 req. 1).

The per-table column inventory is *read from the live sqlite schema*, never typed
from memory: :func:`declared_spec` builds the estate's real store through
``li.work_store.WorkStore`` in a caller-supplied scratch directory and reads
``PRAGMA table_info`` off it.  That makes this module structurally incapable of
drifting away from the schema the code actually creates, which is the failure mode a
hand-copied column list introduces.

Compatibility rules (hard refusals, never warnings):

* a bundle declaring a **newer** ``schema_version`` than this code refuses to import;
* a bundle declaring an **older unsupported** version refuses to import
  (:data:`SUPPORTED_PRIOR_VERSIONS` is the explicit upgrade-path ledger; it is empty
  while only version 1 exists);
* a bundle **missing a required table** refuses to import;
* a bundle whose **columns differ** from the declared live inventory at the same
  version refuses to import — added, dropped, renamed, retyped, re-defaulted,
  re-nullified or re-ordered columns are all hard errors.

Secret material policy: a table or column whose *name* is secret-shaped is never
part of the migratable inventory.  It is excluded from the bundle and excluded from
the drift comparison, so a host-local credential column can neither leak nor mask
drift elsewhere.  A secret-shaped column that is ``NOT NULL`` cannot be excluded
silently (exclusion would produce an uninsertable row), so export refuses.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from li.hz.values import canonical_digest

#: Envelope identity of a bundle produced by this code.
BUNDLE_KIND = "hz047.migration/1"

#: The component name this lane stamps in ``work_schema_versions`` on import.
SCHEMA_COMPONENT = "hz047"

#: The schema version this code declares.  Bump only with a matching entry added to
#: :data:`SUPPORTED_PRIOR_VERSIONS` for every version that must stay importable.
SCHEMA_VERSION = 1

#: Older bundle versions this code can still import.  Empty == no upgrade path yet.
SUPPORTED_PRIOR_VERSIONS: frozenset[int] = frozenset()

#: ``sqlite`` rowid bookkeeping table, never a migratable table.
SYSTEM_TABLE_PREFIX = "sqlite_"

#: Owned by :mod:`li.work_store` (the version marker) and this lane (the ledger);
#: present in the live inventory, never carried in a bundle.
NON_MIGRATED_TABLES: frozenset[str] = frozenset(
    {"work_schema_versions", "hz_migration_ledger"})

#: The lane-owned durable reauthorization ledger (see :mod:`li.migration.importer`).
REAUTHORIZATION_TABLE = "hz_migration_ledger"

_SECRET_WORDS = (
    "secret|secrets|password|passwords|passwd|credential|credentials|"
    "api_?keys?|apikey|token|tokens|private_?keys?|keystore|authorization"
)
#: Matches a name whose *underscore segments* are ordinary words around exactly one
#: secret word, so ``authorized_tasks`` (no secret segment) and ``token_sha256`` (a
#: digest, exempted separately) are not mistaken for secret material while
#: ``oauth_token``, ``session_password``, ``api_key`` and bare ``secret`` are.
SECRET_NAME_RE = re.compile(
    r"^(?:[a-z0-9]+_)*(?:" + _SECRET_WORDS + r")[0-9]*(?:_[a-z0-9]+)*$",
    re.IGNORECASE,
)
#: A digest of a secret is not the secret; those columns stay migratable.
DIGEST_SUFFIXES: tuple[str, ...] = ("_sha256", "_sha512", "_sha43p", "_digest", "_hash")

_SCHEMA_PROBE_FILENAME = "hz047-schema-probe.sqlite3"


class MigrationError(Exception):
    """Base refusal.  ``code`` is the machine-readable half; automation uses it."""

    code = "HZ_MIGRATION_REFUSED"

    def __init__(self, message: str, *, detail: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail

    def to_public_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "detail": self.detail}


class SchemaVersionRefusal(MigrationError):
    code = "HZ_MIGRATION_SCHEMA_VERSION_UNSUPPORTED"


class MissingTableRefusal(MigrationError):
    code = "HZ_MIGRATION_REQUIRED_TABLE_MISSING"


class SchemaDriftRefusal(MigrationError):
    code = "HZ_MIGRATION_SCHEMA_DRIFT"


class SecretMaterialRefusal(MigrationError):
    code = "HZ_MIGRATION_SECRET_MATERIAL"


class BundleIntegrityRefusal(MigrationError):
    code = "HZ_MIGRATION_BUNDLE_INTEGRITY"


class PayloadRefusal(MigrationError):
    code = "HZ_MIGRATION_PAYLOAD"


class ImportConflictRefusal(MigrationError):
    code = "HZ_MIGRATION_IMPORT_CONFLICT"


class UnmappedPathRefusal(MigrationError):
    code = "HZ_MIGRATION_PATH_UNMAPPED"


class RootRemapCollisionRefusal(MigrationError):
    code = "HZ_MIGRATION_ROOT_REMAP_COLLISION"


class InvalidBundleError(MigrationError):
    code = "HZ_MIGRATION_BUNDLE_MALFORMED"


@dataclass(frozen=True)
class ColumnInfo:
    """One ``PRAGMA table_info`` row, reduced to the identity that must match."""

    cid: int
    name: str
    type: str
    notnull: bool
    default: str | None
    pk: int

    @staticmethod
    def from_pragma(row: Sequence[Any]) -> "ColumnInfo":
        cid, name, type_name, notnull, default, pk = tuple(row)[:6]
        return ColumnInfo(
            cid=int(cid),
            name=str(name),
            type=str(type_name or "").upper(),
            notnull=bool(notnull),
            default=None if default is None else str(default),
            pk=int(pk),
        )

    def to_public(self) -> dict[str, Any]:
        return {
            "cid": self.cid,
            "name": self.name,
            "type": self.type,
            "notnull": self.notnull,
            "default": self.default,
            "pk": self.pk,
        }

    @staticmethod
    def from_public(value: Mapping[str, Any]) -> "ColumnInfo":
        if not isinstance(value, Mapping):
            raise InvalidBundleError("column entry must be an object")
        for key in ("cid", "name", "type", "notnull", "default", "pk"):
            if key not in value:
                raise InvalidBundleError(f"column entry missing '{key}'")
        return ColumnInfo(
            cid=value["cid"],
            name=value["name"],
            type=value["type"],
            notnull=value["notnull"],
            default=value["default"],
            pk=value["pk"],
        )


def is_secret_table(name: str) -> bool:
    """True when a table name is secret-shaped and must never be exported."""
    return bool(SECRET_NAME_RE.match(str(name)))


def is_secret_column(name: str) -> bool:
    """True when a column name holds raw secret material (digests stay allowed)."""
    text = str(name)
    if text.lower().endswith(DIGEST_SUFFIXES):
        return False
    return bool(SECRET_NAME_RE.match(text))


def is_auxiliary_table(name: str) -> bool:
    """A table this lane owns and stamps, which is not itself migrated."""
    return name in NON_MIGRATED_TABLES


def migratable_tables(table_names: Iterable[str]) -> tuple[str, ...]:
    """The inventory a bundle may carry: live tables minus markers, secrets and system."""
    return tuple(
        sorted(
            name
            for name in table_names
            if not str(name).startswith(SYSTEM_TABLE_PREFIX)
            and not is_auxiliary_table(name)
            and not is_secret_table(name)
        )
    )


def live_inventory(
    conn: sqlite3.Connection, *, include_secrets: bool = False
) -> dict[str, tuple[ColumnInfo, ...]]:
    """Read the LIVE column inventory of every user table through ``PRAGMA``."""
    names = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    inventory: dict[str, tuple[ColumnInfo, ...]] = {}
    for name in names:
        if not include_secrets and is_secret_table(name):
            continue
        columns = tuple(
            ColumnInfo.from_pragma(row)
            for row in conn.execute(f'PRAGMA table_info("{name}")')
        )
        if not include_secrets:
            columns = tuple(c for c in columns if not is_secret_column(c.name))
        inventory[name] = columns
    return inventory


@dataclass(frozen=True)
class SchemaSpec:
    """A declared (or bundle-carried) schema: version + per-table column inventory."""

    version: int
    component: str
    tables: Mapping[str, tuple[ColumnInfo, ...]]
    digest: str

    @classmethod
    def build(
        cls, *, version: int, component: str = SCHEMA_COMPONENT,
        tables: Mapping[str, Sequence[ColumnInfo]],
    ) -> "SchemaSpec":
        if type(version) is not int or version < 0:
            raise MigrationError("schema version must be a non-negative int")
        if not isinstance(component, str) or not component.strip():
            raise MigrationError("schema component is required")
        frozen = {str(name): tuple(columns) for name, columns in tables.items()}
        return cls(
            version=version,
            component=component,
            tables=frozen,
            digest=canonical_digest(cls._payload(version, component, frozen)),
        )

    @staticmethod
    def _payload(
        version: int, component: str, tables: Mapping[str, tuple[ColumnInfo, ...]]
    ) -> dict[str, Any]:
        return {
            "schema_version": version,
            "schema_component": component,
            "tables": {
                name: [column.to_public() for column in sorted(tables[name], key=lambda c: c.cid)]
                for name in sorted(tables)
            },
        }

    def to_public(self) -> dict[str, Any]:
        payload = self._payload(self.version, self.component, self.tables)
        payload["spec_digest"] = self.digest
        return payload

    @staticmethod
    def from_public(value: Mapping[str, Any]) -> "SchemaSpec":
        if not isinstance(value, Mapping):
            raise InvalidBundleError("schema spec must be an object")
        for key in ("schema_version", "schema_component", "tables", "spec_digest"):
            if key not in value:
                raise InvalidBundleError(f"schema spec missing '{key}'")
        raw_tables = value["tables"]
        if not isinstance(raw_tables, Mapping):
            raise InvalidBundleError("schema spec tables must be an object")
        tables = {}
        for name in sorted(raw_tables):
            columns = raw_tables[name]
            if not isinstance(columns, list) or not columns:
                raise InvalidBundleError(f"schema spec table '{name}' has no columns")
            tables[str(name)] = tuple(ColumnInfo.from_public(c) for c in columns)
        spec = SchemaSpec.build(
            version=value["schema_version"],
            component=value["schema_component"],
            tables=tables,
        )
        if spec.digest != value["spec_digest"]:
            raise BundleIntegrityRefusal(
                f"schema spec digest mismatch: declared {value['spec_digest']!r}"
            )
        return spec

    def required_tables(self) -> tuple[str, ...]:
        return tuple(sorted(self.tables))

    def primary_key(self, table: str) -> tuple[str, ...]:
        if table not in self.tables:
            raise MigrationError(f"unknown table in declared schema: {table}")
        return tuple(c.name for c in sorted(self.tables[table], key=lambda c: c.pk) if c.pk > 0)

    def columns(self, table: str) -> tuple[str, ...]:
        return tuple(c.name for c in self.tables[table])


def declared_spec(scratch_dir: Path | str) -> SchemaSpec:
    """The LIVE schema of the estate store, inspected through ``PRAGMA table_info``.

    ``scratch_dir`` is where the throwaway probe database is created; the caller owns
    it (the HZ lane tests pass ``tmp_path``).  Nothing outside that directory is
    written, and no existing file in it is replaced.
    """
    scratch = Path(scratch_dir)
    if not scratch.is_dir():
        raise MigrationError(f"scratch directory for the schema probe is missing: {scratch}")
    assert_not_operator_state_root(scratch)
    import li.capabilities  # noqa: F401  (pre-existing bootstrap-order landmine:
    # li.work_store imports li.capabilities.*, which imports li.work_store back)
    from li.work_store import WorkStore

    probe = scratch / _SCHEMA_PROBE_FILENAME
    WorkStore(probe)
    conn = sqlite3.connect(probe.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        inventory = live_inventory(conn, include_secrets=True)
        inventory = {
            name: tuple(c for c in columns if not is_secret_column(c.name))
            for name, columns in inventory.items()
        }
    finally:
        conn.close()
    if not inventory:
        raise SchemaDriftRefusal("live WorkStore schema probe produced no tables")
    return SchemaSpec.build(version=SCHEMA_VERSION, tables=inventory)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sha256_hex(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def canonical_row_digest(rows: Sequence[str]) -> str:
    """``sha256:``-prefixed digest over canonically ordered canonical row texts."""
    return canonical_digest(list(rows))


def check_version(declared: SchemaSpec, actual: SchemaSpec) -> None:
    """Forward/backward version gate.  Newer-than-declared is refused outright."""
    if type(actual.version) is not int or type(declared.version) is not int:
        raise SchemaVersionRefusal("schema version must be an integer")
    if actual.component != declared.component:
        raise SchemaVersionRefusal(
            f"schema component differs: bundle declares {actual.component!r}, "
            f"this code is {declared.component!r}"
        )
    if actual.version > declared.version:
        raise SchemaVersionRefusal(
            f"refusing to import schema version {actual.version}: this code declares "
            f"{declared.version} and cannot read a newer schema",
            detail={"bundle_version": actual.version, "declared_version": declared.version},
        )
    if actual.version < declared.version and actual.version not in SUPPORTED_PRIOR_VERSIONS:
        raise SchemaVersionRefusal(
            f"refusing to import schema version {actual.version}: no declared upgrade "
            f"path from {actual.version} to {declared.version} "
            f"(supported prior versions: {sorted(SUPPORTED_PRIOR_VERSIONS) or 'none'})",
            detail={"bundle_version": actual.version, "declared_version": declared.version},
        )


def compare_specs(
    declared: SchemaSpec,
    actual: SchemaSpec,
    *,
    context: str = "bundle",
    exempt_tables: frozenset[str] = NON_MIGRATED_TABLES,
) -> None:
    """Table/column inventory gate.  Every difference at a declared version is fatal.

    ``exempt_tables`` names tables that legitimately sit outside a bundle (the version
    marker and this lane's reauthorization ledger).  It is deliberately narrow: a caller
    inspecting a *live store* passes only the ledger, so a source missing
    ``work_schema_versions`` still refuses.
    """
    if actual.version == declared.version:
        strict = True
    else:
        strict = actual.version in SUPPORTED_PRIOR_VERSIONS
    exempt = frozenset(exempt_tables)
    missing = [
        name
        for name in declared.required_tables()
        if name not in actual.tables and name not in exempt
    ]
    if missing:
        raise MissingTableRefusal(
            f"{context} is missing required table(s): {', '.join(missing)} "
            f"(declared schema version {declared.version})",
            detail={"missing_tables": missing, "context": context},
        )
    unknown = [
        name
        for name in actual.tables
        if name not in declared.tables
        and not is_secret_table(name)
        and name not in exempt
    ]
    if unknown:
        raise SchemaDriftRefusal(
            f"{context} has table(s) the declared schema does not: {', '.join(sorted(unknown))}",
            detail={"unknown_tables": sorted(unknown), "context": context},
        )
    for name in sorted(declared.tables):
        if name not in actual.tables:
            continue
        want = declared.tables[name]
        have = actual.tables[name]
        if strict:
            if want != have:
                raise SchemaDriftRefusal(
                    f"{context} column inventory differs for table '{name}': "
                    f"{_column_diff_text(want, have)}",
                    detail={"table": name, "diff": _column_diff(want, have), "context": context},
                )
        else:
            want_names = {c.name for c in want}
            have_names = {c.name for c in have}
            dropped = sorted(want_names - have_names)
            if dropped:
                raise MissingTableRefusal(
                    f"{context} table '{name}' is missing column(s) required by "
                    f"declared schema v{declared.version}: {', '.join(dropped)}",
                    detail={"table": name, "missing_columns": dropped},
                )


def _column_diff(
    want: Sequence[ColumnInfo], have: Sequence[ColumnInfo]
) -> dict[str, list[str]]:
    wanted = {c.name: c for c in want}
    present = {c.name: c for c in have}
    diff = {
        "missing_columns": sorted(set(wanted) - set(present)),
        "unexpected_columns": sorted(set(present) - set(wanted)),
        "changed_columns": sorted(
            name for name in set(wanted) & set(present) if wanted[name] != present[name]
        ),
    }
    if not diff["missing_columns"] and not diff["unexpected_columns"] and not diff["changed_columns"]:
        # Same column identity set in a different declared order.
        diff["order"] = ["cid/name order differs"] if [c.cid for c in want] != [c.cid for c in have] else []
    return diff


def _column_diff_text(
    want: Sequence[ColumnInfo], have: Sequence[ColumnInfo]
) -> str:
    diff = _column_diff(want, have)
    parts = []
    if diff["missing_columns"]:
        parts.append("missing " + ", ".join(diff["missing_columns"]))
    if diff["unexpected_columns"]:
        parts.append("unexpected " + ", ".join(diff["unexpected_columns"]))
    if diff["changed_columns"]:
        parts.append("changed " + ", ".join(sorted(diff["changed_columns"])))
    if diff.get("order"):
        parts.append("column order differs")
    return "; ".join(parts) if parts else "unknown difference"


def assert_not_operator_state_root(path: Path | str) -> None:
    """The inherited ``state/*.sqlite3`` files are operator data; never a migration I/O target."""
    candidate = Path(os.path.abspath(str(path)))
    for anchor in _state_anchors():
        try:
            candidate.relative_to(anchor)
        except ValueError:
            continue
        raise MigrationError(
            f"refusing to touch operator state directory {anchor}: {candidate} "
            "(inherited state/*.sqlite3 is operator data, never migration material)"
        )


def _state_anchors() -> tuple[Path, ...]:
    root = Path(__file__).resolve().parents[2]
    return (root / "state",)


def read_only_connection(path: Path | str) -> sqlite3.Connection:
    """A quiescent, ``mode=ro`` connection: a source store is never writable here."""
    resolved = Path(path)
    assert_not_operator_state_root(resolved)
    if not resolved.is_file():
        raise MigrationError(f"source database is missing: {resolved}")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(resolved) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise MigrationError(
                f"source database is not quiescent: non-empty {sidecar.name}",
                detail={"sidecar": sidecar.name},
            )
    uri = resolved.resolve().as_uri() + "?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


