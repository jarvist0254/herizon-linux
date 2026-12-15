"""Herizon OS migration lane — HZ-047.

"Migration export/import (versioned schema, root remap, reauthorize, preserve IDs,
verify counts/digests)."

Modules:

* :mod:`li.migration.schema`   - declared schema version + the live ``PRAGMA``-derived
  column inventory, the compatibility rules, and the shared refusal types.
* :mod:`li.migration.remap`    - ``source_root -> dest_root`` for stored absolute
  paths, case-safe on Windows and case-exact on Linux, refusing a collapsing map.
* :mod:`li.migration.export`   - the signed, host-independent bundle writer.
* :mod:`li.migration.importer` - verify-then-commit importer plus the durable
  reauthorization ledger and the admission gate.

Dependency direction stays inside the lane rule (``li/hz/*`` is the leaf and
``li/work_store.py`` owns the durable schema; nothing here re-declares either):

    li/migration/*  ->  li/hz/{values,availability,plan,policy}.py, li/work_store.py
"""
from __future__ import annotations

from li.migration.remap import (
    PortablePath,
    RootEntry,
    RootMap,
    build_root_map,
    fold_path,
    from_portable,
    host_is_case_insensitive,
    is_absolute_form,
    is_posix_absolute,
    is_windows_absolute,
    join_root,
    normalize_root,
    normalize_separators,
    portable_from_json,
    portable_to_json,
    split_absolute,
    to_portable,
)
from li.migration.schema import (
    BUNDLE_KIND,
    NON_MIGRATED_TABLES,
    REAUTHORIZATION_TABLE,
    SCHEMA_COMPONENT,
    SCHEMA_VERSION,
    SUPPORTED_PRIOR_VERSIONS,
    BundleIntegrityRefusal,
    ColumnInfo,
    ImportConflictRefusal,
    InvalidBundleError,
    MigrationError,
    MissingTableRefusal,
    PayloadRefusal,
    RootRemapCollisionRefusal,
    SchemaDriftRefusal,
    SchemaSpec,
    SchemaVersionRefusal,
    SecretMaterialRefusal,
    UnmappedPathRefusal,
    assert_not_operator_state_root,
    check_version,
    compare_specs,
    declared_spec,
    is_auxiliary_table,
    is_secret_column,
    is_secret_table,
    live_inventory,
    migratable_tables,
)

__all__ = [
    "BUNDLE_KIND",
    "SCHEMA_COMPONENT",
    "SCHEMA_VERSION",
    "SUPPORTED_PRIOR_VERSIONS",
    "NON_MIGRATED_TABLES",
    "REAUTHORIZATION_TABLE",
    "ColumnInfo",
    "SchemaSpec",
    "declared_spec",
    "live_inventory",
    "migratable_tables",
    "compare_specs",
    "check_version",
    "assert_not_operator_state_root",
    "is_secret_table",
    "is_secret_column",
    "is_auxiliary_table",
    "MigrationError",
    "SchemaVersionRefusal",
    "MissingTableRefusal",
    "SchemaDriftRefusal",
    "SecretMaterialRefusal",
    "BundleIntegrityRefusal",
    "PayloadRefusal",
    "ImportConflictRefusal",
    "InvalidBundleError",
    "UnmappedPathRefusal",
    "RootRemapCollisionRefusal",
    "PortablePath",
    "RootEntry",
    "RootMap",
    "build_root_map",
    "to_portable",
    "from_portable",
    "split_absolute",
    "join_root",
    "normalize_root",
    "normalize_separators",
    "fold_path",
    "host_is_case_insensitive",
    "is_absolute_form",
    "is_windows_absolute",
    "is_posix_absolute",
    "portable_to_json",
    "portable_from_json",
]
