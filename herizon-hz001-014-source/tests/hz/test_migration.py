"""HZ-047 - migration export/import: versioned schema, root remap, reauthorize,
verify counts/digests, preserve IDs.

Every write here lands under ``tmp_path``.  The inherited ``state/*.sqlite3`` files are
operator data: this module never opens, copies, migrates or restores one, and one test
asserts the lane refuses even when asked to.

The fixture store is built through ``li.work_store.WorkStore`` (the estate's only
durable ledger) so the schema under migration is the live one; its rows are seeded with
explicit SQL because the subject here is the bundle, not the queue.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import pytest

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.plan import EffectClass, PlanStep, PrivilegeClass, Reversibility
from li.hz.values import canonical_digest, canonical_json, parse_iso8601_utc
from li.migration import export as hz_export
from li.migration import importer as hz_import
from li.migration import schema as hz_schema
from li.migration.export import (
    MANIFEST_MEMBER,
    SCHEMA_MEMBER,
    export_bundle,
    prepare_bundle,
    write_bundle,
)
from li.migration.importer import (
    REQUIRES_REAUTHORIZATION,
    MigrationBundle,
    ReauthorizationGate,
    import_bundle,
    is_migration_product,
    ledger_rows,
    pending_reauthorizations,
    plan_import,
    reauthorize,
    unremapped_source_paths,
)
from li.migration.remap import (
    PortablePath,
    RootMap,
    fold_path,
    is_absolute_form,
    join_root,
    normalize_root,
    normalize_separators,
    split_absolute,
)
from li.migration.schema import (
    REAUTHORIZATION_TABLE,
    SCHEMA_VERSION,
    BundleIntegrityRefusal,
    ColumnInfo,
    ImportConflictRefusal,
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
    canonical_row_digest,
    check_version,
    declared_spec,
    live_inventory,
    sha256_hex,
)

CREATED = 1758000000.0
FROZEN = "2026-09-24T00:00:00+00:00"
SECRET_TOKEN = "hz047-live-secret-9f2c7a41d0e64b8fa3c5176d9e2b0f44"
REPO_ROOT = Path(__file__).resolve().parents[2]
OPERATOR_STATE_ROOT = REPO_ROOT / "state"

GOAL_COLUMNS = ["id", "objective", "root", "kind", "state", "summary", "error",
                "created_at", "updated_at"]
WORK_COLUMNS = ["goal_id", "path", "kind", "status", "bytes", "sha256", "excerpt",
                "reason", "mtime_ns"]
TASK_COLUMNS = ["goal_id", "request_key", "request_json", "request_sha256", "project_id",
                "conversation_id", "route_hint", "capabilities_json",
                "expected_artifacts_json", "checks_json", "phase", "reconcile_required",
                "created_at", "updated_at"]

#: What the fixture seeds, per table.  Asserted, never assumed: every negative control
#: below is meaningless if its table is empty.
SEEDED = {
    "goals": 2,
    "work_entries": 4,
    "authorized_tasks": 1,
    "authorized_task_roots": 1,
    "task_events": 2,
    "task_attempts": 1,
    "task_artifacts": 2,
    "task_checks": 1,
    "task_actions": 1,
    "task_action_events": 1,
    "file_transactions": 1,
    "file_transaction_events": 1,
    "file_transaction_steps": 1,
    "file_transaction_execution_sessions": 1,
    "file_transaction_step_permits": 1,
    "file_transaction_checkpoints": 1,
}
SEEDED_TOTAL = sum(SEEDED.values())


# ------------------------------------------------------------- fixture construction


def make_store(tmp_path: Path, name: str) -> Path:
    import li.capabilities  # noqa: F401  (pre-existing bootstrap-order landmine)
    from li.work_store import WorkStore

    path = tmp_path / name
    WorkStore(path)
    return path


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def write_file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def row(columns: Sequence[str], values: Mapping[str, Any]) -> dict[str, Any]:
    if set(columns) != set(values):
        raise AssertionError(f"seed columns differ: {sorted(set(columns) ^ set(values))}")
    return dict(values)


def insert(conn: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]]) -> None:
    if not rows:
        return
    columns = list(rows[0])
    conn.executemany(
        f'INSERT INTO "{table}" (' + ", ".join(f'"{c}"' for c in columns) + ") VALUES ("
        + ", ".join("?" for _ in columns) + ")",
        [[r[c] for c in columns] for r in rows],
    )


def posix(path: Path) -> str:
    return path.resolve().as_posix()


def seed_source(tmp_path: Path, *, extra_work_entries: Sequence[tuple[str, str]] = ()) -> dict:
    """One source store, its payload files, and a referentially complete seed graph."""
    root = tmp_path / "source"
    documents = root / "documents"
    notes = root / "notes"
    artifacts = root / "artifacts"
    store = make_store(tmp_path, "source.db")
    alpha = write_file(documents / "alpha.txt", "alpha contents\n")
    beta = write_file(documents / "beta.md", "# beta\n")
    gamma = write_file(notes / "gamma.txt", "gamma contents\n")
    out = write_file(artifacts / "out.json", '{"outcome":"pass"}\n')
    log = write_file(artifacts / "run.log", "line one\nline two\n")
    digest = lambda path: sha256_hex(path.read_bytes())  # noqa: E731

    goals = [
        row(GOAL_COLUMNS, {"id": "goal-docs", "objective": "read the documents folder",
                          "root": posix(documents), "kind": "goal", "state": "complete",
                          "summary": "two files read", "error": None,
                          "created_at": CREATED, "updated_at": CREATED}),
        row(GOAL_COLUMNS, {"id": "goal-notes", "objective": "read the notes folder",
                          "root": posix(notes), "kind": "goal", "state": "complete",
                          "summary": "one file read", "error": None,
                          "created_at": CREATED, "updated_at": CREATED}),
    ]
    work_entries = [
        row(WORK_COLUMNS, {"goal_id": "goal-docs", "path": posix(alpha), "kind": "file",
                           "status": "read", "bytes": alpha.stat().st_size,
                           "sha256": digest(alpha), "excerpt": "alpha contents",
                           "reason": None, "mtime_ns": 1}),
        row(WORK_COLUMNS, {"goal_id": "goal-docs", "path": posix(beta), "kind": "file",
                           "status": "read", "bytes": beta.stat().st_size,
                           "sha256": digest(beta), "excerpt": "# beta",
                           "reason": None, "mtime_ns": 2}),
        row(WORK_COLUMNS, {"goal_id": "goal-docs", "path": ".", "kind": "directory",
                           "status": "indexed", "bytes": 0, "sha256": None,
                           "excerpt": None, "reason": "goal root", "mtime_ns": None}),
        row(WORK_COLUMNS, {"goal_id": "goal-notes", "path": posix(gamma), "kind": "file",
                           "status": "read", "bytes": gamma.stat().st_size,
                           "sha256": digest(gamma), "excerpt": "gamma contents",
                           "reason": None, "mtime_ns": 3}),
    ]
    for goal_id, path in extra_work_entries:
        work_entries.append(
            row(WORK_COLUMNS, {"goal_id": goal_id, "path": path, "kind": "file",
                               "status": "skipped", "bytes": 0, "sha256": None,
                               "excerpt": None, "reason": "case alias", "mtime_ns": None})
        )
    conn = connect(store)
    try:
        insert(conn, "goals", goals)
        insert(conn, "work_entries", work_entries)
        insert(conn, "authorized_tasks", [
            row(TASK_COLUMNS, {"goal_id": "goal-docs", "request_key": "req-hz047-0001",
                               "request_json": '{"capability":"files.open"}',
                               "request_sha256": sha256_hex(b"request"),
                               "project_id": "proj-0001", "conversation_id": "conv-0001",
                               "route_hint": "local",
                               "capabilities_json": json.dumps(["files.open"]),
                               "expected_artifacts_json": json.dumps(["out.json"]),
                               "checks_json": json.dumps([]), "phase": "queued",
                               "reconcile_required": 0, "created_at": CREATED,
                               "updated_at": CREATED})])
        insert(conn, "authorized_task_roots", [
            row(["task_id", "root_id", "created_at"],
                {"task_id": "goal-docs", "root_id": "proj-0001", "created_at": CREATED})])
        insert(conn, "task_events", [
            row(["id", "task_id", "phase", "message", "details_json", "created_at"],
                {"id": 1, "task_id": "goal-docs", "phase": "queued",
                 "message": "accepted", "details_json": "{}", "created_at": CREATED}),
            row(["id", "task_id", "phase", "message", "details_json", "created_at"],
                {"id": 2, "task_id": "goal-docs", "phase": "complete",
                 "message": "done", "details_json": '{"files":2}',
                 "created_at": CREATED + 1})])
        insert(conn, "task_attempts", [
            row(["task_id", "attempt", "route", "provider", "model", "access_mode",
                 "state", "evidence_json", "created_at"],
                {"task_id": "goal-docs", "attempt": 1, "route": "local",
                 "provider": "none", "model": None, "access_mode": "offline",
                 "state": "succeeded", "evidence_json": "{}", "created_at": CREATED})])
        insert(conn, "task_artifacts", [
            row(["id", "task_id", "path", "sha256", "bytes", "status", "created_at"],
                {"id": 1, "task_id": "goal-docs", "path": posix(out),
                 "sha256": digest(out), "bytes": out.stat().st_size,
                 "status": "verified", "created_at": CREATED}),
            row(["id", "task_id", "path", "sha256", "bytes", "status", "created_at"],
                {"id": 2, "task_id": "goal-docs", "path": posix(log),
                 "sha256": digest(log), "bytes": log.stat().st_size,
                 "status": "verified", "created_at": CREATED})])
        insert(conn, "task_checks", [
            row(["id", "task_id", "kind", "outcome", "exit_code", "output", "created_at"],
                {"id": 1, "task_id": "goal-docs", "kind": "digest", "outcome": "pass",
                 "exit_code": 0, "output": "ok", "created_at": CREATED})])
        insert(conn, "task_actions", [
            row(["action_id", "task_id", "request_key", "capability_id", "request_json",
                 "request_sha256", "state", "receipt_json", "receipt_sha256",
                 "created_at", "updated_at"],
                {"action_id": "act-0001", "task_id": "goal-docs",
                 "request_key": "act-req-0001", "capability_id": "files.open",
                 "request_json": '{"capability":"files.open"}',
                 "request_sha256": sha256_hex(b"a"), "state": "observed",
                 "receipt_json": '{"verification":"PASS"}',
                 "receipt_sha256": sha256_hex(b"v"), "created_at": CREATED,
                 "updated_at": CREATED})])
        insert(conn, "task_action_events", [
            row(["id", "action_id", "task_id", "previous_state", "state", "kind",
                 "payload_json", "payload_sha256", "created_at"],
                {"id": 1, "action_id": "act-0001", "task_id": "goal-docs",
                 "previous_state": "prepared", "state": "observed", "kind": "observed",
                 "payload_json": "{}", "payload_sha256": sha256_hex(b"p"),
                 "created_at": CREATED})])
        insert(conn, "file_transactions", [
            row(["transaction_id", "task_id", "request_key", "request_json",
                 "request_sha256", "state", "result_json", "result_sha256", "undo_id",
                 "undo_request_key", "undo_request_json", "undo_request_sha256",
                 "undo_receipt_json", "undo_receipt_sha256", "undo_created_at",
                 "created_at", "updated_at"],
                {"transaction_id": "tx-0001", "task_id": "goal-docs",
                 "request_key": "tx-req-0001", "request_json": '{"operation":"copy"}',
                 "request_sha256": sha256_hex(b"tx"), "state": "applied",
                 "result_json": '{"published":true}',
                 "result_sha256": sha256_hex(b"result"), "undo_id": None,
                 "undo_request_key": None, "undo_request_json": None,
                 "undo_request_sha256": None, "undo_receipt_json": None,
                 "undo_receipt_sha256": None, "undo_created_at": None,
                 "created_at": CREATED, "updated_at": CREATED})])
        insert(conn, "file_transaction_events", [
            row(["id", "transaction_id", "task_id", "previous_state", "state", "kind",
                 "payload_json", "payload_sha256", "created_at"],
                {"id": 1, "transaction_id": "tx-0001", "task_id": "goal-docs",
                 "previous_state": "prepared", "state": "applied", "kind": "applied",
                 "payload_json": "{}", "payload_sha256": sha256_hex(b"e"),
                 "created_at": CREATED})])
        insert(conn, "file_transaction_steps", [
            row(["transaction_id", "task_id", "ordinal", "kind", "state", "intent_json",
                 "intent_sha256", "receipt_json", "receipt_sha256", "created_at",
                 "updated_at"],
                {"transaction_id": "tx-0001", "task_id": "goal-docs", "ordinal": 0,
                 "kind": "validate_source", "state": "applied",
                 "intent_json": '{"kind":"validate_source"}',
                 "intent_sha256": sha256_hex(b"i"), "receipt_json": None,
                 "receipt_sha256": None, "created_at": CREATED,
                 "updated_at": CREATED})])
        insert(conn, "file_transaction_execution_sessions", [
            row(["transaction_id", "task_id", "token_sha256", "state", "created_at",
                 "updated_at"],
                {"transaction_id": "tx-0001", "task_id": "goal-docs",
                 "token_sha256": sha256_hex(b"token"), "state": "completed",
                 "created_at": CREATED, "updated_at": CREATED})])
        insert(conn, "file_transaction_step_permits", [
            row(["transaction_id", "task_id", "ordinal", "token_sha256", "state",
                 "created_at", "updated_at"],
                {"transaction_id": "tx-0001", "task_id": "goal-docs", "ordinal": 0,
                 "token_sha256": sha256_hex(b"token"), "state": "consumed",
                 "created_at": CREATED, "updated_at": CREATED})])
        insert(conn, "file_transaction_checkpoints", [
            row(["checkpoint_id", "transaction_id", "task_id", "step_ordinal", "role",
                 "state", "metadata_json", "metadata_sha256", "storage_ref",
                 "created_at"],
                {"checkpoint_id": "checkpoint-0001", "transaction_id": "tx-0001",
                 "task_id": "goal-docs", "step_ordinal": 0, "role": "source",
                 "state": "verified", "metadata_json": '{"schema_version":1}',
                 "metadata_sha256": sha256_hex(b"m"),
                 "storage_ref": "checkpoints/tx-0001/source.bin",
                 "created_at": CREATED})])
        conn.commit()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        conn.close()
    expected = dict(SEEDED)
    if extra_work_entries:
        expected["work_entries"] = SEEDED["work_entries"] + len(extra_work_entries)
    actual = {table: count_of(store, table) for table in expected}
    assert actual == expected, f"fixture drift: {actual}"
    return {
        "store": store, "root": root, "documents": documents, "notes": notes,
        "artifacts": artifacts,
        "payloads": {"alpha": alpha, "beta": beta, "gamma": gamma, "out": out,
                     "log": log},
        "logical_roots": {"hz047": posix(root)},
    }


def export_source(tmp_path: Path, source: Mapping[str, Any], name: str = "bundle.zip",
                  **kw: Any):
    return export_bundle(source["store"], tmp_path / name,
                         logical_roots=source["logical_roots"], scratch_dir=tmp_path, **kw)


def dest_roots(tmp_path: Path, name: str = "destination") -> dict[str, str]:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    return {"hz047": posix(root)}


def import_source(tmp_path: Path, *, bundle: str = "bundle.zip",
                  dest: str = "destination", dest_db: str = "imported.db",
                  **kw: Any) -> dict:
    return import_bundle(tmp_path / bundle, tmp_path / dest_db,
                         dest_roots=dest_roots(tmp_path, dest), scratch_dir=tmp_path, **kw)


def rebuild_bundle(tmp_path: Path, bundle: Path, *,
                   out_name: str = "rebuilt-bundle.zip",
                   mutate_member: Callable[[dict[str, Any], dict[str, bytes]], None] | None = None,
                   mutate_schema: Callable[[dict[str, Any]], None] | None = None,
                   mutate_manifest: Callable[[dict[str, Any], dict[str, bytes]], None] | None = None,
                   resign: bool = True) -> Path:
    """Rewrite a bundle the way a different build - or an attacker - would."""
    with zipfile.ZipFile(bundle, "r") as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(members[MANIFEST_MEMBER].decode("utf-8"))
    if mutate_member is not None:
        mutate_member(manifest, members)
    if mutate_schema is not None:
        schema = json.loads(members[SCHEMA_MEMBER].decode("utf-8"))
        mutate_schema(schema)
        rebuilt = SchemaSpec.build(
            version=schema["schema_version"], component=schema["schema_component"],
            tables={name: tuple(ColumnInfo.from_public(entry) for entry in columns)
                    for name, columns in schema["tables"].items()})
        members[SCHEMA_MEMBER] = (canonical_json(rebuilt.to_public()) + "\n").encode("utf-8")
        manifest["spec_digest"] = rebuilt.digest
    if mutate_manifest is not None:
        mutate_manifest(manifest, members)
    if resign:
        manifest["member_digests"] = {
            name: {"sha256": sha256_hex(blob), "bytes": len(blob)}
            for name, blob in sorted(members.items()) if name != MANIFEST_MEMBER}
        manifest["signature"] = canonical_digest(
            {key: value for key, value in manifest.items() if key != "signature"})
    out = tmp_path / out_name
    if out.exists():
        out.unlink()
    write_bundle(hz_export.PreparedBundle(
        members={name: blob for name, blob in members.items() if name != MANIFEST_MEMBER},
        manifest=manifest), out)
    return out


def table_editor(table: str, mutate: Callable[[dict[str, Any]], None],
                 *, resync_digest: bool = False):
    """Change one table's rows in place; optionally keep its declared digest in step."""
    def apply(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        member = f"tables/{table}.jsonl"
        rows = [json.loads(line) for line in members[member].decode("utf-8").splitlines()]
        for entry in rows:
            mutate(entry)
        lines = sorted(canonical_json(entry) for entry in rows)
        members[member] = ("\n".join(lines) + "\n").encode("utf-8")
        if resync_digest:
            manifest["tables"][table]["digest"] = canonical_row_digest(lines)
            manifest["tables"][table]["count"] = len(lines)
    return apply


def count_of(store: Path, table: str) -> int:
    conn = connect(store)
    try:
        return int(conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0])
    finally:
        conn.close()


