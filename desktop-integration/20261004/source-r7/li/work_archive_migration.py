"""Read-only export of a closed WorkStore into the inert archive namespace."""
from __future__ import annotations
import ast
import hashlib
import json
import re
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from li.work_archive import write_archive
from li.work_archive_bundle import ARCHIVE_TABLES, archive_receipt, build_ledger_entry, build_work_archive_version1

FROZEN_23_TABLES = ARCHIVE_TABLES
_ROOT = Path(__file__).resolve().parents[1]
FROZEN_INVENTORY_PATH = _ROOT / "li" / "work_archive_schema.json"

def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
def _sha(value: bytes | str) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()

def _ddl_blocks() -> list[str]:
    tree = ast.parse((_ROOT / "li" / "work_store.py").read_text(encoding="utf-8"))
    blocks = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "CREATE TABLE" in n.value.upper()]
    if not blocks:
        raise ValueError("WorkStore DDL unavailable")
    return blocks

def _build_schema_in_memory() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("CREATE TABLE work_schema_versions(component TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL)")
    for ddl in _ddl_blocks():
        c.executescript(ddl)
    tree = ast.parse((_ROOT / "li" / "work_store.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "CREATE UNIQUE INDEX" in node.value.upper():
            c.executescript(node.value)
    return c

def _inventory() -> dict:
    return json.loads(FROZEN_INVENTORY_PATH.read_text(encoding="utf-8"))

def _schema_signature(c: sqlite3.Connection, table: str) -> tuple:
    return tuple(tuple(r[:6]) for r in c.execute(f"PRAGMA table_info({table})"))

def _sql_signature(c: sqlite3.Connection, kind: str) -> set[tuple[str, ...]]:
    # Normalize SQL tokens, never the contents of quoted literals/identifiers.
    # CHECK(state='executing') and CHECK(state='EXECUTING') are not equivalent.
    token = re.compile(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\[(?:[^\]])*\]|`(?:``|[^`])*`|[A-Za-z_][A-Za-z_0-9]*|[^\s]")
    return {tuple(t if t[0] in "'\"[`" else t.lower() for t in token.findall(r[0] or ''))
            for r in c.execute("SELECT sql FROM sqlite_master WHERE type=? AND sql IS NOT NULL", (kind,))}

def _validate_schema(source: sqlite3.Connection) -> None:
    inv = _inventory()["tables"]
    derived = _build_schema_in_memory()
    try:
        names = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if names != set(inv) | {"work_schema_versions"}:
            raise ValueError("source schema does not exactly match frozen table inventory")
        for table, spec in inv.items():
            expected = tuple(tuple(x) for x in spec["columns"])
            actual = _schema_signature(source, table)
            if actual != expected:
                raise ValueError(f"source schema mismatch: {table}")
            if _schema_signature(derived, table) != expected:
                raise ValueError(f"WorkStore DDL mismatch: {table}")
            fks = {tuple(x) for x in source.execute(f"PRAGMA foreign_key_list({table})")}
            wanted = {tuple(x) for x in spec["foreign_keys"]}
            if fks != wanted:
                raise ValueError(f"source foreign keys mismatch: {table}")
        # Compare the complete native DDL/index surface against an AST-built schema.
        # This includes CHECK expressions and non-unique indexes, not only columns.
        if _sql_signature(source, "table") != _sql_signature(derived, "table"):
            raise ValueError("source table DDL/check semantics mismatch")
        if _sql_signature(source, "index") != _sql_signature(derived, "index"):
            raise ValueError("source index semantics mismatch")
    finally:
        derived.close()

