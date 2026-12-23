"""Strict, inert work-history archive envelope (work_archive/v1)."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

WORK_ARCHIVE_VERSION = "work_archive/v1"
ARCHIVE_TABLES = (
    "authorized_task_roots", "authorized_tasks", "file_transaction_checkpoints",
    "file_transaction_events", "file_transaction_execution_sessions",
    "file_transaction_recoveries", "file_transaction_recovery_sessions",
    "file_transaction_recovery_step_permits", "file_transaction_recovery_steps",
    "file_transaction_step_permits", "file_transaction_steps",
    "file_transaction_undo_sessions", "file_transaction_undo_step_permits",
    "file_transaction_undo_steps", "file_transactions", "goals",
    "task_action_events", "task_actions", "task_artifacts", "task_attempts",
    "task_checks", "task_events", "work_entries",
)
_CANON = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

WORK_ARCHIVE_SCHEMA_SHA256 = "ab5ee24845cc138de5f717fc8c446978865774c3c246cccba6895c9c21dd24f3"
_SCHEMA_PATH = Path(__file__).with_name("work_archive_schema.json")


def load_frozen_archive_schema(path: Path = _SCHEMA_PATH) -> tuple[bytes, dict]:
    """Load the exact version1 schema asset; never substitute a guessed schema."""
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 131072:
            raise ValueError("Frozen work archive schema asset is missing or unsafe")
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError("Frozen work archive schema asset is unavailable; installation is incomplete") from exc
    if hashlib.sha256(raw).hexdigest() != WORK_ARCHIVE_SCHEMA_SHA256:
        raise ValueError("Frozen work archive schema asset digest mismatch")
    schema = json.loads(raw)
    if schema.get("table_count") != 23 or set(schema.get("tables", {})) != set(ARCHIVE_TABLES):
        raise ValueError("Frozen work archive schema table inventory mismatch")
    return raw, schema


_SCHEMA_BYTES, _SCHEMA = load_frozen_archive_schema()
_COLUMNS = {name: tuple(c[1] for c in spec["columns"])
            for name, spec in _SCHEMA["tables"].items()}
_PRIMARY_KEYS = {
    "goals": ("id",), "work_entries": ("goal_id", "path"),
    "authorized_tasks": ("goal_id",), "authorized_task_roots": ("task_id", "root_id"),
    "task_events": ("id",), "task_attempts": ("task_id", "attempt"), "task_artifacts": ("id",),
    "task_checks": ("id",), "task_actions": ("action_id",), "task_action_events": ("id",),
    "file_transactions": ("transaction_id",), "file_transaction_events": ("id",),
    "file_transaction_steps": ("transaction_id", "ordinal"),
    "file_transaction_execution_sessions": ("transaction_id",),
    "file_transaction_step_permits": ("transaction_id", "ordinal"),
    "file_transaction_undo_sessions": ("transaction_id",),
    "file_transaction_undo_steps": ("transaction_id", "ordinal"),
    "file_transaction_undo_step_permits": ("transaction_id", "ordinal"),
    "file_transaction_checkpoints": ("checkpoint_id",), "file_transaction_recoveries": ("recovery_id",),
    "file_transaction_recovery_steps": ("recovery_id", "ordinal"),
    "file_transaction_recovery_sessions": ("recovery_id",),
    "file_transaction_recovery_step_permits": ("recovery_id", "ordinal"),
}
_INTEGER_COLUMNS = {name: {c[1] for c in spec["columns"] if spec["columns"][c[0]][2].upper().startswith("INTEGER")}
                    for name, spec in _SCHEMA["tables"].items()}

def digest(value: Any) -> str:
    return hashlib.sha256(_CANON(value).encode("utf-8")).hexdigest()

def build_ledger_entry(record_key: tuple[str, ...], field_path: str, source_value: Any,
                       target_value: Any, reason: str) -> dict[str, Any]:
    return {"record_key": list(record_key), "field_path": field_path,
            "source_value": source_value, "target_value": target_value, "reason": reason}

def _record_digest(records: Mapping[str, list[dict]]) -> str:
    return digest({t: [digest(row) for row in sorted(rows, key=lambda r: _CANON(r))]
                   for t, rows in sorted(records.items())})

def _evidence_digest(evidence: Mapping[str, dict]) -> str:
    return digest(sorted((k, v["sha256"], v["size_bytes"]) for k, v in evidence.items()))

def build_work_archive_version1(*, selected_goal_ids: list[str], records: Mapping[str, list[dict]],
                                evidence: Mapping[str, dict], ledger: list[dict],
                                source_snapshot: dict, archive_meta: dict | None = None) -> dict:
    if not selected_goal_ids or any(type(g) is not str or not g for g in selected_goal_ids):
        raise ValueError("selected_goal_ids must contain non-empty strings")
    if set(records) != set(ARCHIVE_TABLES):
        raise ValueError("archive must contain exactly the frozen 23 tables")
    if len(set(selected_goal_ids)) != len(selected_goal_ids):
        raise ValueError("duplicate selected goal")
    for table, rows in records.items():
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError(f"invalid records for {table}")
        if table not in _COLUMNS or any(tuple(r) != _COLUMNS[table] for r in rows):
            raise ValueError(f"record columns do not match frozen schema: {table}")
        keys = set()
        for row in rows:
            for column in _INTEGER_COLUMNS[table]:
                if row[column] is not None and type(row[column]) is not int:
                    raise ValueError(f"typed INTEGER column is not int: {table}.{column}")
            key = tuple(row[k] for k in _PRIMARY_KEYS[table])
            if any(v is None for v in key) or key in keys:
                raise ValueError(f"invalid/duplicate typed primary key: {table}")
            keys.add(key)
    ev_meta: dict[str, dict] = {}
    for eid, ev in evidence.items():
        if not isinstance(eid, str) or not isinstance(ev, dict) or set(ev) not in ({"kind", "sha256", "size_bytes"}, {"kind", "sha256", "size_bytes", "blob"}):
            raise ValueError("invalid evidence metadata")
        if type(ev["size_bytes"]) is not int or ev["size_bytes"] < 0 or type(ev["sha256"]) is not str or len(ev["sha256"]) != 64:
            raise ValueError("invalid evidence metadata")
        ev_meta[eid] = {k: v for k, v in ev.items() if k != "blob"}
    meta = {"hz015_version": 1, "selected_goal_ids": list(selected_goal_ids),
            "table_counts": {t: len(records[t]) for t in ARCHIVE_TABLES},
            "source_sha256": source_snapshot.get("source_sha256"),
            "authority_flags": {"execution_admitted": False, "target_verified": False},
            **(archive_meta or {})}
    env = {"work_archive_version": WORK_ARCHIVE_VERSION,
           "selected_goal_ids": list(selected_goal_ids),
           "records": {t: list(records[t]) for t in ARCHIVE_TABLES},
           "evidence": ev_meta, "ledger": list(ledger), "archive_meta": meta}
    env["manifest"] = {"record_digest": _record_digest(env["records"]),
                        "evidence_digest": _evidence_digest(ev_meta),
                        "ledger_digest": digest(env["ledger"])}
    env["digest"] = digest({k: env[k] for k in ("work_archive_version", "selected_goal_ids", "manifest", "archive_meta")})
    validate_work_archive_version1(env)
    return env

def validate_work_archive_version1(bundle: Mapping[str, Any]) -> None:
    required = {"work_archive_version", "selected_goal_ids", "records", "evidence", "ledger", "archive_meta", "manifest", "digest"}
    if not isinstance(bundle, Mapping) or set(bundle) != required:
        raise ValueError("invalid archive envelope fields")
    if bundle["work_archive_version"] != WORK_ARCHIVE_VERSION:
        raise ValueError("unknown work_archive_version")
    goals = bundle["selected_goal_ids"]
    if not isinstance(goals, list) or not goals or any(type(g) is not str or not g for g in goals) or len(set(goals)) != len(goals):
        raise ValueError("invalid selected_goal_ids")
    records = bundle["records"]
    if not isinstance(records, Mapping) or set(records) != set(ARCHIVE_TABLES):
        raise ValueError("archive records do not match frozen 23-table schema")
    if not isinstance(bundle["evidence"], Mapping) or not isinstance(bundle["ledger"], list):
        raise ValueError("invalid archive material")
    for eid, ev in bundle["evidence"].items():
        if not isinstance(eid, str) or not isinstance(ev, Mapping) or set(ev) != {"kind", "sha256", "size_bytes"}:
            raise ValueError("invalid evidence metadata")
        if type(ev["size_bytes"]) is not int or ev["size_bytes"] < 0:
            raise ValueError("invalid evidence size")
    if not isinstance(bundle["archive_meta"], Mapping):
        raise ValueError("invalid archive_meta")
    flags = bundle["archive_meta"].get("authority_flags")
    if (not isinstance(flags, Mapping) or set(flags) != {"execution_admitted", "target_verified"}
            or any(type(flags[k]) is not bool or flags[k] is not False for k in flags)):
        raise ValueError("archive authority flags must be false")
    if bundle["archive_meta"].get("table_counts") != {t: len(records[t]) for t in ARCHIVE_TABLES}:
        raise ValueError("archive table counts mismatch")
    man = bundle["manifest"]
    if not isinstance(man, Mapping) or set(man) != {"record_digest", "evidence_digest", "ledger_digest"}:
        raise ValueError("invalid archive manifest")
    expected = (_record_digest(records), _evidence_digest(bundle["evidence"]), digest(bundle["ledger"]))
    if tuple(man.get(k) for k in ("record_digest", "evidence_digest", "ledger_digest")) != expected:
        raise ValueError("manifest digest mismatch")
    top = digest({k: bundle[k] for k in ("work_archive_version", "selected_goal_ids", "manifest", "archive_meta")})
    if bundle["digest"] != top:
        raise ValueError("archive digest mismatch")

def archive_receipt(state: str, archive_digest: str, counts: dict, evidence_hashes: dict,
                    source_unchanged: bool, incomplete: list[str] | None = None) -> dict:
    return {"state": state, "archive_digest": archive_digest, "counts": counts,
            "evidence_hashes": evidence_hashes, "source_unchanged": source_unchanged,
            "incomplete": list(incomplete or [])}