def ids_of(store: Path, table: str, column: str = "id") -> list[Any]:
    conn = connect(store)
    try:
        return [r[0] for r in conn.execute(f'SELECT "{column}" FROM "{table}" ORDER BY 1')]
    finally:
        conn.close()


def step_for(target: str, capability: str = "files.open") -> PlanStep:
    return PlanStep(step_id="step-01", capability=capability, capability_version="1",
                    target=target, arguments={}, privilege=PrivilegeClass.USER,
                    effect=EffectClass.READ, reversibility=Reversibility.REVERSIBLE,
                    postcondition="the selected file is opened and its title is observed")


# --------------------------------------------------- requirement 1: versioned schema


def test_declared_spec_is_read_from_the_live_sqlite_schema(tmp_path: Path) -> None:
    store = make_store(tmp_path, "live.db")
    spec = declared_spec(tmp_path)
    assert (tmp_path / "hz047-schema-probe.sqlite3").is_file(), (
        "the declared inventory must come from a real store, not a literal in this module")
    conn = connect(store)
    try:
        live = live_inventory(conn)
        pragma_goals = [r[1] for r in conn.execute("PRAGMA table_info(goals)")]
    finally:
        conn.close()
    assert spec.version == SCHEMA_VERSION == 1
    assert set(spec.tables) == set(live)
    for table in sorted(live):
        assert spec.tables[table] == live[table], table
    assert [c.name for c in spec.tables["goals"]] == pragma_goals
    assert spec.primary_key("work_entries") == ("goal_id", "path")
    assert spec.primary_key("file_transaction_steps") == ("transaction_id", "ordinal")
    assert "work_schema_versions" in spec.tables