def _ro(path: Path) -> sqlite3.Connection:
    p = path.resolve()
    for suffix in ("-wal", "-journal", "-shm"):
        sidecar = Path(str(p) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError(f"source database has a nonquiescent {suffix[1:]} file")
    c = sqlite3.connect(p.as_uri() + "?mode=ro&immutable=1", uri=True)
    c.row_factory = sqlite3.Row
    return c

def _all_rows(c: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    return [dict(r) for r in c.execute(f"SELECT * FROM {table}").fetchall()]

def _validate_relationships(all_rows: Mapping[str, list[dict[str, Any]]]) -> None:
    """Validate the complete source graph before selection can hide bad descendants."""
    goals = {r["id"] for r in all_rows["goals"]}
    tasks = {r["goal_id"] for r in all_rows["authorized_tasks"]}
    actions = {r["action_id"]: r["task_id"] for r in all_rows["task_actions"]}
    txs = {r["transaction_id"]: r["task_id"] for r in all_rows["file_transactions"]}
    recs = {r["recovery_id"]: (r["task_id"], r["transaction_id"]) for r in all_rows["file_transaction_recoveries"]}
    if any(r["goal_id"] not in goals for r in all_rows["work_entries"]):
        raise ValueError("work_entries.goal_id does not resolve")
    if any(r["goal_id"] not in goals for r in all_rows["authorized_tasks"]):
        raise ValueError("authorized_tasks.goal_id does not resolve")
    for table, rows in all_rows.items():
        for r in rows:
            if "task_id" in r and r["task_id"] not in tasks:
                raise ValueError(f"{table}.task_id does not resolve")
    for r in all_rows["task_action_events"]:
        if actions.get(r["action_id"]) != r["task_id"]: raise ValueError("action parent mismatch")
    for table in ("file_transaction_events", "file_transaction_steps", "file_transaction_execution_sessions",
                  "file_transaction_step_permits", "file_transaction_undo_sessions", "file_transaction_undo_steps",
                  "file_transaction_undo_step_permits", "file_transaction_checkpoints"):
        for r in all_rows[table]:
            if txs.get(r["transaction_id"]) != r["task_id"]: raise ValueError(f"{table} parent mismatch")
    for table in ("file_transaction_recovery_steps", "file_transaction_recovery_sessions"):
        for r in all_rows[table]:
            if recs.get(r["recovery_id"]) != (r["task_id"], r["transaction_id"]): raise ValueError(f"{table} parent mismatch")
    for table, parent in (("file_transaction_step_permits", "file_transaction_steps"),
                          ("file_transaction_undo_step_permits", "file_transaction_undo_steps"),
                          ("file_transaction_recovery_step_permits", "file_transaction_recovery_steps")):
        key_name = "recovery_id" if table.startswith("file_transaction_recovery") else "transaction_id"
        keys = {(r[key_name], r["ordinal"]) for r in all_rows[parent]}
        for r in all_rows[table]:
            key = (r[key_name], r["ordinal"])
            if key not in keys: raise ValueError(f"{table} composite parent mismatch")
    for table in ("file_transaction_steps", "file_transaction_undo_steps", "file_transaction_step_permits",
                  "file_transaction_undo_step_permits", "file_transaction_recovery_steps",
                  "file_transaction_recovery_step_permits"):
        if any(type(r["ordinal"]) is not int or not 0 <= r["ordinal"] < 16 for r in all_rows[table]):
            raise ValueError(f"{table} ordinal outside native range")

def _select(c: sqlite3.Connection, goal_ids: set[str]) -> dict[str, list[dict[str, Any]]]:
    all_rows = {t: _all_rows(c, t) for t in ARCHIVE_TABLES}
    tasks = {r["goal_id"] for r in all_rows["authorized_tasks"] if r["goal_id"] in goal_ids}
    txs = {r["transaction_id"] for r in all_rows["file_transactions"] if r["task_id"] in tasks}
    recs = {r["recovery_id"] for r in all_rows["file_transaction_recoveries"] if r["task_id"] in tasks and r["transaction_id"] in txs}
    out: dict[str, list[dict[str, Any]]] = {}
    for table, rows in all_rows.items():
        chosen = []
        for r in rows:
            keep = (table == "goals" and r.get("id") in goal_ids) or (table == "work_entries" and r.get("goal_id") in goal_ids) or (table == "authorized_tasks" and r.get("goal_id") in tasks) or (table == "authorized_task_roots" and r.get("task_id") in tasks) or (table in {"task_events", "task_attempts", "task_artifacts", "task_checks", "task_actions", "task_action_events"} and r.get("task_id") in tasks) or (table == "file_transactions" and r.get("transaction_id") in txs) or (table.startswith("file_transaction_") and table not in {"file_transactions", "file_transaction_recoveries"} and ((r.get("task_id") in tasks) or (r.get("transaction_id") in txs) or (r.get("recovery_id") in recs))) or (table == "file_transaction_recoveries" and r.get("recovery_id") in recs)
            if keep:
                chosen.append(r)
        out[table] = chosen
    return out

def _roots(logical_roots: Mapping[str, str] | None) -> dict[str, Path]:
    if logical_roots is None:
        return {}
    if not isinstance(logical_roots, Mapping) or not logical_roots:
        raise ValueError("logical_roots must map logical IDs to source roots")
    result = {}
    for logical, source in logical_roots.items():
        if type(logical) is not str or not logical or type(source) is not str or not source:
            raise ValueError("invalid logical root mapping")
        result[logical] = Path(source).resolve()
    return result

def _portable_path(raw: str, roots: Mapping[str, Path], field: str, logical_hint: str | None = None) -> tuple[str, dict]:
    if type(raw) is not str or not raw:
        raise ValueError(f"{field} must be a path")
    candidate = Path(raw)
    if candidate.is_absolute() or (len(raw) > 2 and raw[1] == ":"):
        try:
            resolved = candidate.resolve()
            logical, base = max(((k, p) for k, p in roots.items() if resolved == p or p in resolved.parents), key=lambda x: len(str(x[1])))
            rel = "." if resolved == base else resolved.relative_to(base).as_posix()
            ref = {"logical_root_id": logical, "relative_path": rel, "source_form": "absolute"}
        except (ValueError, OSError):
            raise ValueError(f"unmapped logical root at {field}")
    else:
        if not roots or raw.startswith(("/", "\\")) or ".." in Path(raw).parts:
            raise ValueError(f"unmapped or unsafe relative path at {field}")
        logical = logical_hint
        if logical is None or logical not in roots:
            raise ValueError(f"relative path has no resolved goal root at {field}")
        ref = {"logical_root_id": logical, "relative_path": Path(raw).as_posix(), "source_form": "relative"}
    return _canonical(ref), {"sha256": _sha(raw), "source_form": "absolute" if ref["source_form"] == "absolute" else "relative"}

def _transform_paths(records: dict[str, list[dict]], roots: Mapping[str, Path], ledger: list[dict]) -> None:
    goal_logical: dict[str, str] = {}
    for row in records["goals"]:
        raw = row["root"]
        resolved = Path(raw).resolve()
        matches = [(k, p) for k, p in roots.items() if resolved == p or p in resolved.parents]
        if not matches: raise ValueError("goal root is outside logical roots")
        goal_logical[row["id"]] = max(matches, key=lambda x: len(str(x[1])))[0]
    for table, field in (("goals", "root"), ("work_entries", "path"), ("task_artifacts", "path")):
        for row in records[table]:
            old = row[field]
            gid = row.get("goal_id")
            if gid is None and row.get("task_id") is not None:
                gid = next((t["goal_id"] for t in records["authorized_tasks"]
                            if t.get("task_id", t["goal_id"]) == row["task_id"]), None)
            new, source = _portable_path(old, roots, f"{table}.{field}", goal_logical.get(gid))
            if new != old:
                key = tuple(str(row.get(k, "")) for k in ("id", "goal_id", "task_id", "path") if k in row)
                ledger.append(build_ledger_entry(key, f"{table}.{field}", source, new, "host path mapped to logical root"))
                row[field] = new

def _validate_payloads(records: Mapping[str, list[dict]]) -> None:
    from li.capabilities.action_contracts import parse_action_request
    from li.capabilities.file_transaction_contracts import parse_file_transaction_request, parse_file_undo_request
    for table, rows in records.items():
        for row in rows:
            for field, value in row.items():
                if field.endswith("_json") and value is not None:
                    try:
                        parsed = json.loads(value)
                    except (TypeError, json.JSONDecodeError) as exc:
                        raise ValueError(f"invalid JSON at {table}.{field}") from exc
                    if not isinstance(parsed, (dict, list)):
                        raise ValueError(f"structured JSON must be object/list at {table}.{field}")
                    if isinstance(parsed, dict) and "schema_version" in parsed and not isinstance(parsed["schema_version"], str):
                        raise ValueError(f"invalid schema_version at {table}.{field}")
                    sha_field = field[:-5] + "_sha256"
                    if sha_field in row and row[sha_field] is not None and _sha(value) != row[sha_field]:
                        raise ValueError(f"JSON digest mismatch at {table}.{field}")
                    try:
                        if field == "request_json" and table in {"authorized_tasks", "task_actions"}:
                            parse_action_request(parsed)
                        elif field == "request_json" and table == "file_transactions":
                            parse_file_transaction_request(parsed)
                        elif field == "undo_request_json" and table == "file_transactions":
                            parse_file_undo_request(parsed)
                    except Exception as exc:
                        raise ValueError(f"native contract rejected at {table}.{field}: {exc}") from exc

def _validate_rows(records: Mapping[str, list[dict]]) -> None:
    inventory = _inventory()["tables"]
    for table, rows in records.items():
        fields = {column[1] for column in inventory[table]["columns"]}
        for row in rows:
            if set(row) != fields:
                raise ValueError(f"unknown or missing column at {table}")
            try:
                _canonical(row)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"non-canonical value at {table}") from exc

def _evidence(records: Mapping[str, list[dict]], root: Path | None) -> tuple[dict, dict]:
    from li.capabilities.file_transaction_contracts import parse_file_transaction_request
    tx_requests = {r["transaction_id"]: parse_file_transaction_request(json.loads(r["request_json"]))
                   for r in records["file_transactions"]}
    result: dict[str, dict] = {}; hashes: dict[str, str] = {}
    material = []
    for row in records["file_transaction_checkpoints"]:
        expected_id = "checkpoint:" + _sha(f"{row['transaction_id']}:{row['role']}")[:32]
        expected_ref = _sha(row["transaction_id"])[:32] + "/" + _sha(expected_id) + ".bin"
        if row["checkpoint_id"] != expected_id or row["storage_ref"] != expected_ref:
            raise ValueError("checkpoint identity/storage_ref is not native-derived")
        try:
            metadata = json.loads(row["metadata_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid checkpoint metadata JSON") from exc
        if _canonical(metadata) != row["metadata_json"] or _sha(row["metadata_json"]) != row["metadata_sha256"]:
            raise ValueError("checkpoint metadata canonical hash mismatch")
        if not isinstance(metadata, dict) or set(metadata) != {"schema_version", "transaction_id", "task_id", "request_digest", "step_ordinal", "role", "root_id", "document_ref", "file", "storage_sha256"}:
            raise ValueError("checkpoint metadata contract fields mismatch")
        request = tx_requests[row["transaction_id"]]
        expected = request.source.precondition.to_public_dict()
        if (metadata["transaction_id"] != row["transaction_id"] or metadata["task_id"] != row["task_id"]
                or metadata["request_digest"] != request.digest or metadata["step_ordinal"] != row["step_ordinal"]
                or metadata["role"] != row["role"] or metadata["root_id"] != request.source.root_id
                or metadata["document_ref"] != request.source.document_ref or metadata["file"] != expected
                or metadata["storage_sha256"] != expected["sha256"]):
            raise ValueError("checkpoint metadata does not bind native transaction preimage")
        material.append((row["checkpoint_id"], expected_ref, "checkpoint", metadata["file"]["sha256"], metadata["file"]["bytes"]))
    for row in records["task_artifacts"]:
        material.append((f"artifact:{row['id']}", row["path"], "artifact", row.get("sha256"), row.get("bytes")))
    if material and root is None:
        raise ValueError("evidence_root required for declared material")
    if root is None:
        return result, hashes
    base = root.resolve()
    for item in material:
        eid, ref, kind, *expected = item
        if not isinstance(ref, str) or ref.startswith("vault:") or Path(ref).is_absolute() or ".." in Path(ref).parts:
            raise ValueError(f"unsafe evidence reference: {eid}")
        path = base / ref
        try:
            path = path.resolve()
            if base not in path.parents or not path.is_file():
                raise ValueError
            blob = path.read_bytes()
        except (OSError, ValueError) as exc:
            raise ValueError(f"missing {kind} evidence bytes: {eid}") from exc
        sha = _sha(blob)
        if sha != expected[0] or len(blob) != expected[1]:
            raise ValueError(f"artifact evidence hash/size mismatch: {eid}")
        result[eid] = {"kind": kind, "sha256": sha, "size_bytes": len(blob), "blob": blob}; hashes[eid] = sha
    return result, hashes

def export_work_archive(source: Path | str, goal_ids: list[str], archive_path: Path | str, *, evidence_root: Path | str | None = None, logical_roots: Mapping[str, str] | None = None, selected_project_ids: set[str] | None = None, selected_conversation_ids: set[str] | None = None) -> dict:
    if not goal_ids or any(type(g) is not str or not g for g in goal_ids):
        raise ValueError("goal_ids required")
    src = Path(source).resolve(); before = _sha(src.read_bytes())
    c = _ro(src)
    try:
        _validate_schema(c)
        marker = c.execute("SELECT version FROM work_schema_versions WHERE component='hz015'").fetchone()
        if marker is None or marker[0] != 1:
            raise ValueError("source missing hz015=1 marker")
        all_rows = {t: _all_rows(c, t) for t in ARCHIVE_TABLES}
        if list(c.execute("PRAGMA foreign_key_check").fetchall()):
            raise ValueError("source foreign-key integrity failure")
        _validate_relationships(all_rows)
        records = _select(c, set(goal_ids))
        if len(records["goals"]) != len(goal_ids):
            raise ValueError("selected goal missing")
        tasks = {r["goal_id"] for r in records["authorized_tasks"]}
        _validate_rows(records)
        for row in records["authorized_tasks"]:
            if selected_project_ids is None or row["project_id"] not in selected_project_ids:
                raise ValueError("authorized task project is outside linked native selection")
            if row["conversation_id"] is not None and (selected_conversation_ids is None or row["conversation_id"] not in selected_conversation_ids):
                raise ValueError("authorized task conversation is outside linked native selection")
        _validate_payloads(records)
        # Evidence is resolved against the untouched native paths and metadata.
        evidence, hashes = _evidence(records, None if evidence_root is None else Path(evidence_root))
        ledger: list[dict] = []
        _transform_paths(records, _roots(logical_roots), ledger)
        # Foreign keys and all cross-parent/composite invariants are checked against selected closure.
        lookup = {t: {tuple(r.get(k) for k in ("id", "action_id", "transaction_id", "recovery_id", "goal_id")) for r in rows} for t, rows in records.items()}
        for table in ("file_transaction_steps", "file_transaction_undo_steps", "file_transaction_recovery_steps"):
            for row in records[table]:
                if type(row["ordinal"]) is not int or not 0 <= row["ordinal"] < 16: raise ValueError(f"invalid ordinal at {table}")
        for row in records["file_transaction_step_permits"] + records["file_transaction_undo_step_permits"]:
            if type(row["ordinal"]) is not int or not 0 <= row["ordinal"] < 16: raise ValueError("invalid permit ordinal")
        for row in records["file_transaction_recovery_step_permits"]:
            if type(row["ordinal"]) is not int or not 0 <= row["ordinal"] < 16: raise ValueError("invalid recovery permit ordinal")
        if any(r.get("task_id") not in tasks for t, rows in records.items() if t not in {"goals", "work_entries"} for r in rows if "task_id" in r):
            raise ValueError("cross-parent task_id mismatch")
        action_tasks = {r["action_id"]: r["task_id"] for r in records["task_actions"]}
        tx_tasks = {r["transaction_id"]: r["task_id"] for r in records["file_transactions"]}
        rec_tasks = {r["recovery_id"]: r["task_id"] for r in records["file_transaction_recoveries"]}
        rec_txs = {r["recovery_id"]: r["transaction_id"] for r in records["file_transaction_recoveries"]}
        for row in records["task_action_events"]:
            if action_tasks.get(row["action_id"]) != row["task_id"]: raise ValueError("action event parent task_id mismatch")
        for table in ("file_transaction_events", "file_transaction_steps", "file_transaction_execution_sessions", "file_transaction_step_permits", "file_transaction_undo_sessions", "file_transaction_undo_steps", "file_transaction_undo_step_permits", "file_transaction_checkpoints"):
            for row in records[table]:
                if tx_tasks.get(row["transaction_id"]) != row["task_id"]: raise ValueError(f"{table} parent task_id mismatch")
        for table in ("file_transaction_recovery_steps", "file_transaction_recovery_sessions"):
            for row in records[table]:
                if rec_tasks.get(row["recovery_id"]) != row["task_id"] or rec_txs.get(row["recovery_id"]) != row["transaction_id"]: raise ValueError(f"{table} parent mismatch")
        for row in records["file_transaction_recovery_step_permits"]:
            if not any(s["recovery_id"] == row["recovery_id"] and s["ordinal"] == row["ordinal"] for s in records["file_transaction_recovery_steps"]): raise ValueError("recovery permit composite parent mismatch")
        for table, parent in (("file_transaction_step_permits", "file_transaction_steps"), ("file_transaction_undo_step_permits", "file_transaction_undo_steps")):
            for row in records[table]:
                if not any(s["transaction_id"] == row["transaction_id"] and s["ordinal"] == row["ordinal"] for s in records[parent]): raise ValueError(f"{table} composite parent mismatch")
        snap = {"source_sha256": before}
        bundle = build_work_archive_version1(selected_goal_ids=list(goal_ids), records=records, evidence=evidence, ledger=ledger, source_snapshot=snap)
        write_archive(archive_path, {**bundle, "evidence": {k: {**v, "blob": v["blob"]} for k, v in evidence.items()}})
        after = _sha(src.read_bytes())
        if after != before: raise ValueError("source changed during export")
        return archive_receipt("COMPLETE", bundle["digest"], {t: len(records[t]) for t in ARCHIVE_TABLES}, hashes, True)
    finally:
        c.close()