def test_declared_spec_round_trips_and_detects_a_forged_inventory(tmp_path: Path) -> None:
    spec = declared_spec(tmp_path)
    assert SchemaSpec.from_public(spec.to_public()) == spec
    forged = json.loads(canonical_json(spec.to_public()))
    forged["tables"]["goals"].append({"cid": 99, "name": "sneaky", "type": "TEXT",
                                      "notnull": False, "default": None, "pk": 0})
    with pytest.raises(MigrationError):
        SchemaSpec.from_public(forged)
    assert SchemaSpec.build(version=spec.version,
                            tables=dict(spec.tables)).digest == spec.digest


def test_import_refuses_a_bundle_declaring_a_newer_schema_version(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    newer = rebuild_bundle(
        tmp_path, tmp_path / "bundle.zip",
        mutate_schema=lambda schema: schema.__setitem__("schema_version", SCHEMA_VERSION + 1),
        mutate_manifest=lambda manifest, _m: manifest.__setitem__(
            "schema_version", SCHEMA_VERSION + 1))
    with pytest.raises(SchemaVersionRefusal) as refusal:
        import_bundle(newer, tmp_path / "never.db", dest_roots=dest_roots(tmp_path),
                      scratch_dir=tmp_path)
    assert "newer" in str(refusal.value)
    assert not (tmp_path / "never.db").exists()


def test_import_refuses_an_unsupported_older_schema_version(tmp_path: Path) -> None:
    declared = declared_spec(tmp_path)
    assert hz_schema.SUPPORTED_PRIOR_VERSIONS == frozenset()
    older = SchemaSpec.build(version=0, tables=dict(declared.tables))
    with pytest.raises(SchemaVersionRefusal):
        check_version(declared, older)


def test_source_store_missing_a_required_table_refuses_export(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    assert count_of(source["store"], "file_transaction_checkpoints") == 1
    conn = connect(source["store"])
    conn.execute("DROP TABLE file_transaction_checkpoints")
    conn.commit()
    conn.close()
    with pytest.raises(MissingTableRefusal) as refusal:
        export_source(tmp_path, source, name="cut-export.zip")
    assert "file_transaction_checkpoints" in str(refusal.value)
    assert not (tmp_path / "cut-export.zip").exists()


def test_live_columns_differing_from_the_declared_version_is_a_hard_error(
        tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    conn = connect(source["store"])
    conn.execute("ALTER TABLE goals ADD COLUMN surprise TEXT")
    conn.commit()
    conn.close()
    with pytest.raises(SchemaDriftRefusal) as refusal:
        export_source(tmp_path, source, name="drift.zip")
    assert "surprise" in str(refusal.value)
    assert not (tmp_path / "drift.zip").exists()


def test_bundle_column_drift_against_the_declared_schema_is_a_hard_error(
        tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)

    def rename(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        # Rename in the member too, so the bundle stays internally self-consistent and
        # only the declared-schema gate can catch it.
        rows = [json.loads(line) for line in
                members["tables/goals.jsonl"].decode("utf-8").splitlines()]
        rows = [{"renamed_summary" if key == "summary" else key: value
                 for key, value in entry.items()} for entry in rows]
        lines = sorted(canonical_json(entry) for entry in rows)
        members["tables/goals.jsonl"] = ("\n".join(lines) + "\n").encode("utf-8")
        manifest["tables"]["goals"]["digest"] = canonical_row_digest(lines)
        columns = manifest["tables"]["goals"]["columns"]
        columns[columns.index("summary")] = "renamed_summary"

    tampered = rebuild_bundle(
        tmp_path, tmp_path / "bundle.zip",
        mutate_schema=lambda schema: next(
            entry for entry in schema["tables"]["goals"] if entry["name"] == "summary"
        ).__setitem__("name", "renamed_summary"),
        mutate_manifest=rename)
    with pytest.raises(SchemaDriftRefusal) as refusal:
        import_bundle(tampered, tmp_path / "drift.db", dest_roots=dest_roots(tmp_path),
                      scratch_dir=tmp_path)
    assert "renamed_summary" in str(refusal.value)
    assert not (tmp_path / "drift.db").exists()


def test_bundle_dropping_a_required_table_refuses_import(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    result = export_source(tmp_path, source)
    assert result.counts["file_transaction_checkpoints"] >= 1, (
        "precondition: the control is meaningless if the table is empty")

    def cut(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        members.pop(str(manifest["tables"]["file_transaction_checkpoints"]["member"]))
        del manifest["tables"]["file_transaction_checkpoints"]
        schema = json.loads(members[SCHEMA_MEMBER].decode("utf-8"))
        del schema["tables"]["file_transaction_checkpoints"]
        spec = SchemaSpec.build(version=manifest["schema_version"], tables={
            name: tuple(ColumnInfo.from_public(entry) for entry in columns)
            for name, columns in schema["tables"].items()})
        members[SCHEMA_MEMBER] = (canonical_json(spec.to_public()) + "\n").encode("utf-8")
        manifest["spec_digest"] = spec.digest

    truncated = rebuild_bundle(tmp_path, tmp_path / "bundle.zip", mutate_manifest=cut)
    with pytest.raises(MissingTableRefusal) as refusal:
        import_bundle(truncated, tmp_path / "cut.db", dest_roots=dest_roots(tmp_path),
                      scratch_dir=tmp_path)
    assert "file_transaction_checkpoints" in str(refusal.value)
    assert not (tmp_path / "cut.db").exists()


# -------------------------------------------------------------- requirement 2: export


def test_export_manifest_carries_version_counts_digests_and_utc_timestamp(
        tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    result = export_source(tmp_path, source)
    with zipfile.ZipFile(result.bundle_path) as archive:
        manifest = json.loads(archive.read(MANIFEST_MEMBER).decode("utf-8"))
    assert manifest["schema_version"] == SCHEMA_VERSION
    assert manifest["bundle"] == hz_schema.BUNDLE_KIND
    assert manifest["tables"]["goals"]["count"] == 2
    assert manifest["tables"]["work_entries"]["count"] == 4
    assert manifest["tables"]["file_transaction_checkpoints"]["count"] == 1
    assert sum(entry["count"] for entry in manifest["tables"].values()) == SEEDED_TOTAL
    for table, entry in manifest["tables"].items():
        assert entry["digest"].startswith("sha256:"), table
        assert entry["member"] == f"tables/{table}.jsonl", table
        assert entry["columns"], table
    assert len(manifest["payloads"]) == 5, sorted(manifest["payloads"])
    for payload_id, entry in manifest["payloads"].items():
        assert len(entry["sha256"]) == 64 and entry["bytes"] > 0, payload_id
        assert entry["member"].startswith("files/"), payload_id
    assert parse_iso8601_utc(manifest["created_at"]).utcoffset().total_seconds() == 0
    assert manifest["created_at"].endswith("+00:00")
    assert manifest["member_digests"][SCHEMA_MEMBER]["bytes"] > 0
    assert canonical_digest(
        {key: value for key, value in manifest.items() if key != "signature"}
    ) == manifest["signature"] == result.signature
    assert result.canonical_digest == canonical_digest(hz_export.canonical_view(manifest))


def test_export_table_digest_is_the_canonical_row_digest(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    with zipfile.ZipFile(tmp_path / "bundle.zip") as archive:
        manifest = json.loads(archive.read(MANIFEST_MEMBER).decode("utf-8"))
        for table, entry in manifest["tables"].items():
            lines = archive.read(entry["member"]).decode("utf-8").splitlines()
            assert lines == sorted(lines), table
            assert len(lines) == entry["count"], table
            assert canonical_row_digest(lines) == entry["digest"], table


def test_export_canonical_order_is_identical_on_windows_and_linux(tmp_path: Path) -> None:
    """Same logical rows in either insertion order -> byte-identical members."""
    first, second = tmp_path / "a", tmp_path / "b"
    digests, bodies = [], []
    for index, where in enumerate((first, second)):
        prepared = prepare_bundle(_ordered_store(tmp_path, where, reverse=index == 1),
                                  logical_roots={"hz047": posix(where)},
                                  scratch_dir=tmp_path, created_at=FROZEN)
        digests.append(str(prepared.manifest["tables"]["work_entries"]["digest"]))
        bodies.append(prepared.members["tables/work_entries.jsonl"])
    assert digests[0] == digests[1]
    assert bodies[0] == bodies[1]
    lines = bodies[0].decode("utf-8").splitlines()
    assert len(lines) == 2 and lines == sorted(lines), "precondition: two real rows"
    assert any("ünïcøde ✓" in line for line in lines)


def _ordered_store(tmp_path: Path, root: Path, *, reverse: bool) -> Path:
    store = make_store(tmp_path, f"ordered-{root.name}.db")
    documents = root / "documents"
    alpha = write_file(documents / "alpha.txt", "alpha contents\n")
    zulu = write_file(documents / "zulu.txt", "zulu contents\n")
    rows = [
        row(WORK_COLUMNS, {"goal_id": "g1", "path": posix(alpha), "kind": "file",
                           "status": "read", "bytes": alpha.stat().st_size,
                           "sha256": sha256_hex(alpha.read_bytes()), "excerpt": None,
                           "reason": None, "mtime_ns": 1}),
        row(WORK_COLUMNS, {"goal_id": "g1", "path": posix(zulu), "kind": "file",
                           "status": "read", "bytes": zulu.stat().st_size,
                           "sha256": sha256_hex(zulu.read_bytes()),
                           "excerpt": "ünïcøde ✓", "reason": None, "mtime_ns": 2}),
    ]
    conn = connect(store)
    insert(conn, "goals", [row(GOAL_COLUMNS, {"id": "g1", "objective": "order test",
                                             "root": posix(documents), "kind": "goal",
                                             "state": "complete", "summary": "",
                                             "error": None, "created_at": CREATED,
                                             "updated_at": CREATED})])
    insert(conn, "work_entries", list(reversed(rows)) if reverse else rows)
    conn.commit()
    conn.close()
    return store


def test_export_payload_digests_match_the_referenced_files(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    result = export_source(tmp_path, source)
    with zipfile.ZipFile(result.bundle_path) as archive:
        manifest = json.loads(archive.read(MANIFEST_MEMBER).decode("utf-8"))
        for payload_id, entry in manifest["payloads"].items():
            blob = archive.read(entry["member"])
            assert sha256_hex(blob) == entry["sha256"], payload_id
            assert len(blob) == entry["bytes"], payload_id
    assert set(result.payload_digests) == set(manifest["payloads"])
    assert sha256_hex((source["documents"] / "alpha.txt").read_bytes()) in set(
        result.payload_digests.values())


def test_export_refuses_a_referenced_payload_that_is_missing(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    (source["documents"] / "beta.md").unlink()
    with pytest.raises(PayloadRefusal) as refusal:
        export_source(tmp_path, source, name="no-payload.zip")
    assert "not present" in str(refusal.value)
    assert not (tmp_path / "no-payload.zip").exists()


def test_export_refuses_a_row_whose_declared_digest_disagrees(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    conn = connect(source["store"])
    conn.execute("UPDATE work_entries SET sha256=? WHERE sha256 IS NOT NULL", ("0" * 64,))
    conn.commit()
    conn.close()
    with pytest.raises(PayloadRefusal) as refusal:
        export_source(tmp_path, source, name="lie.zip")
    assert "disagrees" in str(refusal.value)


def test_export_never_includes_secret_material(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    conn = connect(source["store"])
    conn.execute("CREATE TABLE operator_secrets (id TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO operator_secrets(id,value) VALUES(?,?)", ("oauth", SECRET_TOKEN))
    conn.execute("ALTER TABLE goals ADD COLUMN oauth_token TEXT")
    conn.execute("UPDATE goals SET oauth_token=? WHERE id='goal-docs'", (SECRET_TOKEN,))
    conn.commit()
    assert int(conn.execute("SELECT count(*) FROM operator_secrets").fetchone()[0]) == 1
    assert int(conn.execute("SELECT count(*) FROM goals WHERE oauth_token IS NOT NULL"
                            ).fetchone()[0]) == 1
    conn.close()
    result = export_source(tmp_path, source, name="secret.zip")
    rendered = (tmp_path / "secret.zip").read_bytes()
    assert SECRET_TOKEN.encode("utf-8") not in rendered
    with zipfile.ZipFile(tmp_path / "secret.zip") as archive:
        for name in archive.namelist():
            assert SECRET_TOKEN.encode("utf-8") not in archive.read(name), name
        manifest = json.loads(archive.read(MANIFEST_MEMBER).decode("utf-8"))
    assert SECRET_TOKEN not in canonical_json(manifest)
    assert result.redacted["tables"] == ["operator_secrets"]
    assert result.redacted["columns"] == {"goals": ["oauth_token"]}
    assert "operator_secrets" not in result.counts
    assert manifest["redacted"] == {"tables": ["operator_secrets"],
                                    "columns": {"goals": ["oauth_token"]}}


def test_secret_named_digest_columns_stay_migratable(tmp_path: Path) -> None:
    for name in ("oauth_token", "api_key", "secret", "session_password", "credentials"):
        assert hz_schema.is_secret_column(name), name
    for name in ("token_sha256", "request_sha256", "capabilities_json", "root", "state"):
        assert not hz_schema.is_secret_column(name), name
    assert not hz_schema.is_secret_table("authorized_tasks")
    assert not hz_schema.is_secret_table("file_transaction_execution_sessions")
    assert hz_schema.is_secret_table("operator_secrets")
    source = seed_source(tmp_path)
    result = export_source(tmp_path, source, name="digests.zip")
    assert result.counts["file_transaction_execution_sessions"] == 1
    with zipfile.ZipFile(result.bundle_path) as archive:
        rows = [json.loads(line) for line in
                archive.read("tables/file_transaction_execution_sessions.jsonl")
                .decode("utf-8").splitlines()]
    assert rows and rows[0]["token_sha256"] == sha256_hex(b"token")


def test_export_refuses_a_not_null_secret_column(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    conn = connect(source["store"])
    conn.execute("ALTER TABLE goals ADD COLUMN session_password TEXT NOT NULL DEFAULT 'x'")
    conn.commit()
    conn.close()
    with pytest.raises(SecretMaterialRefusal) as refusal:
        export_source(tmp_path, source, name="notnull-secret.zip")
    assert "NOT NULL" in str(refusal.value)


def test_export_refuses_a_forbidden_value_appearing_in_the_bundle(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    conn = connect(source["store"])
    conn.execute("UPDATE goals SET summary=? WHERE id='goal-docs'",
                 (f"read ok, posted token {SECRET_TOKEN} here",))
    conn.commit()
    conn.close()
    with pytest.raises(SecretMaterialRefusal) as refusal:
        export_source(tmp_path, source, name="leak.zip", forbidden_values=(SECRET_TOKEN,))
    assert "deleted rather than shipped" in str(refusal.value)
    assert not (tmp_path / "leak.zip").exists()


def test_export_refuses_a_stored_path_outside_every_declared_root(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    conn = connect(source["store"])
    conn.execute("UPDATE goals SET root=? WHERE id='goal-notes'",
                 (str(OPERATOR_STATE_ROOT / "elsewhere"),))
    conn.commit()
    conn.close()
    with pytest.raises(UnmappedPathRefusal) as refusal:
        export_source(tmp_path, source, name="escape.zip")
    assert "outside every declared source root" in str(refusal.value)


def test_migration_refuses_to_touch_the_operator_state_directory(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    assert OPERATOR_STATE_ROOT.is_dir(), "the inherited state dir must exist to be refused"
    with pytest.raises(MigrationError) as refusal:
        assert_not_operator_state_root(OPERATOR_STATE_ROOT / "work.db")
    assert "operator state directory" in str(refusal.value)
    with pytest.raises(MigrationError):
        export_source(tmp_path, source, name=str(OPERATOR_STATE_ROOT / "bundle.zip"))
    assert not (OPERATOR_STATE_ROOT / "bundle.zip").exists()


# ----------------------------------------------------------------- requirement 3: remap


def test_normalize_and_split_handle_windows_posix_and_unc_forms() -> None:
    assert normalize_root("D:\\projects\\Alpha") == "D:/projects/Alpha"
    assert normalize_root("d:/projects/alpha/") == "D:/projects/alpha"
    assert normalize_root("D:/") == "D:/"
    assert normalize_root("\\\\server\\share\\deep\\") == "//server/share/deep"
    assert normalize_root("/srv/data") == "/srv/data"
    assert normalize_root("/") == "/"
    assert split_absolute("D:\\a\\b.txt") == ("D:/", "a/b.txt")
    assert split_absolute("/srv/a/b.txt") == ("/", "srv/a/b.txt")
    for bad in ("relative/path", "D:/a/../b", "", "/a/../../etc"):
        with pytest.raises(MigrationError):
            normalize_root(bad)


def test_portable_reference_is_canonical_and_rejects_escapes() -> None:
    portable = PortablePath(root_id="hz047", relative_path="documents/alpha.txt")
    assert portable.to_json() == canonical_json(
        {"logical_root_id": "hz047", "relative_path": "documents/alpha.txt",
         "source_form": "absolute"})
    assert PortablePath.from_json(portable.to_json()) == portable
    for bad in ("/absolute", "D:/x", "../out", "a/./b", "a//b", "ntfs:stream"):
        with pytest.raises(MigrationError):
            PortablePath(root_id="hz047", relative_path=bad)


def test_remap_preserves_identity_and_relocates_every_stored_path(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    receipt = import_source(tmp_path)
    assert receipt["state"] == "COMPLETE"
    dest = tmp_path / "imported.db"
    for table, column in (("goals", "id"), ("task_artifacts", "id"),
                          ("task_actions", "action_id"),
                          ("file_transactions", "transaction_id"),
                          ("file_transaction_checkpoints", "checkpoint_id")):
        assert ids_of(source["store"], table, column) == ids_of(dest, table, column), table
    src_root = normalize_separators(posix(source["root"]))
    dst_root = normalize_separators(posix(tmp_path / "destination"))
    conn = connect(dest)
    try:
        roots = [r[0] for r in conn.execute("SELECT root FROM goals ORDER BY id")]
        entries = [r[0] for r in conn.execute("SELECT path FROM work_entries ORDER BY path")]
        artifacts = [r[0] for r in conn.execute("SELECT path FROM task_artifacts ORDER BY id")]
        task = conn.execute("SELECT capabilities_json, phase FROM authorized_tasks").fetchone()
    finally:
        conn.close()
    for value in roots + entries + artifacts:
        assert src_root not in normalize_separators(value), value
    for value in roots + artifacts:
        assert normalize_separators(value).startswith(dst_root), value
    assert [Path(root).name for root in roots] == ["documents", "notes"]
    assert {Path(entry).name for entry in entries if entry != "."} == {
        "alpha.txt", "beta.md", "gamma.txt"}
    assert "." in entries, "a root-relative stored path must keep its form"
    assert json.loads(task["capabilities_json"]) == ["files.open"]
    assert task["phase"] == "queued", "a migrated record is preserved verbatim"
    assert (tmp_path / "destination/documents/alpha.txt").read_bytes() == \
        (source["documents"] / "alpha.txt").read_bytes()
    plan = plan_import(MigrationBundle.read(tmp_path / "bundle.zip"), dest_roots(tmp_path),
                       case_insensitive=False)
    assert unremapped_source_paths(plan) == tuple()


def test_remap_refuses_a_collapsing_map_and_reports_both_ids(tmp_path: Path) -> None:
    """Two source paths that collapse to one destination path raise, naming both."""
    documents = tmp_path / "source" / "documents"
    upper = (documents / "Notes.txt").resolve().as_posix()
    lower = (documents / "notes.txt").resolve().as_posix()
    assert upper != lower, "the two source identities must differ"
    source = seed_source(tmp_path, extra_work_entries=(("goal-docs", upper),
                                                       ("goal-docs", lower)))
    result = export_source(tmp_path, source)
    assert result.counts["work_entries"] == 6, "precondition: both aliases are exported"
    bundle = MigrationBundle.read(tmp_path / "bundle.zip")
    roots = dest_roots(tmp_path)
    with pytest.raises(RootRemapCollisionRefusal) as refusal:
        plan_import(bundle, roots, case_insensitive=True)
    reported = refusal.value.detail["collisions"]
    assert len(reported) == 1, reported
    assert "Notes.txt" in reported[0] and "notes.txt" in reported[0], reported[0]
    assert "goal-docs" in reported[0] and "case-insensitive" in reported[0]
    assert "Notes.txt" in str(refusal.value) and "notes.txt" in str(refusal.value)
    plan = plan_import(bundle, roots, case_insensitive=False)
    landed = [entry["path"] for entry in plan.rows_by_table["work_entries"]]
    aliases = [entry for entry in landed if Path(str(entry)).name.lower() == "notes.txt"]
    assert len(aliases) == 2 and len(set(aliases)) == 2, (
        "a case-exact host keeps both records, as it must")


def test_remap_refuses_two_logical_roots_collapsing_to_one_destination() -> None:
    with pytest.raises(RootRemapCollisionRefusal) as refusal:
        RootMap.build({"r-one": "D:/first", "r-two": "D:/second"},
                      {"r-one": "E:/merged", "r-two": "E:/merged"}, case_insensitive=False)
    assert "r-one" in str(refusal.value) and "r-two" in str(refusal.value)
    assert sorted(refusal.value.detail["identities"]) == ["r-one", "r-two"]


def test_remap_case_policy_is_safe_on_windows_and_exact_on_linux() -> None:
    windows = RootMap.build({"hz047": "D:/data"}, {"hz047": "E:/data"},
                            case_insensitive=True)
    posix_map = RootMap.build({"hz047": "/srv/data"}, {"hz047": "/mnt/data"},
                              case_insensitive=False)
    assert windows.case_insensitive is True and posix_map.case_insensitive is False
    assert fold_path("E:/Data/Notes.txt", case_insensitive=True) == "e:/data/notes.txt"
    assert fold_path("E:/Data/Notes.txt", case_insensitive=False) == "E:/Data/Notes.txt"
    assert posix_map.match_source("/srv/data/Notes.txt").relative_path == "Notes.txt"
    assert posix_map.materialize(PortablePath("hz047", "notes.txt")) == "/mnt/data/notes.txt"
    assert windows.match_source("D:/data/Notes.txt").relative_path == "Notes.txt"
    assert windows.materialize(PortablePath("hz047", "Notes.txt")) == "E:/data/Notes.txt"
    assert join_root("E:/dest", "Notes.txt") == "E:/dest/Notes.txt"
    assert join_root("/", "a/b") == "/a/b"
    assert is_absolute_form("C:\\x") and is_absolute_form("/x") and not is_absolute_form("x")


def test_remap_materializes_windows_and_posix_destinations_from_one_bundle(
        tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    bundle = MigrationBundle.read(tmp_path / "bundle.zip")
    posix_plan = plan_import(bundle, {"hz047": "/srv/herizon/dest"}, case_insensitive=False)
    win_plan = plan_import(bundle, {"hz047": "E:/herizon/dest"}, case_insensitive=True)
    assert [entry["root"] for entry in posix_plan.rows_by_table["goals"]] == [
        "/srv/herizon/dest/documents", "/srv/herizon/dest/notes"]
    assert [entry["root"] for entry in win_plan.rows_by_table["goals"]] == [
        "E:/herizon/dest/documents", "E:/herizon/dest/notes"]
    for plan in (posix_plan, win_plan):
        names = {Path(str(entry["path"])).name
                 for entry in plan.rows_by_table["work_entries"]}
        assert {"alpha.txt", "beta.md", "gamma.txt"} <= names


def test_import_reports_a_source_path_pinned_in_an_undeclared_column(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    anchor = normalize_separators(posix(source["root"]))

    def pin(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in
                members["tables/goals.jsonl"].decode("utf-8").splitlines()]
        for entry in rows:
            if entry["id"] == "goal-docs":
                entry["summary"] = anchor + "/pinned.txt"
        lines = sorted(canonical_json(entry) for entry in rows)
        members["tables/goals.jsonl"] = ("\n".join(lines) + "\n").encode("utf-8")
        manifest["tables"]["goals"]["digest"] = canonical_row_digest(lines)

    rebuilt = rebuild_bundle(tmp_path, tmp_path / "bundle.zip", mutate_manifest=pin)
    plan = plan_import(MigrationBundle.read(rebuilt), dest_roots(tmp_path),
                       case_insensitive=False)
    findings = unremapped_source_paths(plan)
    assert findings and any("goals.summary" in line for line in findings)
    with pytest.raises(UnmappedPathRefusal) as refusal:
        import_bundle(rebuilt, tmp_path / "pinned.db", dest_roots=dest_roots(tmp_path),
                      scratch_dir=tmp_path)
    assert "goals.summary" in str(refusal.value)
    assert not (tmp_path / "pinned.db").exists()


# ------------------------------------------------------------- requirement 4: importer


def test_import_recomputes_counts_and_digests_against_the_bundle(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    result = export_source(tmp_path, source)
    receipt = import_source(tmp_path, dest_db="checked.db")
    assert receipt["counts"] == dict(result.counts)
    assert receipt["table_digests"] == dict(result.table_digests)
    assert receipt["payload_digests"] == dict(result.payload_digests)
    assert receipt["bundle_digest"] == result.signature
    assert receipt["canonical_digest"] == result.canonical_digest
    assert receipt["counts"]["goals"] == 2
    assert sum(receipt["counts"].values()) == SEEDED_TOTAL
    assert receipt["verifier"] == "independent"
    assert receipt["execution_admitted"] is False
    assert receipt["pending_reauthorizations"] == 4
    assert receipt["receipt_digest"].startswith("sha256:")


def test_import_refuses_a_single_flipped_byte_in_the_bundle(tmp_path: Path) -> None:
    """The literal control: change one byte of the archive, assert refusal.

    The zip's own CRC-32 catches this one; the manifest's per-member and per-table
    digests are the next layer and are proved separately below.
    """
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    raw = bytearray((tmp_path / "bundle.zip").read_bytes())
    index = raw.index(b"two files read")
    assert raw[index] != ord("T")
    raw[index] = ord("T")
    (tmp_path / "flipped.zip").write_bytes(bytes(raw))
    with pytest.raises(BundleIntegrityRefusal) as refusal:
        import_source(tmp_path, bundle="flipped.zip", dest="never", dest_db="never.db")
    assert "CRC-32" in str(refusal.value)
    assert not (tmp_path / "never.db").exists()
    assert list((tmp_path / "never").iterdir()) == [], "no destination material at all"


def test_import_refuses_a_changed_member_whose_table_digest_was_not_resynced(
        tmp_path: Path) -> None:
    """A rewritten member that the manifest no longer describes must refuse."""
    source = seed_source(tmp_path)
    export_source(tmp_path, source)

    def edit(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        members["tables/goals.jsonl"] = members["tables/goals.jsonl"].replace(
            b"two files read", b"ONE file read")

    tampered = rebuild_bundle(tmp_path, tmp_path / "bundle.zip", mutate_member=edit)
    with pytest.raises(BundleIntegrityRefusal) as refusal:
        import_source(tmp_path, bundle=tampered.name, dest="never")
    assert "content digest" in str(refusal.value)
    assert not (tmp_path / "never.db").exists()


def test_import_refuses_a_self_consistent_bundle_the_destination_cannot_hold(
        tmp_path: Path) -> None:
    """Verify-then-commit, proved after the insert.

    ``work_entries.bytes`` is an INTEGER column, so a text ``"15"`` satisfies every
    bundle check once its digest is resynced - and then lands as the integer ``15``.
    Only the recount and re-digest taken from the destination itself can catch that, and
    the transaction must leave nothing behind.
    """
    source = seed_source(tmp_path)
    export_source(tmp_path, source)

    def as_text(entry: dict[str, Any]) -> None:
        if entry["bytes"] == 15:
            entry["bytes"] = "15"

    tampered = rebuild_bundle(
        tmp_path, tmp_path / "bundle.zip",
        mutate_member=table_editor("work_entries", as_text, resync_digest=True))
    bundle = MigrationBundle.read(tmp_path / "bundle.zip")
    assert int(bundle.manifest["tables"]["work_entries"]["count"]) >= 2, (
        "precondition: at least one row carries the coerced value")
    with pytest.raises(BundleIntegrityRefusal) as refusal:
        import_source(tmp_path, bundle=tampered.name, dest_db="atomic.db")
    assert "does not reproduce the bundle" in str(refusal.value)
    dest = tmp_path / "atomic.db"
    for table in bundle.tables():
        assert count_of(dest, table) == 0, table
    conn = connect(dest)
    try:
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        components = {r[0] for r in conn.execute(
            "SELECT component FROM work_schema_versions")}
    finally:
        conn.close()
    assert REAUTHORIZATION_TABLE not in names
    assert "hz047" not in components
    assert not is_migration_product(dest)
    assert not (tmp_path / "destination/documents/alpha.txt").exists(), (
        "payload files this import created must be compensated away")


def test_refused_import_leaves_a_pre_existing_destination_untouched(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    dest = tmp_path / "already.db"
    make_store(tmp_path, "already.db")
    conn = connect(dest)
    insert(conn, "goals", [row(GOAL_COLUMNS, {"id": "goal-sentinel",
                                             "objective": "unrelated",
                                             "root": "/sentinel/root", "kind": "goal",
                                             "state": "queued", "summary": "",
                                             "error": None, "created_at": CREATED,
                                             "updated_at": CREATED})])
    conn.commit()
    before = dest.read_bytes()
    conn.close()

    def edit(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        members["tables/task_events.jsonl"] = members[
            "tables/task_events.jsonl"].replace(b"accepted", b"AcceptEd")

    corrupted = rebuild_bundle(tmp_path, tmp_path / "bundle.zip", mutate_member=edit)
    with pytest.raises(BundleIntegrityRefusal):
        import_bundle(corrupted, dest, dest_roots=dest_roots(tmp_path), scratch_dir=tmp_path)
    assert dest.read_bytes() == before
    assert count_of(dest, "goals") == 1
    assert count_of(dest, "task_events") == 0
    assert count_of(dest, "work_entries") == 0


def test_import_refuses_a_destination_holding_different_rows(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    dest = tmp_path / "occupied.db"
    make_store(tmp_path, "occupied.db")
    conn = connect(dest)
    insert(conn, "goals", [row(GOAL_COLUMNS, {"id": "goal-docs", "objective": "different",
                                             "root": "/other/root", "kind": "goal",
                                             "state": "failed",
                                             "summary": "not the bundle", "error": None,
                                             "created_at": CREATED,
                                             "updated_at": CREATED})])
    conn.commit()
    conn.close()
    with pytest.raises(ImportConflictRefusal) as refusal:
        import_bundle(tmp_path / "bundle.zip", dest, dest_roots=dest_roots(tmp_path),
                      scratch_dir=tmp_path)
    assert "goals" in str(refusal.value)
    assert count_of(dest, "goals") == 1
    assert count_of(dest, "work_entries") == 0


def test_import_is_idempotent_on_an_identical_replay(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    first = import_source(tmp_path, dest_db="replay.db")
    second = import_bundle(tmp_path / "bundle.zip", tmp_path / "replay.db",
                           dest_roots=dest_roots(tmp_path), scratch_dir=tmp_path)
    assert second["counts"] == first["counts"]
    assert second["table_digests"] == first["table_digests"]
    assert count_of(tmp_path / "replay.db", "goals") == 2


def test_replay_does_not_demote_a_reauthorized_authority(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    import_source(tmp_path, dest_db="replay2.db")
    reauthorize(tmp_path / "replay2.db", "goal-docs", actor="operator:user")
    import_bundle(tmp_path / "bundle.zip", tmp_path / "replay2.db",
                  dest_roots=dest_roots(tmp_path), scratch_dir=tmp_path)
    assert pending_reauthorizations(tmp_path / "replay2.db") == tuple()
    assert len(ledger_rows(tmp_path / "replay2.db")) == 4


def test_import_refuses_a_destination_root_outside_the_allowed_roots(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    sanctioned = tmp_path / "sanctioned"
    sanctioned.mkdir()
    with pytest.raises(ImportConflictRefusal) as refusal:
        import_source(tmp_path, dest="unlisted", dest_db="unlisted.db",
                      allowed_dest_roots=[posix(sanctioned)])
    assert "outside the allowed destination roots" in str(refusal.value)
    assert not (tmp_path / "unlisted.db").exists()


def test_import_stamps_the_store_as_a_migration_product(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    assert not is_migration_product(source["store"])
    import_source(tmp_path, dest_db="stamped.db")
    dest = tmp_path / "stamped.db"
    components = hz_import.store_components(dest)
    assert components["hz015"] == 1
    assert components["hz047"] == SCHEMA_VERSION
    assert is_migration_product(dest)


def test_reauthorize_ledger_holds_pending_authorities_never_active(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    import_source(tmp_path, dest_db="ledger.db")
    dest = tmp_path / "ledger.db"
    rows = ledger_rows(dest)
    assert len(rows) >= 4, "precondition: authority records were migrated"
    assert {entry["kind"] for entry in rows} == {"authority", "reference", "token", "permit"}
    assert all(entry["state"] == REQUIRES_REAUTHORIZATION for entry in rows)
    assert all(entry["bundle_digest"].startswith("sha256:") for entry in rows)
    assert all(entry["reauthorized_at"] is None for entry in rows)
    assert len(pending_reauthorizations(dest)) == len(rows)
    assert {entry["authority_id"] for entry in rows} == {"goal-docs"}
    conn = connect(dest)
    try:
        ddl = str(conn.execute("SELECT sql FROM sqlite_master WHERE name=?",
                               (REAUTHORIZATION_TABLE,)).fetchone()[0])
        assert "requires_reauthorization" in ddl and "reauthorized" in ddl
        assert "'active'" not in ddl
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                f"INSERT INTO {REAUTHORIZATION_TABLE}"
                "(kind,record_id,authority_id,state,bundle_digest,created_at)"
                " VALUES('authority','x','y','active','sha256:z',1)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                f"INSERT INTO {REAUTHORIZATION_TABLE}"
                "(kind,record_id,authority_id,state,bundle_digest,created_at)"
                " VALUES('bogus','x','y','reauthorized','sha256:z',1)")
    finally:
        conn.close()


def test_a_step_allowed_before_migration_is_refused_after_it(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    import_source(tmp_path, dest_db="gate.db")
    src_target = posix(source["documents"] / "alpha.txt")
    dst_target = posix(tmp_path / "destination" / "documents" / "alpha.txt")
    assert ReauthorizationGate(source["store"]).admit("goal-docs", step_for(src_target)) is None
    fault = ReauthorizationGate(tmp_path / "gate.db").admit("goal-docs", step_for(dst_target))
    assert fault is not None
    assert fault.state is AvailabilityState.DENIED
    assert fault.allowed is False
    assert fault.state.value in NON_SUCCESS_STATES
    assert fault.code == "HZ_MIGRATION_REAUTHORIZATION_REQUIRED"
    assert fault.owner == "OPERATOR"
    assert fault.next_action == "authority.reauthorize"
    assert "goal-docs" in fault.reason
    assert not fault.safe_to_retry
    assert len(fault.evidence_refs) >= 1


def test_refusal_lifts_only_for_the_reauthorized_authority_and_store(tmp_path: Path) -> None:
    """Reachability: the identical code succeeds once reauthorization is recorded."""
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    import_source(tmp_path, dest_db="reach.db")
    import_bundle(tmp_path / "bundle.zip", tmp_path / "other.db",
                  dest_roots=dest_roots(tmp_path, "destination2"), scratch_dir=tmp_path)
    gate = ReauthorizationGate(tmp_path / "reach.db")
    step = step_for(posix(tmp_path / "destination/documents/alpha.txt"))
    assert gate.admit("goal-docs", step) is not None
    changed = reauthorize(tmp_path / "reach.db", "goal-docs", actor="operator:user",
                          reason="HZ-047 reconfirm", at="2026-09-24T12:00:00+00:00")
    assert changed == 4
    assert gate.admit("goal-docs", step) is None
    assert pending_reauthorizations(tmp_path / "reach.db") == tuple()
    rows = ledger_rows(tmp_path / "reach.db")
    assert all("operator:user" in str(entry["reauthorized_by"]) for entry in rows)
    assert all(float(entry["reauthorized_at"]) > 0 for entry in rows)
    other_step = step_for(posix(tmp_path / "destination2/documents/alpha.txt"))
    assert ReauthorizationGate(tmp_path / "other.db").admit("goal-docs", other_step) is not None
    assert reauthorize(tmp_path / "other.db", "goal-docs", actor="operator:user") == 4
    with pytest.raises(MigrationError):
        reauthorize(tmp_path / "reach.db", "goal-docs", actor="operator:user")
    with pytest.raises(MigrationError):
        reauthorize(source["store"], "goal-docs", actor="operator:user")
    with pytest.raises(MigrationError):
        reauthorize(tmp_path / "reach.db", "goal-docs", actor="   ")


def test_reauthorize_refuses_an_unknown_authority_id(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    import_source(tmp_path, dest_db="unknown.db")
    with pytest.raises(MigrationError) as refusal:
        reauthorize(tmp_path / "unknown.db", "goal-never-migrated", actor="operator:user")
    assert "nothing was reauthorized" in str(refusal.value)
    assert len(pending_reauthorizations(tmp_path / "unknown.db")) == 4


def test_gate_still_enforces_capability_and_root_scope_after_reauthorize(
        tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    export_source(tmp_path, source)
    import_source(tmp_path, dest_db="scope.db")
    reauthorize(tmp_path / "scope.db", "goal-docs", actor="operator:user")
    gate = ReauthorizationGate(tmp_path / "scope.db")
    inside = posix(tmp_path / "destination/documents/alpha.txt")
    assert gate.admit("goal-docs", step_for(inside)) is None
    ungranted = gate.admit("goal-docs", step_for(inside, capability="files.delete"))
    assert ungranted is not None
    assert ungranted.code == "HZ_AUTHORITY_CAPABILITY_NOT_GRANTED"
    outside = gate.admit("goal-docs", step_for("//elsewhere-host/other.txt"))
    assert outside is not None
    assert outside.code == "HZ_AUTHORITY_TARGET_OUT_OF_SCOPE"
    with pytest.raises(MigrationError):
        gate.admit("goal-missing", step_for(inside))


def test_gate_refuses_a_hand_stamped_store_with_no_ledger(tmp_path: Path) -> None:
    """Fail closed: a store claiming to be migrated with no ledger is not trusted."""
    source = seed_source(tmp_path)
    conn = connect(source["store"])
    conn.execute("INSERT INTO work_schema_versions(component,version,updated_at)"
                 " VALUES('hz047',1,?)", (CREATED,))
    conn.commit()
    conn.close()
    assert is_migration_product(source["store"])
    fault = ReauthorizationGate(source["store"]).admit(
        "goal-docs", step_for(posix(source["documents"] / "alpha.txt")))
    assert fault is not None
    assert fault.code == "HZ_MIGRATION_REAUTHORIZATION_REQUIRED"


# ------------------------------------------------------- requirement 5: round trip


def test_round_trip_reexports_the_same_canonical_manifest_and_ids(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    outward = export_source(tmp_path, source)
    import_source(tmp_path, dest_db="roundtrip.db")
    back = export_bundle(tmp_path / "roundtrip.db", tmp_path / "roundtrip.zip",
                         logical_roots=dest_roots(tmp_path), scratch_dir=tmp_path,
                         created_at="2026-09-25T00:00:00+00:00")
    first = MigrationBundle.read(tmp_path / "bundle.zip")
    second = MigrationBundle.read(tmp_path / "roundtrip.zip")
    assert back.canonical_digest == outward.canonical_digest
    assert canonical_json(first.canonical_manifest()) == canonical_json(
        second.canonical_manifest())
    for table in first.tables():
        assert first.manifest["tables"][table]["digest"] == \
            second.manifest["tables"][table]["digest"], table
        assert first.manifest["tables"][table]["count"] == \
            second.manifest["tables"][table]["count"], table
    with zipfile.ZipFile(tmp_path / "bundle.zip") as a, zipfile.ZipFile(
            tmp_path / "roundtrip.zip") as b:
        assert sorted(a.namelist()) == sorted(b.namelist())
        for name in a.namelist():
            if name.startswith("tables/") or name.startswith("files/"):
                assert a.read(name) == b.read(name), name
        host_one = json.loads(a.read(MANIFEST_MEMBER).decode("utf-8"))
        host_two = json.loads(b.read(MANIFEST_MEMBER).decode("utf-8"))
    assert host_one["created_at"] != host_two["created_at"]
    assert host_one["logical_roots"] != host_two["logical_roots"]
    assert host_one["signature"] != host_two["signature"]
    assert hz_export.canonical_view(host_one) == hz_export.canonical_view(host_two)
    for table, column in (("goals", "id"), ("task_artifacts", "id"),
                          ("file_transactions", "transaction_id"),
                          ("file_transaction_checkpoints", "checkpoint_id"),
                          ("task_actions", "action_id")):
        assert ids_of(source["store"], table, column) == ids_of(
            tmp_path / "roundtrip.db", table, column), table
    assert {key: value["sha256"] for key, value in first.payload_descriptors().items()} == \
        {key: value["sha256"] for key, value in second.payload_descriptors().items()}


def test_precondition_row_counts_are_all_at_least_one(tmp_path: Path) -> None:
    """Its own named check: every control below is meaningless on an empty table."""
    source = seed_source(tmp_path)
    result = export_source(tmp_path, source, name="precondition.zip")
    counts = {table: int(result.counts[table]) for table in result.counts}
    assert len(counts) == 23, sorted(counts)
    for table, expected in SEEDED.items():
        assert counts[table] == expected >= 1, (
            f"{table} must hold {expected} row(s) or the controls over it prove nothing")
    assert sum(counts.values()) == SEEDED_TOTAL >= 20
    assert len(result.payload_digests) >= 1
    assert result.redacted == {"tables": [], "columns": {}}


def test_skipped_table_control_does_not_yield_a_pass(tmp_path: Path) -> None:
    source = seed_source(tmp_path)
    result = export_source(tmp_path, source, name="skip.zip")
    assert result.counts["file_transaction_steps"] >= 1, (
        "precondition: a skipped fixture with zero rows would hide the failure")
    assert "file_transaction_steps" in result.table_digests
    conn = connect(source["store"])
    conn.execute("DELETE FROM file_transaction_steps")
    conn.commit()
    conn.close()
    with pytest.raises(MigrationError):
        export_source(tmp_path, source, name="skip2.zip")


# ------------------------------------------------------------ requirement 6: WSL proof

WSL_SKIP_REASON = ("wsl.exe is not available on this host; HZ-047 cross-platform proof "
                   "NOT_CHECKED")
WSL_DISTRO = "Ubuntu-24.04"
WSL_DISTRO_SKIP_REASON = (
    f"wsl.exe is present but {WSL_DISTRO} is not registered; HZ-047 cross-platform proof "
    "NOT_CHECKED")

WSL_DRIVER = '''"""Runs inside WSL: import one bundle, re-export it, report the digests."""
import json
import os
import sys
from pathlib import Path

request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, request["repo"])

from li.migration.export import export_bundle                 # noqa: E402
from li.migration.importer import (                           # noqa: E402
    MigrationBundle,
    import_bundle,
    pending_reauthorizations,
)

receipt = import_bundle(
    request["bundle"],
    request["dest_db"],
    dest_roots=request["dest_roots"],
    scratch_dir=request["scratch"],
    case_insensitive=False,
)
outward = export_bundle(
    request["dest_db"],
    request["second_bundle"],
    logical_roots=request["dest_roots"],
    scratch_dir=request["scratch"],
    created_at="2026-09-24T00:00:00+00:00",
)
first = MigrationBundle.read(request["bundle"])
payload = {
    "python": sys.version.split()[0],
    "platform": sys.platform,
    "os_name": os.name,
    "receipt_state": receipt["state"],
    "first_canonical_digest": first.canonical_digest,
    "second_canonical_digest": outward.canonical_digest,
    "counts": dict(outward.counts),
    "table_digests": dict(outward.table_digests),
    "payload_digests": dict(outward.payload_digests),
    "pending": len(pending_reauthorizations(request["dest_db"])),
}
Path(request["response"]).write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
print("HZ047_WSL_OK " + payload["second_canonical_digest"])
'''


def to_wsl_path(win: Path) -> str:
    text = str(win).replace("\\", "/")
    # Shape, not host: a translatable path must carry a Windows drive letter.  Asking
    # ``os.name`` here would make the guard depend on where the test runs rather than on
    # whether the value it was handed is a Windows path at all, and on a Linux host it
    # would produce "/mnt//tmp/…" — a path that exists nowhere.
    if len(text) < 3 or text[1] != ":":
        raise AssertionError(f"to_wsl_path needs a Windows drive path, got {win!r}")
    return f"/mnt/{text[0].lower()}{text[2:]}"


def wsl_distro_names(wsl: str) -> list[str]:
    """``wsl.exe -l -q`` answers in UTF-16LE on a ANSI-codepage console."""
    probe = subprocess.run([wsl, "-l", "-q"], capture_output=True, timeout=180)
    raw = probe.stdout or b""
    text = (raw.decode("utf-16-le", "ignore") if b"\x00" in raw
            else raw.decode("utf-8", "ignore"))
    return [line.strip().strip('"') for line in text.splitlines() if line.strip()]


def test_wsl_roundtrip_when_available(tmp_path: Path) -> None:
    """Same bundle, two operating systems: digests must agree exactly.

    The arm needs a *Windows* host driving WSL. Running it from inside Linux would make
    the second "operating system" a nested Windows tool, which certifies nothing, so it
    skips with that stated instead of passing vacuously.
    """
    if os.name != "nt":
        pytest.skip(
            "the cross-OS arm requires a Windows host running wsl.exe; this run is "
            "already on Linux, so there is no second operating system to compare"
        )
    wsl = shutil.which("wsl.exe") or shutil.which("wsl")
    if not wsl:
        pytest.skip(WSL_SKIP_REASON)
    if WSL_DISTRO not in wsl_distro_names(wsl):
        pytest.skip(WSL_DISTRO_SKIP_REASON)

    source = seed_source(tmp_path)
    outward = export_source(tmp_path, source)
    work = tmp_path / "wsl"
    work.mkdir()
    (work / "wsl-destination").mkdir()
    script = work / "hz047_wsl_driver.py"
    script.write_text(WSL_DRIVER, encoding="utf-8", newline="\n")
    request_path = work / "request.json"
    request_path.write_text(json.dumps({
        "repo": to_wsl_path(REPO_ROOT),
        "bundle": to_wsl_path(tmp_path / "bundle.zip"),
        "dest_db": to_wsl_path(work / "wsl-imported.db"),
        "second_bundle": to_wsl_path(work / "wsl-reexport.zip"),
        "scratch": to_wsl_path(work),
        "dest_roots": {"hz047": to_wsl_path(work / "wsl-destination")},
        "response": to_wsl_path(work / "response.json")}), encoding="utf-8")
    run = subprocess.run(
        [wsl, "-d", WSL_DISTRO, "--", "python3", "-B", to_wsl_path(script),
         to_wsl_path(request_path)],
        capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, (
        f"WSL round trip failed rc={run.returncode}\nstdout:\n{run.stdout}\n"
        f"stderr:\n{run.stderr}")
    response = json.loads((work / "response.json").read_text(encoding="utf-8"))
    assert response["os_name"] == "posix"
    major, minor = (int(part) for part in response["python"].split(".")[:2])
    assert (major, minor) >= (3, 10), (
        f"this lane must run on 3.10 and 3.12; the Linux leg reported {response['python']}")
    assert response["receipt_state"] == "COMPLETE"
    assert response["pending"] >= 4
    print(f"HZ047-WSL python={response['python']} platform={response['platform']} "
          f"digest={response['second_canonical_digest']}")
    assert response["first_canonical_digest"] == outward.canonical_digest
    assert response["second_canonical_digest"] == outward.canonical_digest
    assert response["table_digests"] == dict(outward.table_digests)
    assert response["counts"] == dict(outward.counts)
    assert response["payload_digests"] == dict(outward.payload_digests)

    windows_roots = dest_roots(tmp_path, "windows-destination")
    import_bundle(tmp_path / "bundle.zip", tmp_path / "windows-imported.db",
                  dest_roots=windows_roots, scratch_dir=tmp_path)
    windows = export_bundle(tmp_path / "windows-imported.db",
                            tmp_path / "windows-reexport.zip", logical_roots=windows_roots,
                            scratch_dir=tmp_path, created_at="2026-09-24T00:00:00+00:00")
    assert windows.canonical_digest == outward.canonical_digest
    wsl_bundle = MigrationBundle.read(work / "wsl-reexport.zip")
    windows_bundle = MigrationBundle.read(tmp_path / "windows-reexport.zip")
    assert canonical_json(wsl_bundle.canonical_manifest()) == canonical_json(
        windows_bundle.canonical_manifest())
    for table, column in (("goals", "id"), ("file_transactions", "transaction_id"),
                          ("task_artifacts", "id")):
        assert ids_of(work / "wsl-imported.db", table, column) == ids_of(
            tmp_path / "windows-imported.db", table, column), table
