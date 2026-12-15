"""Durable Local Intelligence objectives and read-only scan frontier."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import sqlite3
import stat
import time
import uuid

from li.capabilities.action_contracts import (
    ActionRequest,
    parse_action_receipt,
    parse_action_request,
)
from li.capabilities.file_transaction_contracts import (
    FileTransactionRequest,
    FileUndoRequest,
    parse_file_transaction_receipt,
    parse_file_transaction_observation,
    parse_file_transaction_request,
    parse_file_transaction_step_receipt,
    parse_file_undo_receipt,
    parse_file_undo_request,
    parse_file_undo_step_receipt,
)
from li.capabilities.file_recovery_contracts import (
    file_recovery_record_digest,
    parse_file_recovery_receipt,
    parse_file_recovery_step_receipt,
)


_TASK_CAPABILITIES = {"discover", "read", "write", "test", "retrieve", "factory"}
_TASK_PHASES = {
    "queued", "preparing", "routed", "executing", "operator_required", "verifying",
    "paused", "cancel_requested", "completed", "partial", "failed", "cancelled",
}
_INTERRUPTED_TASK_PHASES = {"preparing", "routed", "executing", "verifying", "cancel_requested"}
_REQUEST_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_ACTION_TERMINAL_STATES = {"observed", "already_present", "failed", "uncertain", "cancelled"}


_MOVE_APPLY_PLANS = {
    "atomic": (
        "validate_source", "checkpoint_source", "rename_source", "verify_postimage",
    ),
    "saga": (
        "validate_source", "checkpoint_source", "copy_stage",
        "publish_destination", "remove_source", "verify_postimage",
    ),
}

_REPLACE_MOVE_APPLY_PLANS = {
    "atomic": (
        "validate_source", "checkpoint_source", "validate_destination",
        "checkpoint_destination", "park_destination", "rename_source",
        "verify_postimage",
    ),
    "saga": (
        "validate_source", "checkpoint_source", "copy_stage",
        "validate_destination", "checkpoint_destination", "park_destination",
        "publish_destination", "remove_source", "verify_postimage",
    ),
}


def _move_mode_from_step_kinds(kinds: tuple[str, ...]) -> str:
    for plans in (_MOVE_APPLY_PLANS, _REPLACE_MOVE_APPLY_PLANS):
        for mode, plan in plans.items():
            if kinds == plan:
                return mode
    raise ValueError("Durable move steps do not identify an exact execution mode")


def _file_transaction_step_plans(
    request: FileTransactionRequest,
) -> tuple[tuple[str, ...], ...]:
    if request.operation == "edit":
        return ((
            "validate_source", "checkpoint_source", "stage_edit",
            "park_source", "publish_edit", "remove_edit_backup",
            "verify_postimage",
        ),)
    if request.operation == "move":
        if request.destination is None:
            return ()
        return tuple((
            _MOVE_APPLY_PLANS if request.destination.policy == "refuse"
            else _REPLACE_MOVE_APPLY_PLANS
        ).values())
    if request.operation == "copy":
        kinds = ["validate_source", "copy_stage"]
    else:
        kinds = ["validate_source", "checkpoint_source"]
    if request.destination is not None and request.destination.policy == "replace":
        kinds.extend((
            "validate_destination", "checkpoint_destination", "park_destination",
        ))
    if request.operation == "copy":
        kinds.append("publish_destination")
    else:
        kinds.append("rename_source")
    kinds.append("verify_postimage")
    return (tuple(kinds),)


def explicit_root(value: str) -> Path:
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError("Choose an explicit absolute project or drive directory")
    match = re.fullmatch(r"([A-Za-z]):[\\/](.*)", value)
    path = Path("/mnt") / match[1].lower() / match[2].replace("\\", "/") if os.name != "nt" and match else Path(value)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Scan root must be an existing absolute directory")
    for part in (path, *path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Scan root cannot traverse a link or reparse point")
    return path.resolve()


class WorkStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        # Reject inert migration archives before mkdir/connect/schema writes.
        if self.path.is_file():
            with self.path.open('rb') as header_file:
                header = header_file.read(100)
            if header[:16] == b'SQLite format 3\x00' and int.from_bytes(header[68:72], 'big') == 0x485a4152:
                raise ValueError('Historical work archive cannot be opened as active WorkStore')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS work_schema_versions (
                   component TEXT PRIMARY KEY, version INTEGER NOT NULL,
                   updated_at REAL NOT NULL)"""
            )
            declared_version = db.execute(
                "SELECT version FROM work_schema_versions WHERE component='hz015'"
            ).fetchone()
            if declared_version is not None and declared_version["version"] != 1:
                raise RuntimeError("Unsupported HZ015 work-store schema version")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS goals (
                    id TEXT PRIMARY KEY, objective TEXT NOT NULL, root TEXT NOT NULL,
                    kind TEXT NOT NULL, state TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
                    error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS work_entries (
                    goal_id TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', bytes INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT, excerpt TEXT, reason TEXT, mtime_ns INTEGER,
                    PRIMARY KEY(goal_id, path));
                CREATE INDEX IF NOT EXISTS work_frontier ON work_entries(goal_id,status);

                CREATE TABLE IF NOT EXISTS authorized_tasks (
                    goal_id TEXT PRIMARY KEY REFERENCES goals(id),
                    request_key TEXT, request_json TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                    project_id TEXT NOT NULL, conversation_id TEXT, route_hint TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL, expected_artifacts_json TEXT NOT NULL,
                    checks_json TEXT NOT NULL, phase TEXT NOT NULL DEFAULT 'queued',
                    reconcile_required INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS authorized_tasks_request_key
                    ON authorized_tasks(request_key) WHERE request_key IS NOT NULL;

                CREATE TABLE IF NOT EXISTS authorized_task_roots (
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    root_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(task_id,root_id));
                INSERT OR IGNORE INTO authorized_task_roots(task_id,root_id,created_at)
                    SELECT goal_id,project_id,created_at FROM authorized_tasks;

                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    phase TEXT NOT NULL, message TEXT NOT NULL, details_json TEXT NOT NULL,
                    created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS task_events_task ON task_events(task_id,id);

                CREATE TABLE IF NOT EXISTS task_attempts (
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id), attempt INTEGER NOT NULL,
                    route TEXT NOT NULL, provider TEXT NOT NULL, model TEXT, access_mode TEXT NOT NULL,
                    state TEXT NOT NULL, evidence_json TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(task_id,attempt));

                CREATE TABLE IF NOT EXISTS task_artifacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    path TEXT NOT NULL, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL, status TEXT NOT NULL,
                    created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS task_artifacts_task ON task_artifacts(task_id,id);

                CREATE TABLE IF NOT EXISTS task_checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    kind TEXT NOT NULL, outcome TEXT NOT NULL, exit_code INTEGER, output TEXT NOT NULL,
                    created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS task_checks_task ON task_checks(task_id,id);

                CREATE TABLE IF NOT EXISTS task_actions (
                    action_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    request_key TEXT NOT NULL UNIQUE,
                    capability_id TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'prepared','executing','observed','already_present',
                        'failed','uncertain','cancelled')),
                    receipt_json TEXT,
                    receipt_sha256 TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS task_actions_task
                    ON task_actions(task_id,created_at,action_id);

                CREATE TABLE IF NOT EXISTS task_action_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action_id TEXT NOT NULL REFERENCES task_actions(action_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    previous_state TEXT,
                    state TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS task_action_events_action
                    ON task_action_events(action_id,id);

                CREATE TABLE IF NOT EXISTS file_transactions (
                    transaction_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    request_key TEXT NOT NULL UNIQUE,
                    request_json TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'prepared','executing','applied','failed','uncertain','cancelled',
                        'undo_prepared','undoing','undone','undo_conflict')),
                    result_json TEXT,
                    result_sha256 TEXT,
                    undo_id TEXT,
                    undo_request_key TEXT,
                    undo_request_json TEXT,
                    undo_request_sha256 TEXT,
                    undo_receipt_json TEXT,
                    undo_receipt_sha256 TEXT,
                    undo_created_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS file_transactions_task
                    ON file_transactions(task_id,created_at,transaction_id);

                CREATE TABLE IF NOT EXISTS file_transaction_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    previous_state TEXT,
                    state TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    created_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS file_transaction_events_transaction
                    ON file_transaction_events(transaction_id,id);

                CREATE TABLE IF NOT EXISTS file_transaction_steps (
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    ordinal INTEGER NOT NULL CHECK(ordinal >= 0 AND ordinal < 16),
                    kind TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'planned','ready','running','applied','failed','uncertain','rolled_back')),
                    intent_json TEXT NOT NULL,
                    intent_sha256 TEXT NOT NULL,
                    receipt_json TEXT,
                    receipt_sha256 TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(transaction_id,ordinal));
                CREATE INDEX IF NOT EXISTS file_transaction_steps_task
                    ON file_transaction_steps(task_id,transaction_id,ordinal);

                CREATE TABLE IF NOT EXISTS file_transaction_execution_sessions (
                    transaction_id TEXT PRIMARY KEY REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    token_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('active','revoked','completed')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL);

                CREATE TABLE IF NOT EXISTS file_transaction_step_permits (
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    ordinal INTEGER NOT NULL,
                    token_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('issued','consumed','revoked')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(transaction_id,ordinal),
                    FOREIGN KEY(transaction_id,ordinal)
                        REFERENCES file_transaction_steps(transaction_id,ordinal));

                CREATE TABLE IF NOT EXISTS file_transaction_undo_sessions (
                    transaction_id TEXT PRIMARY KEY REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    token_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('active','revoked','completed')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL);

                CREATE TABLE IF NOT EXISTS file_transaction_undo_steps (
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    ordinal INTEGER NOT NULL CHECK(ordinal >= 0 AND ordinal < 16),
                    kind TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'planned','ready','running','applied','failed','uncertain')),
                    receipt_json TEXT,
                    receipt_sha256 TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(transaction_id,ordinal));

                CREATE TABLE IF NOT EXISTS file_transaction_undo_step_permits (
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    ordinal INTEGER NOT NULL,
                    token_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('issued','consumed','revoked')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(transaction_id,ordinal),
                    FOREIGN KEY(transaction_id,ordinal)
                        REFERENCES file_transaction_undo_steps(transaction_id,ordinal));

                CREATE TABLE IF NOT EXISTS file_transaction_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    step_ordinal INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('verified','consumed','conflict')),
                    metadata_json TEXT NOT NULL,
                    metadata_sha256 TEXT NOT NULL,
                    storage_ref TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(transaction_id,role));
                CREATE INDEX IF NOT EXISTS file_transaction_checkpoints_transaction
                    ON file_transaction_checkpoints(task_id,transaction_id,created_at);

                CREATE TABLE IF NOT EXISTS file_transaction_recoveries (
                    recovery_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    request_key TEXT NOT NULL UNIQUE,
                    proposal_json TEXT NOT NULL,
                    proposal_sha256 TEXT NOT NULL,
                    anchor_digest TEXT NOT NULL,
                    recovery_json TEXT NOT NULL,
                    recovery_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'prepared','recovering','recovered','uncertain','conflict')),
                    receipt_json TEXT,
                    receipt_sha256 TEXT,
                    execution_expires_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(transaction_id,anchor_digest));
                CREATE INDEX IF NOT EXISTS file_transaction_recoveries_task
                    ON file_transaction_recoveries(task_id,transaction_id,created_at);

                CREATE TABLE IF NOT EXISTS file_transaction_recovery_steps (
                    recovery_id TEXT NOT NULL REFERENCES file_transaction_recoveries(recovery_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    ordinal INTEGER NOT NULL CHECK(ordinal >= 0 AND ordinal < 16),
                    kind TEXT NOT NULL,
                    step_json TEXT NOT NULL,
                    step_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'planned','ready','running','applied','uncertain')),
                    receipt_json TEXT,
                    receipt_sha256 TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(recovery_id,ordinal));

                CREATE TABLE IF NOT EXISTS file_transaction_recovery_sessions (
                    recovery_id TEXT PRIMARY KEY REFERENCES file_transaction_recoveries(recovery_id),
                    task_id TEXT NOT NULL REFERENCES authorized_tasks(goal_id),
                    transaction_id TEXT NOT NULL REFERENCES file_transactions(transaction_id),
                    token_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('active','revoked','completed')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL);

                CREATE TABLE IF NOT EXISTS file_transaction_recovery_step_permits (
                    recovery_id TEXT NOT NULL REFERENCES file_transaction_recoveries(recovery_id),
                    ordinal INTEGER NOT NULL,
                    token_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('issued','consumed','revoked')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(recovery_id,ordinal),
                    FOREIGN KEY(recovery_id,ordinal)
                        REFERENCES file_transaction_recovery_steps(recovery_id,ordinal));
            """)
            for name, declaration in (
                ("undo_id", "TEXT"),
                ("undo_request_key", "TEXT"),
                ("undo_request_json", "TEXT"),
                ("undo_request_sha256", "TEXT"),
                ("undo_receipt_json", "TEXT"),
                ("undo_receipt_sha256", "TEXT"),
                ("undo_created_at", "REAL"),
            ):
                self._ensure_column(db, "file_transactions", name, declaration)
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS file_transactions_undo_id
                   ON file_transactions(undo_id) WHERE undo_id IS NOT NULL"""
            )
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS file_transactions_undo_request_key
                   ON file_transactions(undo_request_key)
                   WHERE undo_request_key IS NOT NULL"""
            )
            self._validate_hz015_schema(db)
            db.execute(
                """INSERT OR IGNORE INTO work_schema_versions(component,version,updated_at)
                   VALUES('hz015',1,?)""",
                (time.time(),),
            )

    @staticmethod
    def _ensure_column(
        db: sqlite3.Connection, table: str, name: str, declaration: str
    ) -> None:
        columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        if name not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

    @staticmethod
    def _validate_hz015_schema(db: sqlite3.Connection) -> None:
        expected_columns = {
            "file_transactions": {
                "transaction_id", "task_id", "request_key", "request_json",
                "request_sha256", "state", "result_json", "result_sha256",
                "undo_id", "undo_request_key", "undo_request_json",
                "undo_request_sha256", "undo_receipt_json",
                "undo_receipt_sha256", "undo_created_at", "created_at", "updated_at",
            },
            "file_transaction_steps": {
                "transaction_id", "task_id", "ordinal", "kind", "state",
                "intent_json", "intent_sha256", "receipt_json", "receipt_sha256",
                "created_at", "updated_at",
            },
            "file_transaction_undo_steps": {
                "transaction_id", "task_id", "ordinal", "kind", "state",
                "receipt_json", "receipt_sha256", "created_at", "updated_at",
            },
            "file_transaction_checkpoints": {
                "checkpoint_id", "transaction_id", "task_id", "step_ordinal",
                "role", "state", "metadata_json", "metadata_sha256",
                "storage_ref", "created_at",
            },
        }
        for table, expected in expected_columns.items():
            actual = {
                row["name"] for row in db.execute(f"PRAGMA table_info({table})")
            }
            if not expected.issubset(actual):
                raise RuntimeError(f"HZ015 work-store table {table} requires migration")
        invalid_undo = db.execute(
            """SELECT 1 FROM file_transactions WHERE
               ((undo_id IS NOT NULL OR undo_request_key IS NOT NULL
                 OR undo_request_json IS NOT NULL OR undo_request_sha256 IS NOT NULL
                 OR undo_created_at IS NOT NULL)
                AND NOT (undo_id IS NOT NULL AND undo_request_key IS NOT NULL
                 AND undo_request_json IS NOT NULL AND undo_request_sha256 IS NOT NULL
                 AND undo_created_at IS NOT NULL))
               OR ((undo_receipt_json IS NULL) != (undo_receipt_sha256 IS NULL))
               OR (undo_receipt_json IS NOT NULL AND undo_request_json IS NULL)
               LIMIT 1"""
        ).fetchone()
        if invalid_undo is not None:
            raise RuntimeError(
                "HZ015 work-store contains a partial undo tuple; migration is required"
            )

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def state(self, job_id: str) -> str:
        with self.connect() as db:
            self._reject_authorized_task(db, job_id)
            row = db.execute("SELECT state FROM goals WHERE id=?", (job_id,)).fetchone()
            if row is None: raise KeyError("Unknown goal")
            return row[0]

    def create(self, objective: str, root: str, kind: str = "goal") -> dict:
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 12000:
            raise ValueError("Goal objective must contain 1-12000 characters")
        if kind not in {"scan", "goal"}:
            raise ValueError("Work kind must be scan or goal")
        resolved = explicit_root(root)
        job_id, now = str(uuid.uuid4()), time.time()
        with self.connect() as db:
            db.execute("INSERT INTO goals(id,objective,root,kind,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                       (job_id, objective.strip(), str(resolved), kind, "queued", now, now))
            db.execute("INSERT INTO work_entries(goal_id,path,kind) VALUES(?,?,?)", (job_id, ".", "directory"))
        return self.get(job_id)

    def get(self, job_id: str, *, include_progress: bool = True) -> dict:
        with self.connect() as db:
            self._reject_authorized_task(db, job_id)
            row = db.execute("SELECT * FROM goals WHERE id=?", (job_id,)).fetchone()
            if row is None: raise KeyError("Unknown goal")
            result = dict(row)
            if not include_progress:
                return result
            counts = db.execute("""SELECT
                COALESCE(SUM(kind='file'),0) AS files_seen,
                COALESCE(SUM(status='read'),0) AS files_read,
                COALESCE(SUM(kind='directory' AND status='enumerated'),0) AS directories,
                COALESCE(SUM(bytes),0) AS bytes,
                COALESCE(SUM(status='skipped'),0) AS skipped,
                COALESCE(SUM(status='unreadable'),0) AS unreadable,
                COALESCE(SUM(status='pending'),0) AS pending
                FROM work_entries WHERE goal_id=?""", (job_id,)).fetchone()
            result["progress"] = dict(counts)
            return result

    def list(self) -> list[dict]:
        with self.connect() as db:
            ids = [row[0] for row in db.execute("""SELECT id FROM goals
                                                   WHERE NOT EXISTS (SELECT 1 FROM authorized_tasks WHERE goal_id=goals.id)
                                                   ORDER BY created_at DESC""")]
        return [self.get(job_id) for job_id in ids]

    def transition(self, job_id: str, state: str, *, summary: str | None = None, error: str | None = None):
        if state not in {"queued", "running", "paused", "completed", "cancelled", "failed"}:
            raise ValueError("Unknown goal state")
        with self.connect() as db:
            self._reject_authorized_task(db, job_id)
            row = db.execute("SELECT state,summary FROM goals WHERE id=?", (job_id,)).fetchone()
            if row is None: raise KeyError("Unknown goal")
            if row["state"] in {"completed", "cancelled"} and state != row["state"]:
                raise ValueError("Completed or cancelled work cannot be resumed; create a new goal")
            db.execute("UPDATE goals SET state=?,summary=?,error=?,updated_at=? WHERE id=?",
                       (state, row["summary"] if summary is None else summary, error, time.time(), job_id))
        return self.get(job_id)

    def recover(self):
        # Only the single gateway owner calls recovery on startup.
        with self.connect() as db:
            now = time.time()
            db.execute("""UPDATE goals SET state='paused',summary='Interrupted by restart; resume to continue saved work',updated_at=?
                          WHERE state IN ('running','queued')
                            AND NOT EXISTS (SELECT 1 FROM authorized_tasks WHERE goal_id=goals.id)""", (now,))
            db.execute("""UPDATE goals SET state='paused',updated_at=? WHERE id IN
                          (SELECT goal_id FROM authorized_tasks WHERE phase IN (?,?,?,?,?))""",
                       (now, *_INTERRUPTED_TASK_PHASES))
            db.execute("""UPDATE authorized_tasks SET phase='paused',reconcile_required=1,updated_at=?
                          WHERE phase IN (?,?,?,?,?)""", (now, *_INTERRUPTED_TASK_PHASES))
            executing = list(db.execute(
                "SELECT action_id,task_id FROM task_actions WHERE state='executing' ORDER BY created_at"
            ))
            recovery_payload = {
                "error_code": "PROCESS_RESTART_DURING_EXECUTION",
                "verification": "UNCERTAIN",
            }
            recovery_json = self._json_value(recovery_payload, "Action recovery event")
            recovery_sha256 = hashlib.sha256(recovery_json.encode("utf-8")).hexdigest()
            for row in executing:
                db.execute(
                    """UPDATE task_actions SET state='uncertain',updated_at=?
                       WHERE action_id=? AND state='executing'""",
                    (now, row["action_id"]),
                )
                db.execute(
                    """INSERT INTO task_action_events(
                       action_id,task_id,previous_state,state,kind,payload_json,payload_sha256,created_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        row["action_id"], row["task_id"], "executing", "uncertain", "recovered",
                        recovery_json, recovery_sha256, now,
                    ),
                )
                db.execute(
                    """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                       VALUES(?,?,?,?,?)""",
                    (
                        row["task_id"], "partial",
                        "Action execution was interrupted; outcome is uncertain",
                        recovery_json, now,
                    ),
                )
                db.execute(
                    """UPDATE authorized_tasks
                       SET phase='partial',reconcile_required=1,updated_at=? WHERE goal_id=?""",
                    (now, row["task_id"]),
                )
            mutating = list(db.execute(
                """SELECT transaction_id,task_id,state FROM file_transactions
                   WHERE state IN ('executing','undoing') ORDER BY created_at"""
            ))
            for row in mutating:
                recovered_state = "uncertain"
                payload = {
                    "error_code": "PROCESS_RESTART_DURING_FILE_TRANSACTION",
                    "verification": "UNCERTAIN",
                }
                db.execute(
                    "UPDATE file_transactions SET state=?,updated_at=? WHERE transaction_id=?",
                    (recovered_state, now, row["transaction_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_execution_sessions
                       SET state='revoked',updated_at=?
                       WHERE transaction_id=? AND state='active'""",
                    (now, row["transaction_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_step_permits
                       SET state='revoked',updated_at=?
                       WHERE transaction_id=? AND state='issued'""",
                    (now, row["transaction_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_undo_sessions
                       SET state='revoked',updated_at=?
                       WHERE transaction_id=? AND state='active'""",
                    (now, row["transaction_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_undo_step_permits
                       SET state='revoked',updated_at=?
                       WHERE transaction_id=? AND state='issued'""",
                    (now, row["transaction_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_undo_steps SET state='uncertain',updated_at=?
                       WHERE transaction_id=? AND state='running'""",
                    (now, row["transaction_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_steps SET state='uncertain',updated_at=?
                       WHERE transaction_id=? AND state='running'""",
                    (now, row["transaction_id"]),
                )
                self._insert_file_transaction_event(
                    db, row["transaction_id"], row["task_id"], row["state"],
                    recovered_state, "recovered", payload, now,
                )
                details_json = self._json_value(payload, "File transaction recovery event")
                db.execute(
                    """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                       VALUES(?,?,?,?,?)""",
                    (
                        row["task_id"], "partial",
                        "File transaction was interrupted; reconciliation is required",
                        details_json, now,
                    ),
                )
                db.execute(
                    """UPDATE authorized_tasks
                       SET phase='partial',reconcile_required=1,updated_at=? WHERE goal_id=?""",
                    (now, row["task_id"]),
                )
            recovering = list(db.execute(
                """SELECT recovery_id,task_id,transaction_id FROM file_transaction_recoveries
                   WHERE state='recovering' ORDER BY created_at"""
            ))
            for row in recovering:
                db.execute(
                    """UPDATE file_transaction_recoveries SET state='uncertain',updated_at=?
                       WHERE recovery_id=? AND state='recovering'""",
                    (now, row["recovery_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_recovery_sessions SET state='revoked',updated_at=?
                       WHERE recovery_id=? AND state='active'""",
                    (now, row["recovery_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_recovery_step_permits SET state='revoked',updated_at=?
                       WHERE recovery_id=? AND state='issued'""",
                    (now, row["recovery_id"]),
                )
                db.execute(
                    """UPDATE file_transaction_recovery_steps SET state='uncertain',updated_at=?
                       WHERE recovery_id=? AND state='running'""",
                    (now, row["recovery_id"]),
                )
                self._insert_file_transaction_event(
                    db, row["transaction_id"], row["task_id"], "uncertain", "uncertain",
                    "recovery_interrupted", {
                        "recovery_id": row["recovery_id"],
                        "error_code": "PROCESS_RESTART_DURING_FILE_RECOVERY",
                        "verification": "UNCERTAIN",
                    }, now,
                )
                db.execute(
                    """UPDATE authorized_tasks SET phase='partial',reconcile_required=1,updated_at=?
                       WHERE goal_id=?""",
                    (now, row["task_id"]),
                )

    def create_task(self, *, request_key: str, objective: str, root: str, project_id: str,
                    conversation_id: str | None, route_hint: str,
                    capabilities: tuple[str, ...], expected_artifacts: tuple[str, ...],
                    checks: tuple[dict, ...]) -> dict:
        """Preserve the original task API while hiding admission bookkeeping."""
        return self.create_task_with_admission(
            request_key=request_key, objective=objective, root=root, project_id=project_id,
            conversation_id=conversation_id, route_hint=route_hint, capabilities=capabilities,
            expected_artifacts=expected_artifacts, checks=checks)[0]

    def create_task_with_admission(self, *, request_key: str, objective: str, root: str, project_id: str,
                                   conversation_id: str | None, route_hint: str,
                                   capabilities: tuple[str, ...], expected_artifacts: tuple[str, ...],
                                   checks: tuple[dict, ...]) -> tuple[dict, bool]:
        """Atomically return the durable task and whether this caller inserted it."""
        request = self._normalized_task_request(
            request_key=request_key, objective=objective, root=root, project_id=project_id,
            conversation_id=conversation_id, route_hint=route_hint, capabilities=capabilities,
            expected_artifacts=expected_artifacts, checks=checks,
        )
        request_json = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        request_sha256 = hashlib.sha256(request_json.encode("utf-8")).hexdigest()
        now = time.time()
        with self.connect() as db:
            existing = db.execute("SELECT goal_id,request_sha256 FROM authorized_tasks WHERE request_key=?",
                                  (request_key,)).fetchone()
            if existing is not None:
                if existing["request_sha256"] != request_sha256:
                    raise ValueError("request key is already bound to different work")
                return self._get_task(db, existing["goal_id"]), False
            task_id = str(uuid.uuid4())
            db.execute("SAVEPOINT create_authorized_task")
            try:
                db.execute("""INSERT INTO goals(id,objective,root,kind,state,created_at,updated_at)
                              VALUES(?,?,?,?,?,?,?)""",
                           (task_id, request["objective"], request["root"], "goal", "queued", now, now))
                db.execute("""INSERT INTO authorized_tasks(
                              goal_id,request_key,request_json,request_sha256,project_id,conversation_id,
                              route_hint,capabilities_json,expected_artifacts_json,checks_json,created_at,updated_at)
                              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (task_id, request_key, request_json, request_sha256, request["project_id"],
                            request["conversation_id"], request["route_hint"],
                            json.dumps(request["capabilities"], separators=(",", ":")),
                            json.dumps(request["expected_artifacts"], separators=(",", ":")),
                            json.dumps(request["checks"], sort_keys=True, separators=(",", ":")), now, now))
                db.execute(
                    """INSERT INTO authorized_task_roots(task_id,root_id,created_at)
                       VALUES(?,?,?)""",
                    (task_id, request["project_id"], now),
                )
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK TO SAVEPOINT create_authorized_task")
                db.execute("RELEASE SAVEPOINT create_authorized_task")
                existing = db.execute("SELECT goal_id,request_sha256 FROM authorized_tasks WHERE request_key=?",
                                      (request_key,)).fetchone()
                if existing is None or existing["request_sha256"] != request_sha256:
                    raise ValueError("request key is already bound to different work") from None
                return self._get_task(db, existing["goal_id"]), False
            db.execute("RELEASE SAVEPOINT create_authorized_task")
            return self._get_task(db, task_id), True

    def get_task(self, task_id: str) -> dict:
        with self.connect() as db:
            return self._get_task(db, task_id)

    def list_tasks(self) -> list[dict]:
        with self.connect() as db:
            ids = [row[0] for row in db.execute("SELECT goal_id FROM authorized_tasks ORDER BY created_at DESC")]
            return [self._get_task(db, task_id) for task_id in ids]

    def append_event(self, task_id: str, phase: str, message: str, details: dict) -> dict:
        if phase not in _TASK_PHASES:
            raise ValueError("Unknown task phase")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("Task event message must not be empty")
        if not isinstance(details, dict):
            raise ValueError("Task event details must be a JSON object")
        details_json = self._json_value(details, "Task event details")
        now = time.time()
        with self.connect() as db:
            self._require_task(db, task_id)
            db.execute("INSERT INTO task_events(task_id,phase,message,details_json,created_at) VALUES(?,?,?,?,?)",
                       (task_id, phase, message, details_json, now))
            db.execute("UPDATE authorized_tasks SET phase=?,reconcile_required=0,updated_at=? WHERE goal_id=?",
                       (phase, now, task_id))
        return self.get_task(task_id)

    def events(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            rows = db.execute("SELECT * FROM task_events WHERE task_id=? ORDER BY id", (task_id,))
            return [self._decoded(row, "details_json", "details") for row in rows]

    def prepare_action(self, request: ActionRequest) -> tuple[dict, bool]:
        """Persist one fully authorized action intent before any desktop effect."""
        if not isinstance(request, ActionRequest):
            raise TypeError("Action request must be a parsed ActionRequest")
        request_json = self._json_value(request.to_public_dict(), "Action request")
        if hashlib.sha256(request_json.encode("utf-8")).hexdigest() != request.digest:
            raise ValueError("Action request digest is not canonical")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_task(db, request.task_id)
            by_id = db.execute(
                "SELECT * FROM task_actions WHERE action_id=?", (request.action_id,)
            ).fetchone()
            by_key = db.execute(
                "SELECT * FROM task_actions WHERE request_key=?", (request.request_key,)
            ).fetchone()
            if by_id is not None or by_key is not None:
                if (
                    by_id is not None
                    and by_key is not None
                    and by_id["action_id"] == by_key["action_id"]
                    and by_id["request_sha256"] == request.digest
                ):
                    return self._action_row(by_id), False
                if by_key is not None and by_key["request_sha256"] != request.digest:
                    raise ValueError("Action request key is already bound to different work")
                raise ValueError("Action ID is already bound to different work")
            db.execute(
                """INSERT INTO task_actions(
                   action_id,task_id,request_key,capability_id,request_json,request_sha256,
                   state,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    request.action_id, request.task_id, request.request_key,
                    request.capability_id, request_json, request.digest,
                    "prepared", now, now,
                ),
            )
            prepared_payload = {
                "capability_id": request.capability_id,
                "request_digest": request.digest,
            }
            self._insert_action_event(
                db, request.action_id, request.task_id, None, "prepared",
                "prepared", prepared_payload, now,
            )
            details_json = self._json_value(
                {"action_id": request.action_id, "request_digest": request.digest},
                "Task action details",
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (
                    request.task_id, "preparing", "Authorized desktop action prepared",
                    details_json, now,
                ),
            )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase='preparing',reconcile_required=0,updated_at=? WHERE goal_id=?""",
                (now, request.task_id),
            )
            return self._get_action(db, request.task_id, request.action_id), True

    def get_action(self, task_id: str, action_id: str) -> dict:
        with self.connect() as db:
            self._require_task(db, task_id)
            return self._get_action(db, task_id, action_id)

    def action_replay(self, task_request_key: str, action_request_key: str) -> tuple[dict, dict] | None:
        """Return an existing task/action pair without touching mutable bindings."""
        with self.connect() as db:
            task_row = db.execute(
                "SELECT goal_id FROM authorized_tasks WHERE request_key=?",
                (task_request_key,),
            ).fetchone()
            action_row = db.execute(
                "SELECT * FROM task_actions WHERE request_key=?",
                (action_request_key,),
            ).fetchone()
            if task_row is None or action_row is None:
                return None
            if action_row["task_id"] != task_row["goal_id"]:
                raise ValueError("Action request key is bound to a different task")
            return self._get_task(db, task_row["goal_id"]), self._action_row(action_row)

    def file_transaction_replay(
        self, task_request_key: str, transaction_request_key: str
    ) -> tuple[dict, dict] | None:
        """Return an existing task/transaction pair without trusting mutable bindings."""
        with self.connect() as db:
            task_row = db.execute(
                "SELECT goal_id FROM authorized_tasks WHERE request_key=?",
                (task_request_key,),
            ).fetchone()
            transaction_row = db.execute(
                "SELECT * FROM file_transactions WHERE request_key=?",
                (transaction_request_key,),
            ).fetchone()
            if task_row is None or transaction_row is None:
                return None
            if transaction_row["task_id"] != task_row["goal_id"]:
                raise ValueError("File transaction request key is bound to a different task")
            return (
                self._get_task(db, task_row["goal_id"]),
                self._file_transaction_row(transaction_row),
            )

    def actions(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            rows = db.execute(
                "SELECT * FROM task_actions WHERE task_id=? ORDER BY created_at,action_id",
                (task_id,),
            )
            return [self._action_row(row) for row in rows]

    def action_events(self, task_id: str, action_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            self._get_action(db, task_id, action_id)
            rows = db.execute(
                """SELECT * FROM task_action_events
                   WHERE task_id=? AND action_id=? ORDER BY id""",
                (task_id, action_id),
            )
            return [self._decoded(row, "payload_json", "payload") for row in rows]

    def prepare_file_transaction(
        self, request: FileTransactionRequest
    ) -> tuple[dict, bool]:
        """Persist one authorized file mutation intent before any filesystem effect."""
        if not isinstance(request, FileTransactionRequest):
            raise TypeError("File transaction request must be parsed")
        request_json = self._json_value(request.to_public_dict(), "File transaction request")
        if hashlib.sha256(request_json.encode("utf-8")).hexdigest() != request.digest:
            raise ValueError("File transaction digest is not canonical")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            by_id = db.execute(
                "SELECT * FROM file_transactions WHERE transaction_id=?",
                (request.transaction_id,),
            ).fetchone()
            by_key = db.execute(
                "SELECT * FROM file_transactions WHERE request_key=?",
                (request.request_key,),
            ).fetchone()
            if by_id is not None or by_key is not None:
                if (
                    by_id is not None and by_key is not None
                    and by_id["transaction_id"] == by_key["transaction_id"]
                    and by_id["task_id"] == request.task_id
                    and by_id["request_sha256"] == request.digest
                ):
                    return self._file_transaction_row(by_id), False
                if by_key is not None and by_key["request_sha256"] != request.digest:
                    raise ValueError("File transaction request key is already bound to different work")
                raise ValueError("File transaction ID is already bound to different work")
            task_row = db.execute(
                "SELECT project_id,capabilities_json,phase FROM authorized_tasks WHERE goal_id=?",
                (request.task_id,),
            ).fetchone()
            if task_row is None:
                raise KeyError("Unknown task")
            if task_row["project_id"] != request.source.root_id:
                raise PermissionError("Task project does not match file transaction source root")
            if "write" not in json.loads(task_row["capabilities_json"]):
                raise PermissionError("Task lacks the write capability")
            authorized_roots = {
                row["root_id"] for row in db.execute(
                    "SELECT root_id FROM authorized_task_roots WHERE task_id=?",
                    (request.task_id,),
                )
            }
            if not set(request.authority.root_ids).issubset(authorized_roots):
                raise PermissionError("File transaction contains an unauthorized task root")
            if task_row["phase"] not in {"queued", "preparing"}:
                raise ValueError(
                    f"File transaction cannot be prepared while its task is {task_row['phase']}"
                )
            db.execute(
                """INSERT INTO file_transactions(
                   transaction_id,task_id,request_key,request_json,request_sha256,state,
                   created_at,updated_at) VALUES(?,?,?,?,?,'prepared',?,?)""",
                (
                    request.transaction_id, request.task_id, request.request_key,
                    request_json, request.digest, now, now,
                ),
            )
            self._insert_file_transaction_event(
                db, request.transaction_id, request.task_id, None, "prepared", "prepared",
                {"request_digest": request.digest, "operation": request.operation}, now,
            )
            details_json = self._json_value(
                {"transaction_id": request.transaction_id, "request_digest": request.digest},
                "File transaction task event",
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (
                    request.task_id, "preparing", "Authorized file transaction prepared",
                    details_json, now,
                ),
            )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase='preparing',reconcile_required=0,updated_at=? WHERE goal_id=?""",
                (now, request.task_id),
            )
            return self._get_file_transaction(db, request.task_id, request.transaction_id), True

    def get_file_transaction(self, task_id: str, transaction_id: str) -> dict:
        with self.connect() as db:
            self._require_task(db, task_id)
            return self._get_file_transaction(db, task_id, transaction_id)

    def file_transactions(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            rows = db.execute(
                """SELECT * FROM file_transactions
                   WHERE task_id=? ORDER BY created_at,transaction_id""",
                (task_id,),
            )
            return [self._file_transaction_row(row) for row in rows]

    def authorize_task_root(self, task_id: str, root_id: str) -> None:
        """Persist an additional root already validated by the trusted registry layer."""
        if (
            not isinstance(root_id, str)
            or not root_id
            or len(root_id) > 128
            or any(character.isspace() for character in root_id)
        ):
            raise ValueError("Task root ID is invalid")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            task = db.execute(
                "SELECT phase,capabilities_json FROM authorized_tasks WHERE goal_id=?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise KeyError("Unknown task")
            existing = db.execute(
                "SELECT 1 FROM authorized_task_roots WHERE task_id=? AND root_id=?",
                (task_id, root_id),
            ).fetchone()
            if existing is not None:
                return
            if task["phase"] != "queued":
                raise ValueError("Additional roots can only be authorized while the task is queued")
            if "write" not in json.loads(task["capabilities_json"]):
                raise PermissionError("Task lacks the write capability")
            db.execute(
                """INSERT OR IGNORE INTO authorized_task_roots(task_id,root_id,created_at)
                   VALUES(?,?,?)""",
                (task_id, root_id, now),
            )

    def file_transaction_events(self, task_id: str, transaction_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            self._get_file_transaction(db, task_id, transaction_id)
            rows = db.execute(
                """SELECT * FROM file_transaction_events
                   WHERE task_id=? AND transaction_id=? ORDER BY id""",
                (task_id, transaction_id),
            )
            return [self._decoded(row, "payload_json", "payload") for row in rows]

    def record_file_transaction_reconciliation(
        self,
        task_id: str,
        transaction_id: str,
        request_digest: str,
        mode: str,
        observation: dict,
        receipt_or_none: dict | None,
    ) -> tuple[dict, bool, bool]:
        """Record read-only recovery evidence and optionally settle an uncertain effect."""
        if mode not in {"apply", "undo"}:
            raise ValueError("File transaction reconciliation mode must be apply or undo")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_transaction_record(db, task_id, transaction_id)
            if row["request_sha256"] != request_digest:
                raise ValueError("File transaction request digest does not match")
            anchor = db.execute(
                """SELECT id,previous_state FROM file_transaction_events
                   WHERE task_id=? AND transaction_id=? AND (
                     (kind='recovered' AND previous_state IN ('executing','undoing'))
                     OR (kind IN ('receipt','undo_receipt') AND state='uncertain'
                         AND previous_state IN ('executing','undoing')))
                   ORDER BY id DESC LIMIT 1""",
                (task_id, transaction_id),
            ).fetchone()
            expected_previous_state = "executing" if mode == "apply" else "undoing"
            if anchor is None or anchor["previous_state"] != expected_previous_state:
                raise ValueError(
                    "File transaction reconciliation mode does not match its uncertainty anchor"
                )
            request = parse_file_transaction_request(json.loads(row["request_json"]))
            observed = parse_file_transaction_observation(observation, request)
            if mode == "apply":
                receipt = (
                    None
                    if receipt_or_none is None
                    else parse_file_transaction_receipt(receipt_or_none, request)
                )
                receipt_value = None if receipt is None else receipt.to_public_dict()
                durable_receipt_json = row["result_json"]
            else:
                if row["undo_request_json"] is None or row["result_json"] is None:
                    raise ValueError("Recovered file undo lacks durable apply and undo lineage")
                undo = parse_file_undo_request(json.loads(row["undo_request_json"]))
                receipt = (
                    None
                    if receipt_or_none is None
                    else parse_file_undo_receipt(receipt_or_none, undo, request)
                )
                receipt_value = None if receipt is None else receipt.to_public_dict()
                durable_receipt_json = row["undo_receipt_json"]
            recovery_barrier = db.execute(
                """SELECT id,payload_sha256 FROM file_transaction_events
                   WHERE task_id=? AND transaction_id=? AND id>? AND (
                     kind='recovery_interrupted'
                     OR (kind='recovery_receipt' AND state='uncertain'))
                   ORDER BY id DESC LIMIT 1""",
                (task_id, transaction_id, anchor["id"]),
            ).fetchone()
            event_payload = {
                "mode": mode,
                "request_digest": request_digest,
                "observation": observed,
                "receipt": receipt_value,
            }
            if recovery_barrier is not None:
                event_payload["recovery_barrier_digest"] = recovery_barrier["payload_sha256"]
            event_json = self._json_value(
                event_payload, "File transaction reconciliation event"
            )
            event_sha256 = hashlib.sha256(event_json.encode("utf-8")).hexdigest()
            if row["state"] != "uncertain":
                if (
                    receipt_value is not None
                    and durable_receipt_json == self._json_value(
                        receipt_value, "File transaction reconciliation receipt"
                    )
                    and db.execute(
                        """SELECT 1 FROM file_transaction_events
                           WHERE transaction_id=? AND kind='reconciled'
                             AND payload_sha256=? LIMIT 1""",
                        (transaction_id, event_sha256),
                    ).fetchone() is not None
                ):
                    return self._file_transaction_row(row), True, False
                raise ValueError("File transaction reconciliation conflicts with terminal state")

            original_observation = {
                "source": request.source.precondition.to_public_dict(),
                "destination": (
                    request.destination.precondition.file.to_public_dict()
                    if request.destination is not None
                    and request.destination.policy == "replace"
                    else None
                ),
            }
            if request.operation == "edit":
                original_observation.update({"staged": None, "backup": None})
            elif (
                request.destination is not None
                and request.destination.policy == "replace"
            ):
                original_observation.update({
                    "staged": None, "backup": None, "quarantine": None,
                })
            for artifact_key in ("staged", "backup", "quarantine"):
                original_observation.setdefault(artifact_key, None)
            can_settle = False
            if receipt is not None and mode == "apply":
                receipt_observation = {
                    "source": (
                        None if receipt.source_postcondition is None
                        else receipt.source_postcondition.to_public_dict()
                    ),
                    "destination": (
                        None if receipt.destination_postcondition is None
                        else receipt.destination_postcondition.to_public_dict()
                    ),
                }
                if request.operation == "edit":
                    receipt_observation.update({"staged": None, "backup": None})
                elif (
                    request.destination is not None
                    and request.destination.policy == "replace"
                ):
                    receipt_observation.update({
                        "staged": None,
                        "backup": (
                            request.destination.precondition.file.to_public_dict()
                            if receipt.effect_state == "applied" else None
                        ),
                        "quarantine": None,
                    })
                for artifact_key in ("staged", "backup", "quarantine"):
                    receipt_observation.setdefault(artifact_key, None)
                can_settle = (
                    receipt.effect_state == "applied"
                    and observed == receipt_observation
                ) or (
                    receipt.effect_state == "failed"
                    and observed == original_observation
                )
            elif receipt is not None:
                applied = parse_file_transaction_receipt(
                    json.loads(row["result_json"]), request
                )
                applied_observation = {
                    "source": (
                        None if applied.source_postcondition is None
                        else applied.source_postcondition.to_public_dict()
                    ),
                    "destination": (
                        None if applied.destination_postcondition is None
                        else applied.destination_postcondition.to_public_dict()
                    ),
                }
                if (
                    request.operation == "copy"
                    and request.destination is not None
                    and request.destination.policy == "replace"
                ):
                    validation = db.execute(
                        """SELECT receipt_json FROM file_transaction_undo_steps
                           WHERE transaction_id=?
                             AND kind='validate_owned_postimage'
                             AND state='applied'""",
                        (transaction_id,),
                    ).fetchone()
                    if validation is not None and validation["receipt_json"] is not None:
                        applied_observation["source"] = json.loads(
                            validation["receipt_json"]
                        )["evidence"]["source"]
                if request.operation == "edit":
                    applied_observation.update({"staged": None, "backup": None})
                elif (
                    request.destination is not None
                    and request.destination.policy == "replace"
                ):
                    applied_observation.update({
                        "staged": None,
                        "backup": request.destination.precondition.file.to_public_dict(),
                        "quarantine": None,
                    })
                for artifact_key in ("staged", "backup", "quarantine"):
                    applied_observation.setdefault(artifact_key, None)
                receipt_observation = {
                    "source": (
                        None if receipt.source_postcondition is None
                        else receipt.source_postcondition.to_public_dict()
                    ),
                    "destination": (
                        None if receipt.destination_postcondition is None
                        else receipt.destination_postcondition.to_public_dict()
                    ),
                }
                if request.operation == "edit":
                    receipt_observation.update({"staged": None, "backup": None})
                elif (
                    request.destination is not None
                    and request.destination.policy == "replace"
                ):
                    receipt_observation.update({
                        "staged": None,
                        "backup": (
                            request.destination.precondition.file.to_public_dict()
                            if receipt.effect_state == "failed" else None
                        ),
                        "quarantine": None,
                    })
                for artifact_key in ("staged", "backup", "quarantine"):
                    receipt_observation.setdefault(artifact_key, None)
                can_settle = (
                    receipt.effect_state == "undone"
                    and observed == receipt_observation
                ) or (
                    receipt.effect_state == "failed"
                    and observed == applied_observation
                    and receipt_observation == observed
                )
            if not can_settle:
                observation_after_id = max(
                    anchor["id"],
                    -1 if recovery_barrier is None else recovery_barrier["id"],
                )
                exists = db.execute(
                    """SELECT 1 FROM file_transaction_events
                       WHERE transaction_id=? AND kind='reconciliation_observed'
                         AND payload_sha256=? AND id>? LIMIT 1""",
                    (transaction_id, event_sha256, observation_after_id),
                ).fetchone()
                if exists is not None:
                    return self._file_transaction_row(row), False, False
                self._insert_file_transaction_event(
                    db, transaction_id, task_id, "uncertain", "uncertain",
                    "reconciliation_observed", event_payload, now,
                )
                return self._get_file_transaction(db, task_id, transaction_id), False, True

            terminal_state = receipt.effect_state
            receipt_json = self._json_value(
                receipt_value, "File transaction reconciliation receipt"
            )
            receipt_sha256 = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if mode == "apply":
                db.execute(
                    """UPDATE file_transactions SET state=?,result_json=?,result_sha256=?,
                       updated_at=? WHERE transaction_id=? AND state='uncertain'""",
                    (terminal_state, receipt_json, receipt_sha256, now, transaction_id),
                )
                task_phase = receipt.task_phase
                reconcile_required = terminal_state == "uncertain"
            else:
                db.execute(
                    """UPDATE file_transactions SET state=?,undo_receipt_json=?,
                       undo_receipt_sha256=?,updated_at=?
                       WHERE transaction_id=? AND state='uncertain'""",
                    (terminal_state, receipt_json, receipt_sha256, now, transaction_id),
                )
                task_phase = receipt.task_phase
                reconcile_required = terminal_state in {"uncertain", "undo_conflict"}
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "uncertain", terminal_state,
                "reconciled", event_payload, now,
            )
            db.execute(
                """UPDATE authorized_tasks SET phase=?,reconcile_required=?,updated_at=?
                   WHERE goal_id=?""",
                (task_phase, int(reconcile_required), now, task_id),
            )
            return self._get_file_transaction(db, task_id, transaction_id), True, True

    def reauthorize_prepared_file_transaction(
        self, task_id: str, transaction_id: str, request_digest: str
    ) -> dict:
        """Resume a restart-paused preparation after the trusted layer revalidates it."""
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            transaction = self._file_transaction_record(db, task_id, transaction_id)
            if transaction["request_sha256"] != request_digest:
                raise ValueError("File transaction request digest does not match")
            if transaction["state"] != "prepared":
                raise ValueError("Only a prepared file transaction can be reauthorized")
            task = db.execute(
                "SELECT phase,reconcile_required FROM authorized_tasks WHERE goal_id=?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise KeyError("Unknown task")
            if task["phase"] == "preparing" and not task["reconcile_required"]:
                return self._get_file_transaction(db, task_id, transaction_id)
            if task["phase"] != "paused" or not task["reconcile_required"]:
                raise ValueError(
                    "Prepared file transaction is not in a restart-paused state"
                )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase='preparing',reconcile_required=0,updated_at=?
                   WHERE goal_id=? AND phase='paused' AND reconcile_required=1""",
                (now, task_id),
            )
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "prepared", "prepared",
                "reauthorized", {"request_digest": request_digest}, now,
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (
                    task_id, "preparing",
                    "File transaction preparation was reauthorized after restart",
                    self._json_value(
                        {"transaction_id": transaction_id},
                        "File transaction reauthorization event",
                    ),
                    now,
                ),
            )
            return self._get_file_transaction(db, task_id, transaction_id)

    def plan_file_transaction_steps(
        self,
        task_id: str,
        transaction_id: str,
        request_digest: str,
        steps: tuple[dict, ...],
    ) -> tuple[list[dict], bool]:
        """Persist the complete fixed native saga before execution can be claimed."""
        if not isinstance(steps, tuple) or not 1 <= len(steps) <= 16:
            raise ValueError("File transaction plan must contain 1-16 steps")
        normalized: list[tuple[str, str, str]] = []
        for step in steps:
            if not isinstance(step, dict) or set(step) != {"kind", "intent"}:
                raise ValueError("File transaction plan step fields are invalid")
            kind = step["kind"]
            if not isinstance(kind, str) or _REQUEST_KEY.fullmatch(kind) is None:
                raise ValueError("File transaction plan step kind is invalid")
            if not isinstance(step["intent"], dict):
                raise ValueError("File transaction step intent must be an object")
            intent_json = self._json_value(step["intent"], "File transaction step intent")
            normalized.append((
                kind,
                intent_json,
                hashlib.sha256(intent_json.encode("utf-8")).hexdigest(),
            ))
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            transaction = self._file_transaction_record(db, task_id, transaction_id)
            if transaction["request_sha256"] != request_digest:
                raise ValueError("File transaction request digest does not match")
            request = parse_file_transaction_request(json.loads(transaction["request_json"]))
            if tuple(item[0] for item in normalized) not in _file_transaction_step_plans(request):
                raise ValueError(
                    "File transaction step plan does not match its operation and destination policy"
                )
            existing_rows = list(db.execute(
                """SELECT * FROM file_transaction_steps
                   WHERE task_id=? AND transaction_id=? ORDER BY ordinal""",
                (task_id, transaction_id),
            ))
            if existing_rows:
                exact = len(existing_rows) == len(normalized) and all(
                    row["ordinal"] == ordinal
                    and row["kind"] == item[0]
                    and row["intent_sha256"] == item[2]
                    for ordinal, (row, item) in enumerate(zip(existing_rows, normalized))
                )
                if not exact:
                    raise ValueError("File transaction step plan is already bound to different work")
                return [self._file_transaction_step_row(row) for row in existing_rows], False
            if transaction["state"] != "prepared":
                raise ValueError("File transaction steps must be planned before execution")
            for ordinal, (kind, intent_json, intent_sha256) in enumerate(normalized):
                db.execute(
                    """INSERT INTO file_transaction_steps(
                       transaction_id,task_id,ordinal,kind,state,intent_json,intent_sha256,
                       created_at,updated_at) VALUES(?,?,?,?,'planned',?,?,?,?)""",
                    (
                        transaction_id, task_id, ordinal, kind, intent_json,
                        intent_sha256, now, now,
                    ),
                )
            rows = list(db.execute(
                """SELECT * FROM file_transaction_steps
                   WHERE task_id=? AND transaction_id=? ORDER BY ordinal""",
                (task_id, transaction_id),
            ))
            return [self._file_transaction_step_row(row) for row in rows], True

    def file_transaction_steps(self, task_id: str, transaction_id: str) -> list[dict]:
        with self.connect() as db:
            self._file_transaction_record(db, task_id, transaction_id)
            rows = db.execute(
                """SELECT * FROM file_transaction_steps
                   WHERE task_id=? AND transaction_id=? ORDER BY ordinal""",
                (task_id, transaction_id),
            )
            return [self._file_transaction_step_row(row) for row in rows]

    def file_transaction_move_mode(
        self, task_id: str, transaction_id: str
    ) -> str | None:
        with self.connect() as db:
            transaction = self._file_transaction_record(db, task_id, transaction_id)
            request = parse_file_transaction_request(json.loads(transaction["request_json"]))
            if request.operation != "move":
                return None
            kinds = tuple(row["kind"] for row in db.execute(
                "SELECT kind FROM file_transaction_steps "
                "WHERE task_id=? AND transaction_id=? ORDER BY ordinal",
                (task_id, transaction_id),
            ))
            return _move_mode_from_step_kinds(kinds)

    def mark_file_transaction_step_ready(
        self,
        task_id: str,
        transaction_id: str,
        ordinal: int,
        request_digest: str,
        execution_session: str,
    ) -> dict:
        self._validate_private_token(execution_session, "File transaction execution session")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_file_transaction_execution_authority(
                db, task_id, transaction_id, request_digest, execution_session, now
            )
            row = self._file_transaction_step_record(db, task_id, transaction_id, ordinal)
            if row["state"] == "ready":
                step_token = secrets.token_urlsafe(32)
                changed = db.execute(
                    """UPDATE file_transaction_step_permits
                       SET token_sha256=?,state='issued',updated_at=?
                       WHERE transaction_id=? AND ordinal=? AND state='issued'""",
                    (
                        self._private_token_sha256(step_token), now,
                        transaction_id, ordinal,
                    ),
                )
                if changed.rowcount != 1:
                    raise ValueError("File transaction ready step lacks an issued permit")
                result = self._file_transaction_step_row(row)
                result.update({"permit_claimed": True, "step_token": step_token})
                return result
            if row["state"] != "planned":
                raise ValueError("File transaction step cannot transition to ready")
            incomplete = db.execute(
                """SELECT 1 FROM file_transaction_steps
                   WHERE transaction_id=? AND ordinal<? AND state!='applied' LIMIT 1""",
                (transaction_id, ordinal),
            ).fetchone()
            if incomplete is not None:
                raise ValueError("All previous file transaction steps must be applied")
            step_token = secrets.token_urlsafe(32)
            token_sha256 = self._private_token_sha256(step_token)
            db.execute(
                """INSERT INTO file_transaction_step_permits(
                   transaction_id,task_id,ordinal,token_sha256,state,created_at,updated_at)
                   VALUES(?,?,?,?,'issued',?,?)""",
                (transaction_id, task_id, ordinal, token_sha256, now, now),
            )
            db.execute(
                """UPDATE file_transaction_steps SET state='ready',updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='planned'""",
                (now, transaction_id, ordinal),
            )
            result = self._file_transaction_step_row(
                self._file_transaction_step_record(db, task_id, transaction_id, ordinal)
            )
            result["permit_claimed"] = True
            result["step_token"] = step_token
            return result

    def permit_file_transaction_step(
        self,
        task_id: str,
        transaction_id: str,
        ordinal: int,
        request_digest: str,
        execution_session: str,
        step_token: str,
    ) -> dict:
        self._validate_private_token(execution_session, "File transaction execution session")
        self._validate_private_token(step_token, "File transaction step token")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_file_transaction_execution_authority(
                db, task_id, transaction_id, request_digest, execution_session, now
            )
            row = self._file_transaction_step_record(db, task_id, transaction_id, ordinal)
            permit = db.execute(
                """SELECT token_sha256,state FROM file_transaction_step_permits
                   WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                (task_id, transaction_id, ordinal),
            ).fetchone()
            if permit is None:
                raise ValueError("File transaction step token was not issued")
            if permit["state"] != "issued":
                raise ValueError("File transaction step token is already consumed")
            if not hmac.compare_digest(
                permit["token_sha256"], self._private_token_sha256(step_token)
            ):
                raise ValueError("File transaction step token does not match")
            if row["state"] != "ready":
                raise ValueError("File transaction step must be ready before it can run")
            if row["kind"] == "remove_edit_backup":
                published = db.execute(
                    """SELECT receipt_json FROM file_transaction_steps
                       WHERE transaction_id=? AND kind='publish_edit'
                         AND state='applied'""",
                    (transaction_id,),
                ).fetchone()
                if published is None or published["receipt_json"] is None:
                    raise ValueError(
                        "Edit backup removal requires a durable publish_edit receipt"
                    )
            if row["kind"] == "park_destination":
                checkpoint = db.execute(
                    """SELECT 1 FROM file_transaction_checkpoints
                       WHERE transaction_id=? AND role='destination_preimage'
                         AND state='verified'""",
                    (transaction_id,),
                ).fetchone()
                if checkpoint is None:
                    raise ValueError(
                        "Destination parking requires durable destination checkpoint bytes"
                    )
            db.execute(
                """UPDATE file_transaction_steps SET state='running',updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='ready'""",
                (now, transaction_id, ordinal),
            )
            db.execute(
                """UPDATE file_transaction_step_permits SET state='consumed',updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='issued'""",
                (now, transaction_id, ordinal),
            )
            return self._file_transaction_step_row(
                self._file_transaction_step_record(db, task_id, transaction_id, ordinal)
            )

    def complete_file_transaction_step(
        self,
        task_id: str,
        transaction_id: str,
        ordinal: int,
        request_digest: str,
        execution_session: str,
        step_token: str,
        receipt: dict,
    ) -> tuple[dict, bool]:
        if not isinstance(receipt, dict) or not receipt:
            raise ValueError("File transaction step receipt must be a non-empty object")
        self._validate_private_token(execution_session, "File transaction execution session")
        self._validate_private_token(step_token, "File transaction step token")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_transaction_step_record(db, task_id, transaction_id, ordinal)
            transaction = self._require_file_transaction_session(
                db, task_id, transaction_id, request_digest, execution_session,
                allowed_session_states={"active", "completed"},
            )
            permit = db.execute(
                """SELECT token_sha256,state FROM file_transaction_step_permits
                   WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                (task_id, transaction_id, ordinal),
            ).fetchone()
            if permit is None or permit["state"] != "consumed":
                raise ValueError("File transaction step token was not consumed")
            if not hmac.compare_digest(
                permit["token_sha256"], self._private_token_sha256(step_token)
            ):
                raise ValueError("File transaction step token does not match")
            request = parse_file_transaction_request(json.loads(transaction["request_json"]))
            parsed_receipt = parse_file_transaction_step_receipt(
                receipt, request, ordinal=ordinal, step_kind=row["kind"]
            )
            if request.operation == "edit" and row["kind"] in {
                "park_source", "publish_edit", "remove_edit_backup",
                "verify_postimage",
            }:
                prior_kind = {
                    "park_source": "stage_edit",
                    "publish_edit": "park_source",
                    "remove_edit_backup": "publish_edit",
                    "verify_postimage": "remove_edit_backup",
                }[row["kind"]]
                prior = db.execute(
                    """SELECT receipt_json FROM file_transaction_steps
                       WHERE transaction_id=? AND kind=? AND state='applied'""",
                    (transaction_id, prior_kind),
                ).fetchone()
                if prior is None or prior["receipt_json"] is None:
                    raise ValueError(f"{row['kind']} requires durable {prior_kind} evidence")
                prior_evidence = json.loads(prior["receipt_json"])["evidence"]
                evidence = parsed_receipt["evidence"]
                continuity = (
                    evidence["staged"] == prior_evidence["staged"]
                    if row["kind"] == "park_source" else
                    evidence["source"] == prior_evidence[
                        "staged" if row["kind"] == "publish_edit" else "source"
                    ]
                )
                if row["kind"] == "publish_edit":
                    continuity = continuity and evidence["backup"] == prior_evidence["backup"]
                if not continuity:
                    raise ValueError(f"{row['kind']} does not match its durable predecessor")
            if (
                request.destination is not None
                and request.destination.policy == "replace"
                and row["kind"] in {
                    "park_destination", "publish_destination", "rename_source",
                    "remove_source", "verify_postimage",
                }
            ):
                evidence = parsed_receipt["evidence"]
                if row["kind"] == "park_destination":
                    checkpoint = db.execute(
                        """SELECT metadata_json FROM file_transaction_checkpoints
                           WHERE transaction_id=? AND role='destination_preimage'
                             AND state='verified'""",
                        (transaction_id,),
                    ).fetchone()
                    if checkpoint is None or evidence["backup"] != json.loads(
                        checkpoint["metadata_json"]
                    )["file"]:
                        raise ValueError(
                            "Parked destination does not match its durable checkpoint"
                        )
                    staged_step = db.execute(
                        """SELECT receipt_json FROM file_transaction_steps
                           WHERE transaction_id=? AND kind='copy_stage'
                             AND state='applied'""",
                        (transaction_id,),
                    ).fetchone()
                    if staged_step is not None and (
                        staged_step["receipt_json"] is None
                        or evidence["staged"] != json.loads(
                            staged_step["receipt_json"]
                        )["evidence"]["staged"]
                    ):
                        raise ValueError(
                            "Parked destination does not retain the durable staged object"
                        )
                    if staged_step is None and evidence["staged"] is not None:
                        raise ValueError(
                            "Atomic destination parking cannot claim a staged object"
                        )
                else:
                    predecessor_kind = {
                        "publish_destination": "park_destination",
                        "rename_source": "park_destination",
                        "remove_source": "publish_destination",
                        "verify_postimage": (
                            "remove_source" if request.operation == "move"
                            and any(item["kind"] == "remove_source" for item in db.execute(
                                "SELECT kind FROM file_transaction_steps WHERE transaction_id=?",
                                (transaction_id,),
                            )) else "rename_source"
                            if request.operation in {"move", "rename"}
                            else "publish_destination"
                        ),
                    }[row["kind"]]
                    predecessor = db.execute(
                        """SELECT receipt_json FROM file_transaction_steps
                           WHERE transaction_id=? AND kind=? AND state='applied'""",
                        (transaction_id, predecessor_kind),
                    ).fetchone()
                    if predecessor is None or predecessor["receipt_json"] is None:
                        raise ValueError(
                            f"{row['kind']} requires durable {predecessor_kind} evidence"
                        )
                    prior = json.loads(predecessor["receipt_json"])["evidence"]
                    if evidence["backup"] != prior["backup"]:
                        raise ValueError(
                            f"{row['kind']} changed the retained destination backup"
                        )
                    if row["kind"] == "publish_destination" and (
                        prior["staged"] is None
                        or evidence["destination"] != prior["staged"]
                    ):
                        raise ValueError(
                            "Published destination does not match the durable staged object"
                        )
                    if row["kind"] in {"remove_source", "verify_postimage"} and (
                        evidence["destination"] != prior["destination"]
                    ):
                        raise ValueError(
                            f"{row['kind']} changed the durable destination postimage"
                        )
            if request.operation == "move" and row["kind"] == "verify_postimage":
                kinds = tuple(item["kind"] for item in db.execute(
                    "SELECT kind FROM file_transaction_steps "
                    "WHERE transaction_id=? ORDER BY ordinal",
                    (transaction_id,),
                ))
                if _move_mode_from_step_kinds(kinds) == "atomic":
                    renamed = db.execute(
                        "SELECT receipt_json FROM file_transaction_steps "
                        "WHERE transaction_id=? AND kind='rename_source' "
                        "AND state='applied'",
                        (transaction_id,),
                    ).fetchone()
                    if renamed is None or renamed["receipt_json"] is None:
                        raise ValueError(
                            "Atomic move verification requires durable rename evidence"
                        )
                    renamed_destination = json.loads(
                        renamed["receipt_json"]
                    )["evidence"]["destination"]
                    if parsed_receipt["evidence"]["destination"] != renamed_destination:
                        raise ValueError(
                            "Atomic move verification does not match durable rename evidence"
                        )
            receipt_json = self._json_value(
                parsed_receipt, "File transaction step receipt"
            )
            receipt_sha256 = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if row["state"] == "applied":
                if row["receipt_sha256"] != receipt_sha256:
                    raise ValueError("File transaction step receipt conflicts with durable receipt")
                return self._file_transaction_step_row(row), False
            if row["state"] != "running":
                raise ValueError("Only a running file transaction step can complete")
            db.execute(
                """UPDATE file_transaction_steps
                   SET state='applied',receipt_json=?,receipt_sha256=?,updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='running'""",
                (receipt_json, receipt_sha256, now, transaction_id, ordinal),
            )
            return self._file_transaction_step_row(
                self._file_transaction_step_record(db, task_id, transaction_id, ordinal)
            ), True

    def record_file_transaction_receipt(
        self,
        task_id: str,
        transaction_id: str,
        execution_session: str,
        payload: dict,
    ) -> tuple[dict, bool]:
        self._validate_private_token(execution_session, "File transaction execution session")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_transaction_record(db, task_id, transaction_id)
            request = parse_file_transaction_request(json.loads(row["request_json"]))
            self._require_file_transaction_session(
                db, task_id, transaction_id, request.digest, execution_session,
                allowed_session_states={"active", "completed"},
            )
            receipt = parse_file_transaction_receipt(payload, request)
            receipt_json = self._json_value(
                receipt.to_public_dict(), "File transaction receipt"
            )
            receipt_sha256 = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if row["result_json"] is not None:
                if row["result_sha256"] != receipt_sha256:
                    raise ValueError("File transaction receipt conflicts with durable receipt")
                return self._file_transaction_row(row), False
            if row["state"] != "executing":
                raise ValueError("File transaction is not awaiting a receipt")
            if receipt.effect_state == "applied":
                incomplete = db.execute(
                    """SELECT 1 FROM file_transaction_steps
                       WHERE transaction_id=? AND state!='applied' LIMIT 1""",
                    (transaction_id,),
                ).fetchone()
                if incomplete is not None:
                    raise ValueError("All file transaction steps must be applied")
                verification_step = db.execute(
                    """SELECT kind,state,receipt_json FROM file_transaction_steps
                       WHERE task_id=? AND transaction_id=?
                       ORDER BY ordinal DESC LIMIT 1""",
                    (task_id, transaction_id),
                ).fetchone()
                if (
                    verification_step is None
                    or verification_step["kind"] != "verify_postimage"
                    or verification_step["state"] != "applied"
                    or verification_step["receipt_json"] is None
                ):
                    raise ValueError(
                        "Applied receipt requires durable verify_postimage evidence"
                    )
                verification_evidence = json.loads(
                    verification_step["receipt_json"]
                )["evidence"]
                if request.operation == "edit":
                    verification_evidence = {
                        "source": verification_evidence["source"],
                        "destination": None,
                    }
                elif (
                    request.destination is not None
                    and request.destination.policy == "replace"
                ):
                    if verification_evidence.get("backup") != (
                        request.destination.precondition.file.to_public_dict()
                    ):
                        raise ValueError(
                            "Applied replace receipt requires the exact retained destination backup"
                        )
                    verification_evidence = {
                        "source": verification_evidence["source"],
                        "destination": verification_evidence["destination"],
                    }
                claimed_postconditions = {
                    "source": (
                        None
                        if receipt.source_postcondition is None
                        else receipt.source_postcondition.to_public_dict()
                    ),
                    "destination": (
                        None
                        if receipt.destination_postcondition is None
                        else receipt.destination_postcondition.to_public_dict()
                    ),
                }
                if verification_evidence != claimed_postconditions:
                    raise ValueError(
                        "Applied receipt does not match durable verify_postimage evidence"
                    )
            else:
                if receipt.effect_state == "failed":
                    possibly_mutated = db.execute(
                        """SELECT 1 FROM file_transaction_steps
                           WHERE transaction_id=? AND kind!='validate_source'
                             AND state IN ('running','applied') LIMIT 1""",
                        (transaction_id,),
                    ).fetchone()
                    if possibly_mutated is not None:
                        raise ValueError(
                            "A consequential step may have mutated; receipt must be uncertain"
                        )
                db.execute(
                    """UPDATE file_transaction_steps SET state=?,updated_at=?
                       WHERE transaction_id=? AND state='running'""",
                    (receipt.effect_state, now, transaction_id),
                )
            db.execute(
                """UPDATE file_transactions
                   SET state=?,result_json=?,result_sha256=?,updated_at=?
                   WHERE transaction_id=? AND state='executing'""",
                (
                    receipt.effect_state, receipt_json, receipt_sha256, now,
                    transaction_id,
                ),
            )
            db.execute(
                """UPDATE file_transaction_execution_sessions
                   SET state='completed',updated_at=?
                   WHERE transaction_id=? AND state='active'""",
                (now, transaction_id),
            )
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "executing", receipt.effect_state,
                "receipt", {
                    "receipt_sha256": receipt_sha256,
                    "verification": receipt.verification,
                    "error_code": receipt.error_code,
                }, now,
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (
                    task_id,
                    receipt.task_phase,
                    "File transaction receipt recorded",
                    self._json_value({
                        "transaction_id": transaction_id,
                        "verification": receipt.verification,
                    }, "File transaction receipt task event"),
                    now,
                ),
            )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase=?,reconcile_required=?,updated_at=? WHERE goal_id=?""",
                (
                    receipt.task_phase,
                    int(receipt.effect_state == "uncertain"),
                    now,
                    task_id,
                ),
            )
            return self._get_file_transaction(db, task_id, transaction_id), True

    def prepare_file_undo(self, undo: FileUndoRequest) -> tuple[dict, bool]:
        if not isinstance(undo, FileUndoRequest):
            raise TypeError("File undo request must be parsed")
        undo_json = self._json_value(undo.to_public_dict(), "File undo request")
        if hashlib.sha256(undo_json.encode("utf-8")).hexdigest() != undo.digest:
            raise ValueError("File undo request digest is not canonical")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_transaction_record(db, undo.task_id, undo.transaction_id)
            if row["undo_id"] is not None:
                if (
                    row["undo_id"] == undo.undo_id
                    and row["undo_request_key"] == undo.request_key
                    and row["undo_request_sha256"] == undo.digest
                ):
                    return self._file_transaction_row(row), False
                raise ValueError("File transaction is already bound to a different undo")
            conflict = db.execute(
                """SELECT 1 FROM file_transactions
                   WHERE undo_id=? OR undo_request_key=? LIMIT 1""",
                (undo.undo_id, undo.request_key),
            ).fetchone()
            if conflict is not None:
                raise ValueError("File undo identity is already bound to different work")
            if row["state"] != "applied" or row["result_json"] is None:
                raise ValueError("Only an applied file transaction can be undone")
            request = parse_file_transaction_request(json.loads(row["request_json"]))
            if (
                undo.requester != request.requester
                or undo.authority != request.authority
            ):
                raise PermissionError("File undo authority does not match its transaction")
            if request.operation == "edit":
                mutation_kinds = (
                    "stage_checkpoint_restore", "park_edit_postimage",
                    "publish_checkpoint_restore", "remove_undo_backup",
                )
            elif request.operation == "copy":
                mutation_kinds = (
                    (
                        "park_owned_destination", "restore_destination",
                        "remove_undo_quarantine",
                    ) if request.destination.policy == "replace"
                    else ("remove_destination",)
                )
            elif request.operation == "move" and request.destination is not None:
                applied_kinds = tuple(item["kind"] for item in db.execute(
                    "SELECT kind FROM file_transaction_steps "
                    "WHERE transaction_id=? ORDER BY ordinal",
                    (undo.transaction_id,),
                ))
                move_mode = _move_mode_from_step_kinds(applied_kinds)
                if request.destination.policy == "replace":
                    mutation_kinds = (
                        ("restore_source", "restore_destination")
                        if move_mode == "atomic" else (
                            "stage_source_restore", "publish_source_restore",
                            "park_owned_destination", "restore_destination",
                            "remove_undo_quarantine",
                        )
                    )
                else:
                    mutation_kinds = (
                        ("restore_source",) if move_mode == "atomic" else (
                        "stage_source_restore", "publish_source_restore",
                        "remove_owned_destination",
                    )
                    )
            else:
                mutation_kinds = ("restore_source",)
                if request.destination.policy == "replace":
                    mutation_kinds += ("restore_destination",)
            undo_step_kinds = (
                "validate_owned_postimage", *mutation_kinds, "verify_restored"
            )
            for ordinal, kind in enumerate(undo_step_kinds):
                db.execute(
                    """INSERT INTO file_transaction_undo_steps(
                       transaction_id,task_id,ordinal,kind,state,created_at,updated_at)
                       VALUES(?,?,?,?,'planned',?,?)""",
                    (undo.transaction_id, undo.task_id, ordinal, kind, now, now),
                )
            db.execute(
                """UPDATE file_transactions SET
                   state='undo_prepared',undo_id=?,undo_request_key=?,undo_request_json=?,
                   undo_request_sha256=?,undo_created_at=?,updated_at=?
                   WHERE transaction_id=? AND state='applied'""",
                (
                    undo.undo_id, undo.request_key, undo_json, undo.digest,
                    now, now, undo.transaction_id,
                ),
            )
            self._insert_file_transaction_event(
                db, undo.transaction_id, undo.task_id, "applied", "undo_prepared",
                "undo_prepared", {"undo_id": undo.undo_id, "undo_digest": undo.digest}, now,
            )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase='preparing',reconcile_required=0,updated_at=? WHERE goal_id=?""",
                (now, undo.task_id),
            )
            return self._get_file_transaction(db, undo.task_id, undo.transaction_id), True

    def file_transaction_undo_steps(
        self, task_id: str, transaction_id: str
    ) -> list[dict]:
        with self.connect() as db:
            self._file_transaction_record(db, task_id, transaction_id)
            rows = db.execute(
                """SELECT * FROM file_transaction_undo_steps
                   WHERE task_id=? AND transaction_id=? ORDER BY ordinal""",
                (task_id, transaction_id),
            )
            return [self._file_transaction_undo_step_row(row) for row in rows]

    def reauthorize_prepared_file_undo(
        self, task_id: str, transaction_id: str, undo_digest: str
    ) -> dict:
        """Resume a restart-paused undo after the trusted layer revalidates it."""
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            transaction = self._file_transaction_record(db, task_id, transaction_id)
            if transaction["undo_request_sha256"] != undo_digest:
                raise ValueError("File undo request digest does not match")
            if transaction["state"] != "undo_prepared":
                raise ValueError("Only a prepared file undo can be reauthorized")
            task = db.execute(
                "SELECT phase,reconcile_required FROM authorized_tasks WHERE goal_id=?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise KeyError("Unknown task")
            if task["phase"] == "preparing" and not task["reconcile_required"]:
                return self._get_file_transaction(db, task_id, transaction_id)
            if task["phase"] != "paused" or not task["reconcile_required"]:
                raise ValueError("Prepared file undo is not in a restart-paused state")
            db.execute(
                """UPDATE authorized_tasks
                   SET phase='preparing',reconcile_required=0,updated_at=?
                   WHERE goal_id=? AND phase='paused' AND reconcile_required=1""",
                (now, task_id),
            )
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "undo_prepared", "undo_prepared",
                "undo_reauthorized", {"undo_digest": undo_digest}, now,
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (
                    task_id, "preparing",
                    "File undo preparation was reauthorized after restart",
                    self._json_value(
                        {"transaction_id": transaction_id},
                        "File undo reauthorization event",
                    ),
                    now,
                ),
            )
            return self._get_file_transaction(db, task_id, transaction_id)

    def mark_file_undo_executing(
        self, task_id: str, transaction_id: str, undo_digest: str
    ) -> dict:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_transaction_record(db, task_id, transaction_id)
            if row["undo_request_sha256"] != undo_digest:
                raise ValueError("File undo request digest does not match")
            if row["state"] != "undo_prepared":
                result = self._file_transaction_row(row)
                result["execution_claimed"] = False
                return result
            task = db.execute(
                "SELECT phase FROM authorized_tasks WHERE goal_id=?", (task_id,)
            ).fetchone()
            if task is None:
                raise KeyError("Unknown task")
            if task["phase"] != "preparing":
                raise ValueError(f"File undo cannot execute while its task is {task['phase']}")
            undo = parse_file_undo_request(json.loads(row["undo_request_json"]))
            if now > float(row["undo_created_at"]) + undo.timeout_ms / 1000:
                raise ValueError("File undo execution grant expired")
            execution_session = secrets.token_urlsafe(32)
            db.execute(
                """INSERT INTO file_transaction_undo_sessions(
                   transaction_id,task_id,token_sha256,state,created_at,updated_at)
                   VALUES(?,?,?,'active',?,?)""",
                (
                    transaction_id, task_id,
                    self._private_token_sha256(execution_session), now, now,
                ),
            )
            db.execute(
                """UPDATE file_transactions SET state='undoing',updated_at=?
                   WHERE transaction_id=? AND state='undo_prepared'""",
                (now, transaction_id),
            )
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "undo_prepared", "undoing", "undoing",
                {"undo_digest": undo_digest}, now,
            )
            db.execute(
                """UPDATE authorized_tasks SET phase='executing',updated_at=? WHERE goal_id=?""",
                (now, task_id),
            )
            result = self._get_file_transaction(db, task_id, transaction_id)
            result["execution_claimed"] = True
            result["execution_session"] = execution_session
            return result

    def mark_file_undo_step_ready(
        self, task_id: str, transaction_id: str, ordinal: int,
        undo_digest: str, execution_session: str,
    ) -> dict:
        self._validate_private_token(execution_session, "File undo execution session")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_file_undo_execution_authority(
                db, task_id, transaction_id, undo_digest, execution_session, now
            )
            row = self._file_transaction_undo_step_record(
                db, task_id, transaction_id, ordinal
            )
            if row["state"] == "ready":
                step_token = secrets.token_urlsafe(32)
                changed = db.execute(
                    """UPDATE file_transaction_undo_step_permits
                       SET token_sha256=?,state='issued',updated_at=?
                       WHERE transaction_id=? AND ordinal=? AND state='issued'""",
                    (
                        self._private_token_sha256(step_token), now,
                        transaction_id, ordinal,
                    ),
                )
                if changed.rowcount != 1:
                    raise ValueError("File undo ready step lacks an issued permit")
                result = self._file_transaction_undo_step_row(row)
                result.update({"permit_claimed": True, "step_token": step_token})
                return result
            if row["state"] != "planned":
                raise ValueError("File undo step cannot transition to ready")
            incomplete = db.execute(
                """SELECT 1 FROM file_transaction_undo_steps
                   WHERE transaction_id=? AND ordinal<? AND state!='applied' LIMIT 1""",
                (transaction_id, ordinal),
            ).fetchone()
            if incomplete is not None:
                raise ValueError("All previous file undo steps must be applied")
            step_token = secrets.token_urlsafe(32)
            db.execute(
                """INSERT INTO file_transaction_undo_step_permits(
                   transaction_id,task_id,ordinal,token_sha256,state,created_at,updated_at)
                   VALUES(?,?,?,?,'issued',?,?)""",
                (
                    transaction_id, task_id, ordinal,
                    self._private_token_sha256(step_token), now, now,
                ),
            )
            db.execute(
                """UPDATE file_transaction_undo_steps SET state='ready',updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='planned'""",
                (now, transaction_id, ordinal),
            )
            result = self._file_transaction_undo_step_row(
                self._file_transaction_undo_step_record(db, task_id, transaction_id, ordinal)
            )
            result.update({"permit_claimed": True, "step_token": step_token})
            return result

    def permit_file_undo_step(
        self, task_id: str, transaction_id: str, ordinal: int,
        undo_digest: str, execution_session: str, step_token: str,
    ) -> dict:
        self._validate_private_token(execution_session, "File undo execution session")
        self._validate_private_token(step_token, "File undo step token")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_file_undo_execution_authority(
                db, task_id, transaction_id, undo_digest, execution_session, now
            )
            row = self._file_transaction_undo_step_record(
                db, task_id, transaction_id, ordinal
            )
            permit = db.execute(
                """SELECT token_sha256,state FROM file_transaction_undo_step_permits
                   WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                (task_id, transaction_id, ordinal),
            ).fetchone()
            if permit is None or permit["state"] != "issued":
                raise ValueError("File undo step token is absent or consumed")
            if not hmac.compare_digest(
                permit["token_sha256"], self._private_token_sha256(step_token)
            ):
                raise ValueError("File undo step token does not match")
            if row["state"] != "ready":
                raise ValueError("File undo step must be ready before it can run")
            if row["kind"] == "remove_undo_backup":
                published = db.execute(
                    """SELECT receipt_json FROM file_transaction_undo_steps
                       WHERE transaction_id=? AND kind='publish_checkpoint_restore'
                         AND state='applied'""",
                    (transaction_id,),
                ).fetchone()
                if published is None or published["receipt_json"] is None:
                    raise ValueError(
                        "Undo backup removal requires a durable publish_checkpoint_restore receipt"
                    )
            if row["kind"] == "remove_undo_quarantine":
                restored = db.execute(
                    """SELECT receipt_json FROM file_transaction_undo_steps
                       WHERE transaction_id=? AND kind='restore_destination'
                         AND state='applied'""",
                    (transaction_id,),
                ).fetchone()
                if restored is None or restored["receipt_json"] is None:
                    raise ValueError(
                        "Undo quarantine removal requires durable restore_destination evidence"
                    )
            db.execute(
                """UPDATE file_transaction_undo_steps SET state='running',updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='ready'""",
                (now, transaction_id, ordinal),
            )
            db.execute(
                """UPDATE file_transaction_undo_step_permits SET state='consumed',updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='issued'""",
                (now, transaction_id, ordinal),
            )
            return self._file_transaction_undo_step_row(
                self._file_transaction_undo_step_record(db, task_id, transaction_id, ordinal)
            )

    def complete_file_undo_step(
        self, task_id: str, transaction_id: str, ordinal: int,
        undo_digest: str, execution_session: str, step_token: str, payload: dict,
    ) -> tuple[dict, bool]:
        self._validate_private_token(execution_session, "File undo execution session")
        self._validate_private_token(step_token, "File undo step token")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            transaction_row = self._file_transaction_record(db, task_id, transaction_id)
            self._require_file_undo_session(
                db, transaction_row, undo_digest, execution_session,
                allowed_states={"active", "completed"},
            )
            row = self._file_transaction_undo_step_record(
                db, task_id, transaction_id, ordinal
            )
            permit = db.execute(
                """SELECT token_sha256,state FROM file_transaction_undo_step_permits
                   WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                (task_id, transaction_id, ordinal),
            ).fetchone()
            if permit is None or permit["state"] != "consumed" or not hmac.compare_digest(
                permit["token_sha256"], self._private_token_sha256(step_token)
            ):
                raise ValueError("File undo step token does not authorize a receipt")
            request = parse_file_transaction_request(json.loads(transaction_row["request_json"]))
            undo = parse_file_undo_request(json.loads(transaction_row["undo_request_json"]))
            applied = parse_file_transaction_receipt(
                json.loads(transaction_row["result_json"]), request
            )
            receipt = parse_file_undo_step_receipt(
                payload, undo, request, applied, ordinal=ordinal, step_kind=row["kind"]
            )
            if request.operation == "edit" and row["kind"] in {
                "park_edit_postimage", "publish_checkpoint_restore",
                "remove_undo_backup", "verify_restored",
            }:
                prior_kind = {
                    "park_edit_postimage": "stage_checkpoint_restore",
                    "publish_checkpoint_restore": "park_edit_postimage",
                    "remove_undo_backup": "publish_checkpoint_restore",
                    "verify_restored": "remove_undo_backup",
                }[row["kind"]]
                prior = db.execute(
                    """SELECT receipt_json FROM file_transaction_undo_steps
                       WHERE transaction_id=? AND kind=? AND state='applied'""",
                    (transaction_id, prior_kind),
                ).fetchone()
                if prior is None or prior["receipt_json"] is None:
                    raise ValueError(f"{row['kind']} requires durable {prior_kind} evidence")
                prior_evidence = json.loads(prior["receipt_json"])["evidence"]
                evidence = receipt["evidence"]
                continuity = (
                    evidence["staged"] == prior_evidence["staged"]
                    if row["kind"] == "park_edit_postimage" else
                    evidence["source"] == prior_evidence[
                        "staged" if row["kind"] == "publish_checkpoint_restore" else "source"
                    ]
                )
                if row["kind"] == "publish_checkpoint_restore":
                    continuity = continuity and evidence["backup"] == prior_evidence["backup"]
                if not continuity:
                    raise ValueError(f"{row['kind']} does not match its durable predecessor")
            if (
                request.destination is not None
                and request.destination.policy == "replace"
                and row["kind"] != "validate_owned_postimage"
            ):
                prior_row = db.execute(
                    """SELECT receipt_json FROM file_transaction_undo_steps
                       WHERE transaction_id=? AND ordinal=? AND state='applied'""",
                    (transaction_id, ordinal - 1),
                ).fetchone()
                if prior_row is None or prior_row["receipt_json"] is None:
                    raise ValueError(
                        f"{row['kind']} requires its durable predecessor"
                    )
                prior = json.loads(prior_row["receipt_json"])["evidence"]
                current = receipt["evidence"]
                if row["kind"] == "stage_source_restore":
                    continuity = all(current[key] == prior[key] for key in (
                        "source", "destination", "backup", "quarantine",
                    ))
                elif row["kind"] == "publish_source_restore":
                    continuity = (
                        current["source"] == prior["staged"]
                        and all(current[key] == prior[key] for key in (
                            "destination", "backup", "quarantine",
                        ))
                    )
                elif row["kind"] == "park_owned_destination":
                    continuity = (
                        current["source"] == prior["source"]
                        and current["backup"] == prior["backup"]
                        and current["quarantine"] == prior["destination"]
                    )
                elif row["kind"] == "restore_source":
                    continuity = (
                        prior["destination"] == current["source"]
                        and current["backup"] == prior["backup"]
                    )
                elif row["kind"] == "restore_destination":
                    continuity = (
                        current["source"] == prior["source"]
                        and current["destination"] == prior["backup"]
                        and current["quarantine"] == prior["quarantine"]
                    )
                elif row["kind"] == "remove_undo_quarantine":
                    continuity = (
                        current["source"] == prior["source"]
                        and current["destination"] == prior["destination"]
                        and current["backup"] is None
                        and current["quarantine"] is None
                    )
                else:
                    continuity = current == prior
                if not continuity:
                    raise ValueError(
                        f"{row['kind']} does not match its durable predecessor"
                    )
            if (
                request.operation == "move"
                and request.destination is not None
                and request.destination.policy == "refuse"
                and row["kind"] in {
                "remove_owned_destination", "verify_restored",
                }
            ):
                apply_kinds = tuple(item["kind"] for item in db.execute(
                    "SELECT kind FROM file_transaction_steps "
                    "WHERE transaction_id=? ORDER BY ordinal",
                    (transaction_id,),
                ))
                move_mode = _move_mode_from_step_kinds(apply_kinds)
                restore_kind = (
                    "restore_source" if move_mode == "atomic"
                    else "publish_source_restore"
                )
                published = db.execute(
                    """SELECT receipt_json FROM file_transaction_undo_steps
                       WHERE transaction_id=? AND kind=? AND state='applied'""",
                    (transaction_id, restore_kind),
                ).fetchone()
                if published is None or published["receipt_json"] is None:
                    raise ValueError(
                        "Move undo cleanup requires durable restored source evidence"
                    )
                published_source = json.loads(
                    published["receipt_json"]
                )["evidence"]["source"]
                if receipt["evidence"]["source"] != published_source:
                    raise ValueError(
                        "Move undo restored source does not match its durable restore evidence"
                    )
            if request.operation == "edit" and row["kind"] == "verify_restored":
                restored = db.execute(
                    """SELECT receipt_json FROM file_transaction_undo_steps
                       WHERE transaction_id=? AND kind='publish_checkpoint_restore'
                         AND state='applied'""",
                    (transaction_id,),
                ).fetchone()
                if restored is None or restored["receipt_json"] is None:
                    raise ValueError(
                        "Edit undo verification requires a durable publish receipt"
                    )
                restored_source = json.loads(
                    restored["receipt_json"]
                )["evidence"]["source"]
                if receipt["evidence"]["source"] != restored_source:
                    raise ValueError(
                        "Edit undo restored source does not match its durable publish receipt"
                    )
            receipt_json = self._json_value(receipt, "File undo step receipt")
            receipt_sha256 = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            completed_state = (
                "failed" if receipt["verification"] == "CONFLICT" else "applied"
            )
            if row["state"] in {"applied", "failed"}:
                if row["receipt_sha256"] != receipt_sha256:
                    raise ValueError("File undo step receipt conflicts with durable receipt")
                return self._file_transaction_undo_step_row(row), False
            if row["state"] != "running":
                raise ValueError("Only a running file undo step can complete")
            db.execute(
                """UPDATE file_transaction_undo_steps SET state=?,
                   receipt_json=?,receipt_sha256=?,updated_at=?
                   WHERE transaction_id=? AND ordinal=? AND state='running'""",
                (
                    completed_state, receipt_json, receipt_sha256, now,
                    transaction_id, ordinal,
                ),
            )
            return self._file_transaction_undo_step_row(
                self._file_transaction_undo_step_record(db, task_id, transaction_id, ordinal)
            ), True

    def record_file_undo_receipt(
        self,
        task_id: str,
        transaction_id: str,
        execution_session: str,
        payload: dict,
    ) -> tuple[dict, bool]:
        self._validate_private_token(execution_session, "File undo execution session")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_transaction_record(db, task_id, transaction_id)
            if row["undo_request_json"] is None:
                raise ValueError("File undo is not prepared")
            session = db.execute(
                """SELECT token_sha256,state FROM file_transaction_undo_sessions
                   WHERE task_id=? AND transaction_id=?""",
                (task_id, transaction_id),
            ).fetchone()
            if session is None or session["state"] not in {"active", "completed"}:
                raise ValueError("File undo execution session is not active")
            if not hmac.compare_digest(
                session["token_sha256"], self._private_token_sha256(execution_session)
            ):
                raise ValueError("File undo execution session does not match")
            request = parse_file_transaction_request(json.loads(row["request_json"]))
            undo = parse_file_undo_request(json.loads(row["undo_request_json"]))
            receipt = parse_file_undo_receipt(payload, undo, request)
            receipt_json = self._json_value(receipt.to_public_dict(), "File undo receipt")
            receipt_sha256 = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if row["undo_receipt_json"] is not None:
                if row["undo_receipt_sha256"] != receipt_sha256:
                    raise ValueError("File undo receipt conflicts with durable receipt")
                return self._file_transaction_row(row), False
            if row["state"] != "undoing":
                raise ValueError("File undo is not awaiting a receipt")
            undo_steps = list(db.execute(
                """SELECT ordinal,kind,state,receipt_json
                   FROM file_transaction_undo_steps
                   WHERE transaction_id=? ORDER BY ordinal""",
                (transaction_id,),
            ))
            if receipt.effect_state == "undone":
                if not undo_steps or any(step["state"] != "applied" for step in undo_steps):
                    raise ValueError("All file undo steps must be applied")
                verification_step = undo_steps[-1]
                if (
                    verification_step["kind"] != "verify_restored"
                    or verification_step["receipt_json"] is None
                ):
                    raise ValueError(
                        "Undone receipt requires durable verify_restored evidence"
                    )
                verification_evidence = json.loads(
                    verification_step["receipt_json"]
                )["evidence"]
                if request.operation == "edit":
                    verification_evidence = {
                        "source": verification_evidence["source"],
                        "destination": None,
                    }
                elif (
                    request.destination is not None
                    and request.destination.policy == "replace"
                ):
                    if (
                        verification_evidence.get("backup") is not None
                        or verification_evidence.get("quarantine") is not None
                    ):
                        raise ValueError(
                            "Undone replace receipt requires clean recovery artifacts"
                        )
                    verification_evidence = {
                        "source": verification_evidence["source"],
                        "destination": verification_evidence["destination"],
                    }
                claimed_postconditions = {
                    "source": (
                        None
                        if receipt.source_postcondition is None
                        else receipt.source_postcondition.to_public_dict()
                    ),
                    "destination": (
                        None
                        if receipt.destination_postcondition is None
                        else receipt.destination_postcondition.to_public_dict()
                    ),
                }
                if verification_evidence != claimed_postconditions:
                    raise ValueError(
                        "Undone receipt does not match durable verify_restored evidence"
                    )
            elif receipt.effect_state == "undo_conflict":
                if (
                    not undo_steps
                    or undo_steps[0]["kind"] != "validate_owned_postimage"
                    or undo_steps[0]["state"] != "failed"
                    or undo_steps[0]["receipt_json"] is None
                    or any(step["state"] != "planned" for step in undo_steps[1:])
                ):
                    raise ValueError(
                        "Undo conflict requires a failed ownership check before mutation"
                    )
                conflict_step = json.loads(undo_steps[0]["receipt_json"])
                conflict_evidence = conflict_step.get("evidence", {})
                if (
                    conflict_step.get("verification") != "CONFLICT"
                    or conflict_evidence.get("source")
                    != (
                        None if receipt.source_postcondition is None
                        else receipt.source_postcondition.to_public_dict()
                    )
                    or (
                        None if request.operation == "edit"
                        else conflict_evidence.get("destination")
                    )
                    != (
                        None if receipt.destination_postcondition is None
                        else receipt.destination_postcondition.to_public_dict()
                    )
                    or (
                        request.operation == "edit"
                        and (conflict_evidence.get("staged") is not None
                             or conflict_evidence.get("backup") is not None)
                    )
                ):
                    raise ValueError(
                        "Undo conflict receipt does not match the observed conflict"
                    )
            elif receipt.effect_state == "failed":
                if any(
                    step["ordinal"] > 0
                    and step["state"] in {"running", "applied", "uncertain"}
                    for step in undo_steps
                ):
                    raise ValueError(
                        "Failed undo cannot follow a consequential undo step"
                    )
            elif receipt.effect_state == "uncertain":
                if not any(
                    step["ordinal"] > 0
                    and step["state"] in {"running", "applied", "uncertain"}
                    for step in undo_steps
                ):
                    raise ValueError(
                        "Uncertain undo requires a consequential undo step"
                    )
            db.execute(
                """UPDATE file_transactions SET state=?,undo_receipt_json=?,
                   undo_receipt_sha256=?,updated_at=? WHERE transaction_id=? AND state='undoing'""",
                (receipt.effect_state, receipt_json, receipt_sha256, now, transaction_id),
            )
            db.execute(
                """UPDATE file_transaction_undo_sessions SET state='completed',updated_at=?
                   WHERE transaction_id=? AND state='active'""",
                (now, transaction_id),
            )
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "undoing", receipt.effect_state,
                "undo_receipt", {
                    "verification": receipt.verification,
                    "error_code": receipt.error_code,
                }, now,
            )
            db.execute(
                """UPDATE authorized_tasks SET phase=?,reconcile_required=?,updated_at=?
                   WHERE goal_id=?""",
                (
                    receipt.task_phase,
                    int(receipt.effect_state in {"undo_conflict", "uncertain"}),
                    now, task_id,
                ),
            )
            return self._get_file_transaction(db, task_id, transaction_id), True

    def record_file_transaction_checkpoint(
        self,
        task_id: str,
        transaction_id: str,
        step_ordinal: int,
        request_digest: str,
        execution_session: str,
        step_token: str,
        checkpoint_id: str,
        metadata: dict,
        storage_ref: str,
    ) -> tuple[dict, bool]:
        self._validate_private_token(execution_session, "File transaction execution session")
        self._validate_private_token(step_token, "File transaction step token")
        if not isinstance(checkpoint_id, str) or _REQUEST_KEY.fullmatch(checkpoint_id) is None:
            raise ValueError("File transaction checkpoint ID is invalid")
        if not isinstance(metadata, dict) or set(metadata) != {
            "schema_version", "transaction_id", "task_id", "request_digest",
            "step_ordinal", "role", "root_id", "document_ref", "file",
            "storage_sha256",
        }:
            raise ValueError("File transaction checkpoint metadata fields are invalid")
        if (
            not isinstance(storage_ref, str)
            or re.fullmatch(r"[0-9a-f]{32}/[0-9a-f]{64}\.bin", storage_ref) is None
        ):
            raise ValueError("File transaction checkpoint storage reference is invalid")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            transaction = self._require_file_transaction_session(
                db, task_id, transaction_id, request_digest, execution_session,
                allowed_session_states={"active", "completed"},
            )
            step = self._file_transaction_step_record(
                db, task_id, transaction_id, step_ordinal
            )
            permit = db.execute(
                """SELECT token_sha256,state FROM file_transaction_step_permits
                   WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                (task_id, transaction_id, step_ordinal),
            ).fetchone()
            if (
                permit is None
                or permit["state"] != "consumed"
                or not hmac.compare_digest(
                    permit["token_sha256"], self._private_token_sha256(step_token)
                )
            ):
                raise ValueError("File transaction step token does not authorize checkpointing")
            request = parse_file_transaction_request(json.loads(transaction["request_json"]))
            expected_role = {
                "checkpoint_source": "source_preimage",
                "checkpoint_destination": "destination_preimage",
            }.get(step["kind"])
            if expected_role is None:
                raise ValueError("Only a checkpoint step can record checkpoint bytes")
            expected_fact = request.source.precondition.to_public_dict()
            expected_root_id = request.source.root_id
            expected_document_ref = request.source.document_ref
            if step["kind"] == "checkpoint_destination":
                if (
                    request.destination is None
                    or request.destination.precondition.file is None
                ):
                    raise ValueError("Destination checkpoint lacks an exact precondition")
                expected_fact = request.destination.precondition.file.to_public_dict()
                expected_root_id = request.destination.root_id
                expected_document_ref = request.destination.document_ref
            expected_checkpoint_id = "checkpoint:" + hashlib.sha256(
                f"{transaction_id}:{expected_role}".encode("utf-8")
            ).hexdigest()[:32]
            expected_storage_ref = (
                hashlib.sha256(transaction_id.encode("utf-8")).hexdigest()[:32]
                + "/"
                + hashlib.sha256(expected_checkpoint_id.encode("utf-8")).hexdigest()
                + ".bin"
            )
            if checkpoint_id != expected_checkpoint_id or storage_ref != expected_storage_ref:
                raise ValueError("File transaction checkpoint location is not server-derived")
            if (
                metadata["schema_version"] != "herizon.files.checkpoint/v1"
                or metadata["transaction_id"] != transaction_id
                or metadata["task_id"] != task_id
                or metadata["request_digest"] != request_digest
                or metadata["step_ordinal"] != step_ordinal
                or metadata["role"] != expected_role
                or metadata["root_id"] != expected_root_id
                or metadata["document_ref"] != expected_document_ref
                or metadata["file"] != expected_fact
                or metadata["storage_sha256"] != expected_fact["sha256"]
            ):
                raise ValueError(
                    "File transaction checkpoint metadata does not match its authorized preimage"
                )
            metadata_json = self._json_value(
                metadata, "File transaction checkpoint metadata"
            )
            metadata_sha256 = hashlib.sha256(metadata_json.encode("utf-8")).hexdigest()
            existing = db.execute(
                "SELECT * FROM file_transaction_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            if existing is not None:
                if (
                    existing["task_id"] == task_id
                    and existing["transaction_id"] == transaction_id
                    and existing["step_ordinal"] == step_ordinal
                    and existing["role"] == expected_role
                    and existing["metadata_sha256"] == metadata_sha256
                    and existing["storage_ref"] == storage_ref
                ):
                    return self._file_transaction_checkpoint_public(existing), False
                raise ValueError("File transaction checkpoint is already bound to different work")
            if step["state"] != "running":
                raise ValueError("Checkpoint can only be recorded by a running step")
            db.execute(
                """INSERT INTO file_transaction_checkpoints(
                   checkpoint_id,transaction_id,task_id,step_ordinal,role,state,
                   metadata_json,metadata_sha256,storage_ref,created_at)
                   VALUES(?,?,?,?,?,'verified',?,?,?,?)""",
                (
                    checkpoint_id, transaction_id, task_id, step_ordinal, expected_role,
                    metadata_json, metadata_sha256, storage_ref, now,
                ),
            )
            row = db.execute(
                "SELECT * FROM file_transaction_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            return self._file_transaction_checkpoint_public(row), True

    def file_transaction_checkpoints(
        self, task_id: str, transaction_id: str
    ) -> list[dict]:
        with self.connect() as db:
            self._file_transaction_record(db, task_id, transaction_id)
            rows = db.execute(
                """SELECT * FROM file_transaction_checkpoints
                   WHERE task_id=? AND transaction_id=? ORDER BY created_at,checkpoint_id""",
                (task_id, transaction_id),
            )
            return [self._file_transaction_checkpoint_public(row) for row in rows]

    def file_undo_checkpoint_material(
        self,
        *,
        task_id: str,
        transaction_id: str,
        step_ordinal: int,
        undo_digest: str,
        execution_session: str,
        step_token: str,
    ) -> dict:
        """Return one edit preimage only to an active, unconsumed staging permit."""
        try:
            self._validate_private_token(
                execution_session, "File undo execution session"
            )
            self._validate_private_token(step_token, "File undo step token")
            with self.connect() as db:
                db.execute("BEGIN")
                transaction = self._file_transaction_record(
                    db, task_id, transaction_id
                )
                if transaction["state"] != "undoing":
                    raise ValueError("invalid transaction state")
                request = parse_file_transaction_request(
                    json.loads(transaction["request_json"])
                )
                if request.operation != "edit":
                    raise ValueError("invalid checkpoint operation")
                if (
                    transaction["undo_request_sha256"] != undo_digest
                    or not hmac.compare_digest(
                        transaction["undo_request_sha256"], undo_digest
                    )
                ):
                    raise ValueError("invalid undo digest")
                session = db.execute(
                    """SELECT token_sha256,state FROM file_transaction_undo_sessions
                       WHERE task_id=? AND transaction_id=?""",
                    (task_id, transaction_id),
                ).fetchone()
                if (
                    session is None
                    or session["state"] != "active"
                    or not hmac.compare_digest(
                        session["token_sha256"],
                        self._private_token_sha256(execution_session),
                    )
                ):
                    raise ValueError("invalid undo session")
                step = db.execute(
                    """SELECT kind,state FROM file_transaction_undo_steps
                       WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                    (task_id, transaction_id, step_ordinal),
                ).fetchone()
                permit = db.execute(
                    """SELECT token_sha256,state
                       FROM file_transaction_undo_step_permits
                       WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                    (task_id, transaction_id, step_ordinal),
                ).fetchone()
                if (
                    step is None
                    or step["kind"] != "stage_checkpoint_restore"
                    or step["state"] != "ready"
                    or permit is None
                    or permit["state"] != "issued"
                    or not hmac.compare_digest(
                        permit["token_sha256"],
                        self._private_token_sha256(step_token),
                    )
                ):
                    raise ValueError("invalid checkpoint staging permit")
                checkpoints = list(db.execute(
                    """SELECT * FROM file_transaction_checkpoints
                       WHERE task_id=? AND transaction_id=? AND role='source_preimage'""",
                    (task_id, transaction_id),
                ))
                if len(checkpoints) != 1:
                    raise ValueError("invalid checkpoint count")
                checkpoint = checkpoints[0]
                metadata = json.loads(checkpoint["metadata_json"])
                expected_metadata = {
                    "schema_version": "herizon.files.checkpoint/v1",
                    "transaction_id": transaction_id,
                    "task_id": task_id,
                    "request_digest": transaction["request_sha256"],
                    "step_ordinal": checkpoint["step_ordinal"],
                    "role": "source_preimage",
                    "root_id": request.source.root_id,
                    "document_ref": request.source.document_ref,
                    "file": request.source.precondition.to_public_dict(),
                    "storage_sha256": request.source.precondition.sha256,
                }
                expected_checkpoint_id = "checkpoint:" + hashlib.sha256(
                    f"{transaction_id}:source_preimage".encode("utf-8")
                ).hexdigest()[:32]
                expected_storage_ref = (
                    hashlib.sha256(transaction_id.encode("utf-8")).hexdigest()[:32]
                    + "/"
                    + hashlib.sha256(expected_checkpoint_id.encode("utf-8")).hexdigest()
                    + ".bin"
                )
                expected_metadata_json = self._json_value(
                    expected_metadata, "File undo checkpoint metadata"
                )
                if (
                    checkpoint["state"] != "verified"
                    or checkpoint["role"] != "source_preimage"
                    or checkpoint["task_id"] != task_id
                    or checkpoint["transaction_id"] != transaction_id
                    or checkpoint["step_ordinal"] != 1
                    or checkpoint["checkpoint_id"] != expected_checkpoint_id
                    or checkpoint["storage_ref"] != expected_storage_ref
                    or checkpoint["metadata_json"] != expected_metadata_json
                    or metadata != expected_metadata
                    or checkpoint["metadata_sha256"] != hashlib.sha256(
                        expected_metadata_json.encode("utf-8")
                    ).hexdigest()
                ):
                    raise ValueError("invalid checkpoint lineage")
                return {
                    "checkpoint_id": checkpoint["checkpoint_id"],
                    "role": checkpoint["role"],
                    "state": checkpoint["state"],
                    "metadata": metadata,
                    "storage_ref": checkpoint["storage_ref"],
                }
        except Exception as exc:
            raise ValueError("Undo checkpoint material is unavailable") from exc

    def prepare_file_recovery(
        self, proposal: dict, recovery: dict, recovery_digest: str
    ) -> tuple[dict, bool]:
        if not isinstance(proposal, dict) or not isinstance(recovery, dict):
            raise TypeError("File recovery proposal and record must be objects")
        if file_recovery_record_digest(recovery) != recovery_digest:
            raise ValueError("File recovery digest does not match its record")
        proposal_json = self._json_value(proposal, "File recovery proposal")
        proposal_digest = hashlib.sha256(proposal_json.encode("utf-8")).hexdigest()
        recovery_json = self._json_value(recovery, "File recovery record")
        now = time.time()
        task_id = recovery["task_id"]
        transaction_id = recovery["transaction_id"]
        recovery_id = recovery["recovery_id"]
        anchor_digest = recovery["anchor_digest"]
        request_key = proposal.get("request_key")
        if not isinstance(request_key, str) or _REQUEST_KEY.fullmatch(request_key) is None:
            raise ValueError("File recovery request key is invalid")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            transaction = self._file_transaction_record(db, task_id, transaction_id)
            if transaction["state"] != "uncertain":
                raise ValueError("Only an uncertain transaction can prepare recovery")
            request = parse_file_transaction_request(json.loads(transaction["request_json"]))
            proposal_lineage = (
                proposal.get("task_id"), proposal.get("transaction_id"), proposal.get("intent")
            )
            if proposal_lineage != (task_id, transaction_id, recovery["intent"]):
                raise ValueError("File recovery proposal lineage does not match")
            destination_policy = (
                "none" if request.destination is None else request.destination.policy
            )
            if (
                recovery["request_digest"] != transaction["request_sha256"]
                or recovery["operation"] != request.operation
                or recovery["destination_policy"] != destination_policy
            ):
                raise ValueError("File recovery transaction lineage does not match")
            if recovery["mode"] == "undo":
                if transaction["undo_request_json"] is None:
                    raise ValueError("File recovery undo lineage is unavailable")
                undo = parse_file_undo_request(json.loads(transaction["undo_request_json"]))
                if recovery["undo_digest"] != undo.digest:
                    raise ValueError("File recovery undo digest does not match")
            elif recovery["undo_digest"] is not None:
                raise ValueError("Apply recovery cannot carry undo lineage")
            anchor = db.execute(
                """SELECT id,payload_sha256,payload_json FROM file_transaction_events
                   WHERE task_id=? AND transaction_id=? AND kind='reconciliation_observed'
                   ORDER BY id DESC LIMIT 1""",
                (task_id, transaction_id),
            ).fetchone()
            if anchor is None or anchor["payload_sha256"] != anchor_digest:
                raise ValueError("File recovery anchor is no longer current")
            anchor_payload = json.loads(anchor["payload_json"])
            if anchor_payload.get("mode") != recovery["mode"]:
                raise ValueError("File recovery mode does not match its anchor")
            existing = db.execute(
                """SELECT * FROM file_transaction_recoveries
                   WHERE request_key=? OR (transaction_id=? AND anchor_digest=?)
                   ORDER BY created_at LIMIT 1""",
                (request_key, transaction_id, anchor_digest),
            ).fetchone()
            if existing is not None:
                if (
                    existing["recovery_id"] == recovery_id
                    and existing["proposal_sha256"] == proposal_digest
                    and existing["recovery_sha256"] == recovery_digest
                    and existing["recovery_json"] == recovery_json
                ):
                    if existing["state"] == "prepared":
                        db.execute(
                            """UPDATE file_transaction_recoveries
                               SET execution_expires_at=?,updated_at=? WHERE recovery_id=?""",
                            (now + int(proposal["timeout_ms"]) / 1000, now, recovery_id),
                        )
                        existing = self._file_recovery_record(db, task_id, recovery_id)
                        db.execute(
                            """UPDATE authorized_tasks SET phase='preparing',reconcile_required=1,
                               updated_at=? WHERE goal_id=?""", (now, task_id)
                        )
                    return self._file_recovery_row(existing), False
                raise ValueError("File recovery anchor is already bound to different work")
            db.execute(
                """INSERT INTO file_transaction_recoveries(
                   recovery_id,task_id,transaction_id,request_key,proposal_json,proposal_sha256,
                   anchor_digest,recovery_json,recovery_sha256,state,execution_expires_at,
                   created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,'prepared',?,?,?)""",
                (recovery_id, task_id, transaction_id, request_key, proposal_json,
                 proposal_digest, anchor_digest, recovery_json, recovery_digest,
                 now + int(proposal["timeout_ms"]) / 1000, now, now),
            )
            for ordinal, step in enumerate(recovery["steps"]):
                step_json = self._json_value(step, "File recovery step")
                db.execute(
                    """INSERT INTO file_transaction_recovery_steps(
                       recovery_id,task_id,transaction_id,ordinal,kind,step_json,step_sha256,
                       state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'planned',?,?)""",
                    (recovery_id, task_id, transaction_id, ordinal, step["kind"], step_json,
                     hashlib.sha256(step_json.encode("utf-8")).hexdigest(), now, now),
                )
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "uncertain", "uncertain", "recovery_prepared",
                {"recovery_id": recovery_id, "anchor_digest": anchor_digest,
                 "recovery_digest": recovery_digest, "mode": recovery["mode"],
                 "intent": recovery["intent"]}, now,
            )
            db.execute(
                """UPDATE authorized_tasks SET phase='preparing',reconcile_required=1,updated_at=?
                   WHERE goal_id=?""", (now, task_id),
            )
            return self._get_file_recovery(db, task_id, recovery_id), True

    def get_file_recovery(self, task_id: str, recovery_id: str) -> dict:
        with self.connect() as db:
            return self._get_file_recovery(db, task_id, recovery_id)

    def file_recoveries(self, task_id: str, transaction_id: str) -> list[dict]:
        with self.connect() as db:
            self._file_transaction_record(db, task_id, transaction_id)
            return [self._file_recovery_row(row) for row in db.execute(
                """SELECT * FROM file_transaction_recoveries
                   WHERE task_id=? AND transaction_id=? ORDER BY created_at,recovery_id""",
                (task_id, transaction_id),
            )]

    def file_recovery_steps(self, task_id: str, recovery_id: str) -> list[dict]:
        with self.connect() as db:
            self._file_recovery_record(db, task_id, recovery_id)
            return [self._file_recovery_step_row(row) for row in db.execute(
                """SELECT * FROM file_transaction_recovery_steps
                   WHERE task_id=? AND recovery_id=? ORDER BY ordinal""",
                (task_id, recovery_id),
            )]

    def file_recovery_checkpoint_material(
        self, *, task_id: str, transaction_id: str, recovery_id: str, ordinal: int,
        recovery_digest: str, execution_session: str, step_token: str,
    ) -> dict:
        self._validate_private_token(step_token, "File recovery step token")
        now = time.time()
        with self.connect() as db:
            recovery = self._require_file_recovery_session(
                db, task_id, transaction_id, recovery_id, recovery_digest,
                execution_session, {"active"}
            )
            if now > float(recovery["execution_expires_at"]):
                raise ValueError("File recovery execution grant expired")
            step = self._file_recovery_step_record(db, task_id, recovery_id, ordinal)
            permit = db.execute(
                """SELECT token_sha256,state FROM file_transaction_recovery_step_permits
                   WHERE recovery_id=? AND ordinal=?""", (recovery_id, ordinal)
            ).fetchone()
            if (
                step["state"] != "ready" or permit is None or permit["state"] != "issued"
                or not hmac.compare_digest(
                    permit["token_sha256"], self._private_token_sha256(step_token)
                )
            ):
                raise ValueError("File recovery material requires its exact issued permit")
            planned = json.loads(step["step_json"])
            material = planned.get("material") if planned.get("kind") == "stage_recovery_material" else None
            if not isinstance(material, dict) or material.get("kind") != "content":
                raise ValueError("File recovery step does not authorize checkpoint material")
            checkpoint = db.execute(
                """SELECT * FROM file_transaction_checkpoints
                   WHERE task_id=? AND transaction_id=? AND role='source_preimage'
                     AND state='verified'""",
                (task_id, recovery["transaction_id"]),
            ).fetchone()
            if checkpoint is None:
                raise ValueError("Verified source checkpoint material is unavailable")
            transaction = self._file_transaction_record(
                db, task_id, recovery["transaction_id"]
            )
            request = parse_file_transaction_request(
                json.loads(transaction["request_json"])
            )
            metadata = json.loads(checkpoint["metadata_json"])
            fact = metadata.get("file") if isinstance(metadata, dict) else None
            checkpoint_step = db.execute(
                """SELECT kind,state,receipt_json,receipt_sha256
                   FROM file_transaction_steps
                   WHERE task_id=? AND transaction_id=? AND ordinal=?""",
                (task_id, recovery["transaction_id"], checkpoint["step_ordinal"]),
            ).fetchone()
            expected_checkpoint_id = "checkpoint:" + hashlib.sha256(
                f"{recovery['transaction_id']}:source_preimage".encode("utf-8")
            ).hexdigest()[:32]
            expected_storage_ref = (
                hashlib.sha256(recovery["transaction_id"].encode("utf-8")).hexdigest()[:32]
                + "/"
                + hashlib.sha256(expected_checkpoint_id.encode("utf-8")).hexdigest()
                + ".bin"
            )
            expected_metadata = {
                "schema_version": "herizon.files.checkpoint/v1",
                "transaction_id": recovery["transaction_id"],
                "task_id": task_id,
                "request_digest": transaction["request_sha256"],
                "step_ordinal": checkpoint["step_ordinal"],
                "role": "source_preimage",
                "root_id": request.source.root_id,
                "document_ref": request.source.document_ref,
                "file": request.source.precondition.to_public_dict(),
                "storage_sha256": request.source.precondition.sha256,
            }
            checkpoint_receipt = (
                None if checkpoint_step is None or checkpoint_step["receipt_json"] is None
                else json.loads(checkpoint_step["receipt_json"])
            )
            if (
                not isinstance(fact, dict)
                or fact.get("sha256") != material.get("sha256")
                or fact.get("bytes") != material.get("bytes")
                or metadata.get("storage_sha256") != material.get("sha256")
                or checkpoint["state"] != "verified"
                or checkpoint["checkpoint_id"] != expected_checkpoint_id
                or checkpoint["storage_ref"] != expected_storage_ref
                or metadata != expected_metadata
                or checkpoint["metadata_sha256"] != hashlib.sha256(
                    self._json_value(expected_metadata, "File recovery checkpoint metadata").encode("utf-8")
                ).hexdigest()
                or checkpoint_step is None
                or checkpoint_step["kind"] != "checkpoint_source"
                or checkpoint_step["state"] != "applied"
                or checkpoint_receipt is None
                or checkpoint_step["receipt_sha256"] != hashlib.sha256(
                    self._json_value(
                        checkpoint_receipt, "File recovery checkpoint receipt"
                    ).encode("utf-8")
                ).hexdigest()
                or checkpoint_receipt.get("evidence", {}).get("source") != fact
            ):
                raise ValueError("File recovery checkpoint lineage does not match its step")
            return {
                "storage_ref": checkpoint["storage_ref"],
                "sha256": material["sha256"],
                "bytes": material["bytes"],
            }

    def mark_file_recovery_executing(
        self, task_id: str, transaction_id: str, recovery_id: str, recovery_digest: str
    ) -> dict:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_recovery_record(db, task_id, recovery_id, transaction_id)
            if row["recovery_sha256"] != recovery_digest:
                raise ValueError("File recovery digest does not match")
            if row["state"] != "prepared":
                result = self._file_recovery_row(row)
                result["execution_claimed"] = False
                return result
            if now > float(row["execution_expires_at"]):
                raise ValueError("File recovery execution grant expired")
            task = db.execute("SELECT phase FROM authorized_tasks WHERE goal_id=?", (task_id,)).fetchone()
            if task is None or task["phase"] != "preparing":
                raise ValueError("File recovery task is not preparing")
            session = secrets.token_urlsafe(32)
            db.execute(
                """INSERT INTO file_transaction_recovery_sessions(
                   recovery_id,task_id,transaction_id,token_sha256,state,created_at,updated_at)
                   VALUES(?,?,?,?, 'active',?,?)
                   ON CONFLICT(recovery_id) DO UPDATE SET
                     token_sha256=excluded.token_sha256,state='active',updated_at=excluded.updated_at""",
                (recovery_id, task_id, row["transaction_id"],
                 self._private_token_sha256(session), now, now),
            )
            db.execute("UPDATE file_transaction_recoveries SET state='recovering',updated_at=? WHERE recovery_id=?",
                       (now, recovery_id))
            db.execute("UPDATE authorized_tasks SET phase='executing',updated_at=? WHERE goal_id=?",
                       (now, task_id))
            result = self._get_file_recovery(db, task_id, recovery_id)
            result.update({"execution_claimed": True, "execution_session": session})
            return result

    def abort_file_recovery(
        self, task_id: str, transaction_id: str, recovery_id: str, recovery_digest: str,
        execution_session: str,
    ) -> dict:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            recovery = self._require_file_recovery_session(
                db, task_id, transaction_id, recovery_id, recovery_digest,
                execution_session, {"active"}
            )
            consequential = db.execute(
                """SELECT 1 FROM file_transaction_recovery_steps
                   WHERE recovery_id=? AND kind NOT IN (
                     'validate_recovery_state','verify_recovery_state')
                     AND state!='planned' LIMIT 1""", (recovery_id,)
            ).fetchone()
            if consequential is not None:
                raise ValueError("File recovery abort is unavailable after consequential work")
            receipts = [row["receipt_sha256"] for row in db.execute(
                """SELECT receipt_sha256 FROM file_transaction_recovery_steps
                   WHERE recovery_id=? AND receipt_sha256 IS NOT NULL ORDER BY ordinal""",
                (recovery_id,),
            )]
            db.execute(
                """UPDATE file_transaction_recovery_sessions SET state='revoked',updated_at=?
                   WHERE recovery_id=?""", (now, recovery_id)
            )
            db.execute("DELETE FROM file_transaction_recovery_step_permits WHERE recovery_id=?",
                       (recovery_id,))
            db.execute(
                """UPDATE file_transaction_recovery_steps SET state='planned',receipt_json=NULL,
                   receipt_sha256=NULL,updated_at=? WHERE recovery_id=?""",
                (now, recovery_id),
            )
            db.execute(
                """UPDATE file_transaction_recoveries SET state='prepared',execution_expires_at=?,
                   updated_at=? WHERE recovery_id=?""", (now, now, recovery_id)
            )
            self._insert_file_transaction_event(
                db, recovery["transaction_id"], task_id, "uncertain", "uncertain",
                "recovery_premutation_aborted", {
                    "recovery_id": recovery_id, "recovery_digest": recovery_digest,
                    "cleared_validation_receipt_digests": receipts,
                }, now,
            )
            db.execute(
                """UPDATE authorized_tasks SET phase='partial',reconcile_required=1,updated_at=?
                   WHERE goal_id=?""", (now, task_id)
            )
            return self._get_file_recovery(db, task_id, recovery_id)

    def mark_file_recovery_step_ready(
        self, task_id: str, transaction_id: str, recovery_id: str, ordinal: int,
        recovery_digest: str, execution_session: str,
    ) -> dict:
        self._validate_private_token(execution_session, "File recovery execution session")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            recovery = self._require_file_recovery_session(
                db, task_id, transaction_id, recovery_id, recovery_digest,
                execution_session, {"active"}
            )
            step = self._file_recovery_step_record(db, task_id, recovery_id, ordinal)
            permit = db.execute(
                "SELECT token_sha256,state FROM file_transaction_recovery_step_permits WHERE recovery_id=? AND ordinal=?",
                (recovery_id, ordinal),
            ).fetchone()
            if step["state"] == "ready" and permit is not None and permit["state"] == "issued":
                raise ValueError("File recovery ready permit token is not replayable")
            if step["state"] != "planned":
                result = self._file_recovery_step_row(step)
                result["permit_claimed"] = False
                return result
            prior = db.execute(
                "SELECT state FROM file_transaction_recovery_steps WHERE recovery_id=? AND ordinal=?",
                (recovery_id, ordinal - 1),
            ).fetchone() if ordinal else None
            if ordinal and (prior is None or prior["state"] != "applied"):
                raise ValueError("File recovery steps must execute in durable order")
            if now > float(recovery["execution_expires_at"]):
                raise ValueError("File recovery execution grant expired")
            token = secrets.token_urlsafe(32)
            db.execute(
                """INSERT INTO file_transaction_recovery_step_permits(
                   recovery_id,ordinal,token_sha256,state,created_at,updated_at)
                   VALUES(?,?,?,'issued',?,?)""",
                (recovery_id, ordinal, self._private_token_sha256(token), now, now),
            )
            db.execute("UPDATE file_transaction_recovery_steps SET state='ready',updated_at=? WHERE recovery_id=? AND ordinal=?",
                       (now, recovery_id, ordinal))
            result = self._file_recovery_step_row(
                self._file_recovery_step_record(db, task_id, recovery_id, ordinal)
            )
            result.update({"permit_claimed": True, "step_token": token})
            return result

    def permit_file_recovery_step(
        self, task_id: str, transaction_id: str, recovery_id: str, ordinal: int,
        recovery_digest: str,
        execution_session: str, step_token: str,
    ) -> dict:
        self._validate_private_token(step_token, "File recovery step token")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            recovery = self._require_file_recovery_session(
                db, task_id, transaction_id, recovery_id, recovery_digest,
                execution_session, {"active"}
            )
            if now > float(recovery["execution_expires_at"]):
                raise ValueError("File recovery execution grant expired")
            step = self._file_recovery_step_record(db, task_id, recovery_id, ordinal)
            permit = db.execute(
                "SELECT token_sha256,state FROM file_transaction_recovery_step_permits WHERE recovery_id=? AND ordinal=?",
                (recovery_id, ordinal),
            ).fetchone()
            if permit is None or permit["state"] != "issued" or not hmac.compare_digest(
                permit["token_sha256"], self._private_token_sha256(step_token)
            ):
                raise ValueError("File recovery step permit does not match")
            if step["state"] != "ready":
                raise ValueError("Only a ready file recovery step can be permitted")
            db.execute("UPDATE file_transaction_recovery_steps SET state='running',updated_at=? WHERE recovery_id=? AND ordinal=?",
                       (now, recovery_id, ordinal))
            db.execute("UPDATE file_transaction_recovery_step_permits SET state='consumed',updated_at=? WHERE recovery_id=? AND ordinal=?",
                       (now, recovery_id, ordinal))
            return self._file_recovery_step_row(
                self._file_recovery_step_record(db, task_id, recovery_id, ordinal)
            )

    def complete_file_recovery_step(
        self, task_id: str, transaction_id: str, recovery_id: str, ordinal: int,
        recovery_digest: str,
        execution_session: str, step_token: str, payload: dict,
    ) -> tuple[dict, bool]:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            recovery = self._require_file_recovery_session(
                db, task_id, transaction_id, recovery_id, recovery_digest,
                execution_session, {"active"}
            )
            step = self._file_recovery_step_record(db, task_id, recovery_id, ordinal)
            permit = db.execute(
                "SELECT token_sha256,state FROM file_transaction_recovery_step_permits WHERE recovery_id=? AND ordinal=?",
                (recovery_id, ordinal),
            ).fetchone()
            if permit is None or permit["state"] != "consumed" or not hmac.compare_digest(
                permit["token_sha256"], self._private_token_sha256(step_token)
            ):
                raise ValueError("File recovery consumed permit does not match")
            context = json.loads(recovery["recovery_json"])
            context["recovery_digest"] = recovery_digest
            receipt = parse_file_recovery_step_receipt(payload, context)
            if receipt["ordinal"] != ordinal or receipt["step"] != json.loads(step["step_json"]):
                raise ValueError("File recovery step receipt does not match durable plan")
            if ordinal == 0:
                expected_before = context["initial_state"]
            else:
                prior = self._file_recovery_step_record(db, task_id, recovery_id, ordinal - 1)
                if prior["state"] != "applied" or prior["receipt_json"] is None:
                    raise ValueError("File recovery step lacks a durable predecessor")
                expected_before = json.loads(prior["receipt_json"])["evidence"]["after"]
            if receipt["evidence"]["before"] != expected_before:
                raise ValueError("File recovery step does not continue its durable predecessor")
            receipt_json = self._json_value(receipt, "File recovery step receipt")
            receipt_sha = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if step["state"] == "applied":
                if step["receipt_sha256"] == receipt_sha:
                    return self._file_recovery_step_row(step), False
                raise ValueError("File recovery step receipt conflicts with durable receipt")
            if now > float(recovery["execution_expires_at"]):
                raise ValueError("File recovery execution grant expired")
            if step["state"] != "running":
                raise ValueError("Only a running file recovery step can complete")
            db.execute(
                """UPDATE file_transaction_recovery_steps SET state='applied',receipt_json=?,
                   receipt_sha256=?,updated_at=? WHERE recovery_id=? AND ordinal=?""",
                (receipt_json, receipt_sha, now, recovery_id, ordinal),
            )
            return self._file_recovery_step_row(
                self._file_recovery_step_record(db, task_id, recovery_id, ordinal)
            ), True

    def record_file_recovery_receipt(
        self, task_id: str, transaction_id: str, recovery_id: str,
        recovery_digest: str,
        execution_session: str, payload: dict,
    ) -> tuple[dict, bool]:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._require_file_recovery_session(
                db, task_id, transaction_id, recovery_id, recovery_digest, execution_session,
                {"active", "completed"},
            )
            context = json.loads(row["recovery_json"])
            context["recovery_digest"] = recovery_digest
            receipt = parse_file_recovery_receipt(payload, context)
            receipt_json = self._json_value(receipt, "File recovery receipt")
            receipt_sha = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if row["receipt_json"] is not None:
                if row["receipt_sha256"] == receipt_sha:
                    return self._file_recovery_row(row), False
                raise ValueError("File recovery receipt conflicts with durable receipt")
            if now > float(row["execution_expires_at"]):
                raise ValueError("File recovery execution grant expired")
            if row["state"] != "recovering":
                raise ValueError("File recovery is not awaiting a receipt")
            steps = list(db.execute(
                "SELECT state,receipt_json FROM file_transaction_recovery_steps WHERE recovery_id=? ORDER BY ordinal",
                (recovery_id,),
            ))
            if receipt["effect_state"] == "recovered":
                if not steps or any(step["state"] != "applied" for step in steps):
                    raise ValueError("All file recovery steps must be durably applied")
                if json.loads(steps[-1]["receipt_json"])["evidence"]["after"] != receipt["final_state"]:
                    raise ValueError("File recovery receipt does not match durable verification")
                recovery_state = "recovered"
            else:
                consequential = list(db.execute(
                    """SELECT kind,state FROM file_transaction_recovery_steps
                       WHERE recovery_id=? AND kind NOT IN (
                         'validate_recovery_state','verify_recovery_state')
                         AND state IN ('running','applied','uncertain')""",
                    (recovery_id,),
                ))
                if not consequential:
                    raise ValueError(
                        "File recovery cannot become uncertain before a mutation is dispatched"
                    )
                durable = next((step for step in reversed(steps)
                                if step["state"] == "applied" and step["receipt_json"]), None)
                last_state = (
                    context["initial_state"] if durable is None
                    else json.loads(durable["receipt_json"])["evidence"]["after"]
                )
                if receipt["final_state"] != last_state:
                    raise ValueError(
                        "Uncertain file recovery receipt must match last durable evidence"
                    )
                recovery_state = "uncertain"
            db.execute(
                """UPDATE file_transaction_recoveries SET state=?,receipt_json=?,receipt_sha256=?,
                   updated_at=? WHERE recovery_id=?""",
                (recovery_state, receipt_json, receipt_sha, now, recovery_id),
            )
            db.execute(
                "UPDATE file_transaction_recovery_sessions SET state='completed',updated_at=? WHERE recovery_id=?",
                (now, recovery_id),
            )
            if recovery_state == "recovered":
                self._settle_file_recovery(db, row, receipt, now)
            else:
                db.execute("UPDATE authorized_tasks SET phase='partial',reconcile_required=1,updated_at=? WHERE goal_id=?",
                           (now, task_id))
            self._insert_file_transaction_event(
                db, row["transaction_id"], task_id, "uncertain",
                "uncertain" if recovery_state == "uncertain" else "recovered",
                "recovery_receipt", receipt, now,
            )
            return self._get_file_recovery(db, task_id, recovery_id), True

    def _settle_file_recovery(self, db, row, recovery_receipt: dict, now: float) -> None:
        recovery = json.loads(row["recovery_json"])
        transaction = self._file_transaction_record(
            db, row["task_id"], row["transaction_id"]
        )
        request = parse_file_transaction_request(json.loads(transaction["request_json"]))
        final = recovery_receipt["final_state"]
        if recovery["mode"] == "apply":
            if recovery["intent"] == "finish":
                payload = {
                    "schema_version": "herizon.files.receipt/v1",
                    "transaction_id": request.transaction_id,
                    "task_id": request.task_id,
                    "request_digest": request.digest,
                    "capability_id": "files.transaction",
                    "effect_state": "applied",
                    "operation": request.operation,
                    "source_postcondition": final["source"],
                    "destination_postcondition": final["destination"],
                    "verification": "PASS",
                    "error_code": None,
                }
            else:
                payload = {
                    "schema_version": "herizon.files.receipt/v1",
                    "transaction_id": request.transaction_id,
                    "task_id": request.task_id,
                    "request_digest": request.digest,
                    "capability_id": "files.transaction",
                    "effect_state": "failed",
                    "operation": request.operation,
                    "source_postcondition": None,
                    "destination_postcondition": None,
                    "verification": "FAIL",
                    "error_code": "RECOVERY_CANCELLED",
                }
            parsed = parse_file_transaction_receipt(payload, request)
            value = parsed.to_public_dict()
            value_json = self._json_value(value, "Recovered file transaction receipt")
            db.execute(
                """UPDATE file_transactions SET state=?,result_json=?,result_sha256=?,updated_at=?
                   WHERE transaction_id=? AND state='uncertain'""",
                (parsed.effect_state, value_json,
                 hashlib.sha256(value_json.encode("utf-8")).hexdigest(), now,
                 request.transaction_id),
            )
            task_phase = parsed.task_phase
        else:
            undo = parse_file_undo_request(json.loads(transaction["undo_request_json"]))
            effect = "undone" if recovery["intent"] == "finish" else "failed"
            payload = {
                "schema_version": "herizon.files.undo-receipt/v1",
                "undo_id": undo.undo_id,
                "transaction_id": request.transaction_id,
                "task_id": request.task_id,
                "undo_digest": undo.digest,
                "effect_state": effect,
                "source_postcondition": final["source"],
                "destination_postcondition": final["destination"],
                "verification": "PASS" if effect == "undone" else "FAIL",
                "error_code": None if effect == "undone" else "RECOVERY_CANCELLED",
            }
            parsed = parse_file_undo_receipt(payload, undo, request)
            value = parsed.to_public_dict()
            value_json = self._json_value(value, "Recovered file undo receipt")
            durable_transaction_state = (
                parsed.effect_state if recovery["intent"] == "finish" else "applied"
            )
            db.execute(
                """UPDATE file_transactions SET state=?,undo_receipt_json=?,
                   undo_receipt_sha256=?,updated_at=?
                   WHERE transaction_id=? AND state='uncertain'""",
                (durable_transaction_state, value_json,
                 hashlib.sha256(value_json.encode("utf-8")).hexdigest(), now,
                 request.transaction_id),
            )
            task_phase = parsed.task_phase if recovery["intent"] == "finish" else "completed"
        db.execute(
            """UPDATE authorized_tasks SET phase=?,reconcile_required=0,updated_at=?
               WHERE goal_id=?""",
            (task_phase, now, row["task_id"]),
        )

    def mark_file_transaction_executing(
        self, task_id: str, transaction_id: str, request_digest: str
    ) -> dict:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._file_transaction_record(db, task_id, transaction_id)
            if row["request_sha256"] != request_digest:
                raise ValueError("File transaction request digest does not match")
            if row["state"] != "prepared":
                result = self._file_transaction_row(row)
                result["execution_claimed"] = False
                return result
            task_row = db.execute(
                "SELECT phase FROM authorized_tasks WHERE goal_id=?", (task_id,)
            ).fetchone()
            if task_row is None:
                raise KeyError("Unknown task")
            if task_row["phase"] != "preparing":
                raise ValueError(
                    f"File transaction cannot execute while its task is {task_row['phase']}"
                )
            has_step_plan = db.execute(
                "SELECT 1 FROM file_transaction_steps WHERE transaction_id=? LIMIT 1",
                (transaction_id,),
            ).fetchone()
            if has_step_plan is None:
                raise ValueError("File transaction requires a durable step plan")
            request = json.loads(row["request_json"])
            if now > float(row["created_at"]) + int(request["timeout_ms"]) / 1000:
                raise ValueError("File transaction execution grant expired")
            execution_session = secrets.token_urlsafe(32)
            db.execute(
                """INSERT INTO file_transaction_execution_sessions(
                   transaction_id,task_id,token_sha256,state,created_at,updated_at)
                   VALUES(?,?,?,'active',?,?)""",
                (
                    transaction_id, task_id,
                    self._private_token_sha256(execution_session), now, now,
                ),
            )
            db.execute(
                "UPDATE file_transactions SET state='executing',updated_at=? WHERE transaction_id=?",
                (now, transaction_id),
            )
            self._insert_file_transaction_event(
                db, transaction_id, task_id, "prepared", "executing", "executing",
                {"request_digest": request_digest}, now,
            )
            details_json = self._json_value(
                {"transaction_id": transaction_id, "request_digest": request_digest},
                "File transaction task event",
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (task_id, "executing", "File transaction execution acknowledged", details_json, now),
            )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase='executing',reconcile_required=0,updated_at=? WHERE goal_id=?""",
                (now, task_id),
            )
            result = self._get_file_transaction(db, task_id, transaction_id)
            result["execution_claimed"] = True
            result["execution_session"] = execution_session
            return result

    def mark_action_executing(
        self, task_id: str, action_id: str, request_digest: str
    ) -> dict:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._action_record(db, task_id, action_id)
            if row["request_sha256"] != request_digest:
                raise ValueError("Action request digest does not match")
            if row["state"] == "executing" or row["state"] in _ACTION_TERMINAL_STATES:
                result = self._action_row(row)
                result["execution_claimed"] = False
                return result
            if row["state"] != "prepared":
                raise ValueError("Action cannot transition to executing")
            task_row = db.execute(
                "SELECT phase FROM authorized_tasks WHERE goal_id=?", (task_id,)
            ).fetchone()
            if task_row is None:
                raise KeyError("Unknown task")
            if task_row["phase"] != "preparing":
                raise ValueError(
                    f"Action cannot execute while its task is {task_row['phase']}"
                )
            request = parse_action_request(json.loads(row["request_json"]))
            if now > float(row["created_at"]) + request.timeout_ms / 1000:
                raise ValueError("Action execution grant expired")
            db.execute(
                "UPDATE task_actions SET state='executing',updated_at=? WHERE action_id=?",
                (now, action_id),
            )
            self._insert_action_event(
                db, action_id, task_id, "prepared", "executing", "executing",
                {"request_digest": request_digest}, now,
            )
            details_json = self._json_value(
                {"action_id": action_id, "request_digest": request_digest},
                "Task action details",
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (task_id, "executing", "Desktop action execution acknowledged", details_json, now),
            )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase='executing',reconcile_required=0,updated_at=? WHERE goal_id=?""",
                (now, task_id),
            )
            result = self._get_action(db, task_id, action_id)
            result["execution_claimed"] = True
            return result

    def record_action_receipt(self, task_id: str, action_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise TypeError("Action receipt payload must be an object")
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._action_record(db, task_id, action_id)
            request = parse_action_request(json.loads(row["request_json"]))
            receipt = parse_action_receipt(payload, request=request)
            receipt_json = self._json_value(receipt.to_public_dict(), "Action receipt")
            receipt_sha256 = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if row["state"] in _ACTION_TERMINAL_STATES:
                if row["receipt_sha256"] == receipt_sha256:
                    return self._action_row(row)
                raise ValueError("Action is terminal and cannot accept a different receipt")
            if receipt.effect_state != "cancelled" and row["state"] != "executing":
                raise ValueError("Action must be executing before a terminal receipt")
            if receipt.effect_state == "cancelled" and row["state"] not in {"prepared", "executing"}:
                raise ValueError("Action cannot transition to cancelled")
            previous_state = row["state"]
            db.execute(
                """UPDATE task_actions
                   SET state=?,receipt_json=?,receipt_sha256=?,updated_at=? WHERE action_id=?""",
                (receipt.effect_state, receipt_json, receipt_sha256, now, action_id),
            )
            self._insert_action_event(
                db, action_id, task_id, previous_state, receipt.effect_state,
                "receipt", receipt.to_public_dict(), now,
            )
            task_phase = receipt.task_phase
            details_json = self._json_value(
                {
                    "action_id": action_id,
                    "effect_state": receipt.effect_state,
                    "verification": receipt.verification,
                    "error_code": receipt.error_code,
                },
                "Task action receipt details",
            )
            db.execute(
                """INSERT INTO task_events(task_id,phase,message,details_json,created_at)
                   VALUES(?,?,?,?,?)""",
                (
                    task_id, task_phase,
                    "Desktop action receipt recorded",
                    details_json, now,
                ),
            )
            db.execute(
                """UPDATE authorized_tasks
                   SET phase=?,reconcile_required=0,updated_at=? WHERE goal_id=?""",
                (task_phase, now, task_id),
            )
            return self._get_action(db, task_id, action_id)

    def record_attempt(self, task_id: str, attempt: int, *, route: str, provider: str, model: str | None,
                       access_mode: str, state: str, evidence: dict) -> dict:
        if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
            raise ValueError("Attempt must be a positive integer")
        if state not in _TASK_PHASES:
            raise ValueError("Unknown task phase")
        for label, value in (("route", route), ("provider", provider), ("access mode", access_mode)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Task attempt {label} must not be empty")
        if model is not None and not isinstance(model, str):
            raise ValueError("Task attempt model must be a string or None")
        if not isinstance(evidence, dict):
            raise ValueError("Task attempt evidence must be a JSON object")
        evidence_json = self._json_value(evidence, "Task attempt evidence")
        with self.connect() as db:
            self._require_task(db, task_id)
            db.execute("""INSERT INTO task_attempts(
                          task_id,attempt,route,provider,model,access_mode,state,evidence_json,created_at)
                          VALUES(?,?,?,?,?,?,?,?,?)""",
                       (task_id, attempt, route, provider, model, access_mode, state, evidence_json, time.time()))
            row = db.execute("SELECT * FROM task_attempts WHERE task_id=? AND attempt=?", (task_id, attempt)).fetchone()
            return self._decoded(row, "evidence_json", "evidence")

    def attempts(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            rows = db.execute("SELECT * FROM task_attempts WHERE task_id=? ORDER BY attempt", (task_id,))
            return [self._decoded(row, "evidence_json", "evidence") for row in rows]

    def record_artifact(self, task_id: str, path: str, sha256: str, bytes: int, status: str) -> dict:
        path = self._project_relative(path, "Artifact path")
        if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-fA-F]{64}", sha256) is None:
            raise ValueError("Artifact SHA-256 must be 64 hexadecimal characters")
        if not isinstance(bytes, int) or isinstance(bytes, bool) or bytes < 0:
            raise ValueError("Artifact byte count must be a non-negative integer")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("Artifact status must not be empty")
        with self.connect() as db:
            self._require_task(db, task_id)
            cursor = db.execute("""INSERT INTO task_artifacts(task_id,path,sha256,bytes,status,created_at)
                                 VALUES(?,?,?,?,?,?)""", (task_id, path, sha256.lower(), bytes, status, time.time()))
            return dict(db.execute("SELECT * FROM task_artifacts WHERE id=?", (cursor.lastrowid,)).fetchone())

    def artifacts(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            return [dict(row) for row in db.execute("SELECT * FROM task_artifacts WHERE task_id=? ORDER BY id", (task_id,))]

    def record_check(self, task_id: str, kind: str, outcome: str, exit_code: int | None, output: str) -> dict:
        if not isinstance(kind, str) or not kind.strip() or not isinstance(outcome, str) or not outcome.strip():
            raise ValueError("Check kind and outcome must not be empty")
        if exit_code is not None and (not isinstance(exit_code, int) or isinstance(exit_code, bool)):
            raise ValueError("Check exit code must be an integer or None")
        if not isinstance(output, str):
            raise ValueError("Check output must be a string")
        with self.connect() as db:
            self._require_task(db, task_id)
            cursor = db.execute("""INSERT INTO task_checks(task_id,kind,outcome,exit_code,output,created_at)
                                 VALUES(?,?,?,?,?,?)""", (task_id, kind, outcome, exit_code, output, time.time()))
            return dict(db.execute("SELECT * FROM task_checks WHERE id=?", (cursor.lastrowid,)).fetchone())

    def checks(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            self._require_task(db, task_id)
            return [dict(row) for row in db.execute("SELECT * FROM task_checks WHERE task_id=? ORDER BY id", (task_id,))]

    def _normalized_task_request(self, *, request_key, objective, root, project_id, conversation_id,
                                 route_hint, capabilities, expected_artifacts, checks) -> dict:
        if not isinstance(request_key, str) or _REQUEST_KEY.fullmatch(request_key) is None:
            raise ValueError("Task request key must match [A-Za-z0-9._:-]{1,128}")
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 12000:
            raise ValueError("Goal objective must contain 1-12000 characters")
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("Task project ID must not be empty")
        if conversation_id is not None and (not isinstance(conversation_id, str) or not conversation_id.strip()):
            raise ValueError("Task conversation ID must be a non-empty string or None")
        if route_hint not in {"auto", "local", "factory", "qwen", "gemini"}:
            raise ValueError("Unknown task route hint")
        if not isinstance(capabilities, tuple) or any(capability not in _TASK_CAPABILITIES for capability in capabilities):
            raise ValueError("Task capability is not globally authorized")
        if not isinstance(expected_artifacts, tuple):
            raise ValueError("Task expected artifacts must be a tuple")
        if not isinstance(checks, tuple):
            raise ValueError("Task checks must be a tuple")
        artifacts = [self._project_relative(path, "Artifact path") for path in expected_artifacts]
        normalized_checks = []
        for check in checks:
            if not isinstance(check, dict) or not isinstance(check.get("kind"), str) or not check["kind"].strip():
                raise ValueError("Task check must include a non-empty kind")
            normalized = dict(check)
            if "target" in normalized:
                normalized["target"] = self._project_relative(normalized["target"], "Check target")
            self._json_value(normalized, "Task check")
            normalized_checks.append(normalized)
        resolved = explicit_root(root)
        return {
            "request_key": request_key,
            "objective": objective.strip(),
            "root": str(resolved),
            "project_id": project_id.strip(),
            "conversation_id": conversation_id,
            "route_hint": route_hint,
            "capabilities": list(capabilities),
            "expected_artifacts": artifacts,
            "checks": normalized_checks,
        }

    @staticmethod
    def _project_relative(value: str, label: str) -> str:
        if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError(f"{label} must be project-relative")
        windows, posix = PureWindowsPath(value), PurePosixPath(value)
        if windows.is_absolute() or windows.drive or windows.root or posix.is_absolute() or any(part == ".." for part in windows.parts + posix.parts):
            raise ValueError(f"{label} must be project-relative")
        return value.replace("\\", "/")

    @staticmethod
    def _json_value(value, label: str) -> str:
        try:
            return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError(f"{label} must be strict JSON serializable") from error

    @staticmethod
    def _decoded(row: sqlite3.Row, source: str, target: str) -> dict:
        result = dict(row)
        result[target] = json.loads(result.pop(source))
        return result

    @staticmethod
    def _action_row(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["request"] = json.loads(result.pop("request_json"))
        receipt_json = result.pop("receipt_json")
        result["receipt"] = None if receipt_json is None else json.loads(receipt_json)
        return result

    @staticmethod
    def _action_record(
        db: sqlite3.Connection, task_id: str, action_id: str
    ) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM task_actions WHERE task_id=? AND action_id=?",
            (task_id, action_id),
        ).fetchone()
        if row is None:
            raise KeyError("Unknown task action")
        return row

    def _get_action(
        self, db: sqlite3.Connection, task_id: str, action_id: str
    ) -> dict:
        return self._action_row(self._action_record(db, task_id, action_id))

    @staticmethod
    def _validate_private_token(value: str, label: str) -> None:
        if (
            not isinstance(value, str)
            or not 32 <= len(value) <= 128
            or re.fullmatch(r"[A-Za-z0-9_-]+", value) is None
        ):
            raise ValueError(f"{label} is invalid")

    @staticmethod
    def _private_token_sha256(value: str) -> str:
        return hashlib.sha256(value.encode("ascii")).hexdigest()

    def _require_file_transaction_execution_authority(
        self,
        db: sqlite3.Connection,
        task_id: str,
        transaction_id: str,
        request_digest: str,
        execution_session: str,
        now: float,
    ) -> sqlite3.Row:
        transaction = self._require_file_transaction_session(
            db, task_id, transaction_id, request_digest, execution_session,
            allowed_session_states={"active"},
        )
        if transaction["state"] != "executing":
            raise ValueError("File transaction must be executing before a step can run")
        task = db.execute(
            "SELECT phase FROM authorized_tasks WHERE goal_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise KeyError("Unknown task")
        if task["phase"] != "executing":
            raise ValueError(
                f"File transaction cannot execute while its task is {task['phase']}"
            )
        request = json.loads(transaction["request_json"])
        if now > float(transaction["created_at"]) + int(request["timeout_ms"]) / 1000:
            raise ValueError("File transaction execution grant expired")
        return transaction

    def _require_file_transaction_session(
        self,
        db: sqlite3.Connection,
        task_id: str,
        transaction_id: str,
        request_digest: str,
        execution_session: str,
        *,
        allowed_session_states: set[str],
    ) -> sqlite3.Row:
        transaction = self._file_transaction_record(db, task_id, transaction_id)
        if transaction["request_sha256"] != request_digest:
            raise ValueError("File transaction request digest does not match")
        session = db.execute(
            """SELECT token_sha256,state FROM file_transaction_execution_sessions
               WHERE task_id=? AND transaction_id=?""",
            (task_id, transaction_id),
        ).fetchone()
        if session is None or session["state"] not in allowed_session_states:
            raise ValueError("File transaction execution session is not active")
        if not hmac.compare_digest(
            session["token_sha256"], self._private_token_sha256(execution_session)
        ):
            raise ValueError("File transaction execution session does not match")
        return transaction

    def _require_file_undo_session(
        self,
        db: sqlite3.Connection,
        transaction: sqlite3.Row,
        undo_digest: str,
        execution_session: str,
        *,
        allowed_states: set[str],
    ) -> None:
        if transaction["undo_request_sha256"] != undo_digest:
            raise ValueError("File undo request digest does not match")
        session = db.execute(
            """SELECT token_sha256,state FROM file_transaction_undo_sessions
               WHERE task_id=? AND transaction_id=?""",
            (transaction["task_id"], transaction["transaction_id"]),
        ).fetchone()
        if session is None or session["state"] not in allowed_states:
            raise ValueError("File undo execution session is not active")
        if not hmac.compare_digest(
            session["token_sha256"], self._private_token_sha256(execution_session)
        ):
            raise ValueError("File undo execution session does not match")

    def _require_file_undo_execution_authority(
        self,
        db: sqlite3.Connection,
        task_id: str,
        transaction_id: str,
        undo_digest: str,
        execution_session: str,
        now: float,
    ) -> sqlite3.Row:
        transaction = self._file_transaction_record(db, task_id, transaction_id)
        self._require_file_undo_session(
            db, transaction, undo_digest, execution_session, allowed_states={"active"}
        )
        if transaction["state"] != "undoing":
            raise ValueError("File undo must be executing before a step can run")
        task = db.execute(
            "SELECT phase FROM authorized_tasks WHERE goal_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise KeyError("Unknown task")
        if task["phase"] != "executing":
            raise ValueError(f"File undo cannot execute while its task is {task['phase']}")
        undo = parse_file_undo_request(json.loads(transaction["undo_request_json"]))
        if now > float(transaction["undo_created_at"]) + undo.timeout_ms / 1000:
            raise ValueError("File undo execution grant expired")
        return transaction

    @staticmethod
    def _file_transaction_row(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["request"] = json.loads(result.pop("request_json"))
        result_json = result.pop("result_json")
        result["result"] = None if result_json is None else json.loads(result_json)
        undo_request_json = result.pop("undo_request_json")
        result["undo_request"] = (
            None if undo_request_json is None else json.loads(undo_request_json)
        )
        undo_receipt_json = result.pop("undo_receipt_json")
        result["undo_receipt"] = (
            None if undo_receipt_json is None else json.loads(undo_receipt_json)
        )
        return result

    @staticmethod
    def _file_recovery_row(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["proposal"] = json.loads(result.pop("proposal_json"))
        result["recovery"] = json.loads(result.pop("recovery_json"))
        receipt_json = result.pop("receipt_json")
        result["receipt"] = None if receipt_json is None else json.loads(receipt_json)
        return result

    @staticmethod
    def _file_recovery_record(
        db: sqlite3.Connection, task_id: str, recovery_id: str,
        transaction_id: str | None = None,
    ) -> sqlite3.Row:
        if transaction_id is None:
            row = db.execute(
                "SELECT * FROM file_transaction_recoveries WHERE task_id=? AND recovery_id=?",
                (task_id, recovery_id),
            ).fetchone()
        else:
            row = db.execute(
                """SELECT * FROM file_transaction_recoveries
                   WHERE task_id=? AND transaction_id=? AND recovery_id=?""",
                (task_id, transaction_id, recovery_id),
            ).fetchone()
        if row is None:
            raise KeyError("Unknown file recovery")
        return row

    def _get_file_recovery(
        self, db: sqlite3.Connection, task_id: str, recovery_id: str
    ) -> dict:
        return self._file_recovery_row(
            self._file_recovery_record(db, task_id, recovery_id)
        )

    @staticmethod
    def _file_recovery_step_row(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["step"] = json.loads(result.pop("step_json"))
        receipt_json = result.pop("receipt_json")
        result["receipt"] = None if receipt_json is None else json.loads(receipt_json)
        return result

    @staticmethod
    def _file_recovery_step_record(
        db: sqlite3.Connection, task_id: str, recovery_id: str, ordinal: int
    ) -> sqlite3.Row:
        if isinstance(ordinal, bool) or not isinstance(ordinal, int):
            raise ValueError("File recovery step ordinal must be an integer")
        row = db.execute(
            """SELECT * FROM file_transaction_recovery_steps
               WHERE task_id=? AND recovery_id=? AND ordinal=?""",
            (task_id, recovery_id, ordinal),
        ).fetchone()
        if row is None:
            raise KeyError("Unknown file recovery step")
        return row

    def _require_file_recovery_session(
        self, db: sqlite3.Connection, task_id: str, transaction_id: str,
        recovery_id: str, recovery_digest: str, execution_session: str,
        allowed_states: set[str],
    ) -> sqlite3.Row:
        self._validate_private_token(execution_session, "File recovery execution session")
        recovery = self._file_recovery_record(
            db, task_id, recovery_id, transaction_id
        )
        if recovery["recovery_sha256"] != recovery_digest:
            raise ValueError("File recovery digest does not match")
        session = db.execute(
            """SELECT token_sha256,state FROM file_transaction_recovery_sessions
               WHERE task_id=? AND recovery_id=?""",
            (task_id, recovery_id),
        ).fetchone()
        if session is None or session["state"] not in allowed_states:
            raise ValueError("File recovery execution session is not active")
        if not hmac.compare_digest(
            session["token_sha256"], self._private_token_sha256(execution_session)
        ):
            raise ValueError("File recovery execution session does not match")
        if recovery["state"] != "recovering" and "completed" not in allowed_states:
            raise ValueError("File recovery is not executing")
        return recovery

    @staticmethod
    def _file_transaction_record(
        db: sqlite3.Connection, task_id: str, transaction_id: str
    ) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM file_transactions WHERE task_id=? AND transaction_id=?",
            (task_id, transaction_id),
        ).fetchone()
        if row is None:
            raise KeyError("Unknown file transaction")
        return row

    def _get_file_transaction(
        self, db: sqlite3.Connection, task_id: str, transaction_id: str
    ) -> dict:
        return self._file_transaction_row(
            self._file_transaction_record(db, task_id, transaction_id)
        )

    @staticmethod
    def _file_transaction_step_row(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["intent"] = json.loads(result.pop("intent_json"))
        receipt_json = result.pop("receipt_json")
        result["receipt"] = None if receipt_json is None else json.loads(receipt_json)
        return result

    @staticmethod
    def _file_transaction_step_record(
        db: sqlite3.Connection, task_id: str, transaction_id: str, ordinal: int
    ) -> sqlite3.Row:
        if isinstance(ordinal, bool) or not isinstance(ordinal, int):
            raise ValueError("File transaction step ordinal must be an integer")
        row = db.execute(
            """SELECT * FROM file_transaction_steps
               WHERE task_id=? AND transaction_id=? AND ordinal=?""",
            (task_id, transaction_id, ordinal),
        ).fetchone()
        if row is None:
            raise KeyError("Unknown file transaction step")
        return row

    @staticmethod
    def _file_transaction_undo_step_row(row: sqlite3.Row) -> dict:
        result = dict(row)
        receipt_json = result.pop("receipt_json")
        result["receipt"] = None if receipt_json is None else json.loads(receipt_json)
        return result

    @staticmethod
    def _file_transaction_undo_step_record(
        db: sqlite3.Connection, task_id: str, transaction_id: str, ordinal: int
    ) -> sqlite3.Row:
        if isinstance(ordinal, bool) or not isinstance(ordinal, int):
            raise ValueError("File undo step ordinal must be an integer")
        row = db.execute(
            """SELECT * FROM file_transaction_undo_steps
               WHERE task_id=? AND transaction_id=? AND ordinal=?""",
            (task_id, transaction_id, ordinal),
        ).fetchone()
        if row is None:
            raise KeyError("Unknown file undo step")
        return row

    @staticmethod
    def _file_transaction_checkpoint_public(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["metadata"] = json.loads(result.pop("metadata_json"))
        result.pop("storage_ref")
        return result

    def _insert_file_transaction_event(
        self,
        db: sqlite3.Connection,
        transaction_id: str,
        task_id: str,
        previous_state: str | None,
        state: str,
        kind: str,
        payload: dict,
        created_at: float,
    ) -> None:
        payload_json = self._json_value(payload, "File transaction event")
        payload_sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        db.execute(
            """INSERT INTO file_transaction_events(
               transaction_id,task_id,previous_state,state,kind,payload_json,payload_sha256,
               created_at) VALUES(?,?,?,?,?,?,?,?)""",
            (
                transaction_id, task_id, previous_state, state, kind,
                payload_json, payload_sha256, created_at,
            ),
        )

    def _insert_action_event(
        self,
        db: sqlite3.Connection,
        action_id: str,
        task_id: str,
        previous_state: str | None,
        state: str,
        kind: str,
        payload: dict,
        created_at: float,
    ) -> None:
        payload_json = self._json_value(payload, "Action event payload")
        payload_sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        db.execute(
            """INSERT INTO task_action_events(
               action_id,task_id,previous_state,state,kind,payload_json,payload_sha256,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                action_id, task_id, previous_state, state, kind,
                payload_json, payload_sha256, created_at,
            ),
        )

    @staticmethod
    def _require_task(db: sqlite3.Connection, task_id: str):
        if db.execute("SELECT 1 FROM authorized_tasks WHERE goal_id=?", (task_id,)).fetchone() is None:
            raise KeyError("Unknown task")

    @staticmethod
    def _reject_authorized_task(db: sqlite3.Connection, job_id: str):
        if db.execute("SELECT 1 FROM authorized_tasks WHERE goal_id=?", (job_id,)).fetchone() is not None:
            raise KeyError("Unknown authorized task")

    def _get_task(self, db: sqlite3.Connection, task_id: str) -> dict:
        row = db.execute("""SELECT goals.id,goals.objective,goals.root,goals.kind,goals.state AS goal_state,
                                  goals.summary,goals.error,goals.created_at,authorized_tasks.updated_at,
                                  authorized_tasks.request_key,authorized_tasks.request_json,
                                  authorized_tasks.request_sha256,authorized_tasks.project_id,
                                  authorized_tasks.conversation_id,authorized_tasks.route_hint,
                                  authorized_tasks.capabilities_json,authorized_tasks.expected_artifacts_json,
                                  authorized_tasks.checks_json,authorized_tasks.phase,
                                  authorized_tasks.reconcile_required
                           FROM authorized_tasks JOIN goals ON goals.id=authorized_tasks.goal_id
                           WHERE authorized_tasks.goal_id=?""", (task_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown task")
        result = dict(row)
        result["state"] = result["phase"]
        result["reconcile_required"] = bool(result["reconcile_required"])
        result["request"] = json.loads(result.pop("request_json"))
        result["capabilities"] = tuple(json.loads(result.pop("capabilities_json")))
        result["expected_artifacts"] = tuple(json.loads(result.pop("expected_artifacts_json")))
        result["checks"] = tuple(json.loads(result.pop("checks_json")))
        return result

    def pending(self, job_id: str, limit: int):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM work_entries WHERE goal_id=? AND status='pending' ORDER BY rowid LIMIT ?", (job_id, limit))]

    def add(self, job_id: str, path: str, kind: str):
        self.add_many(job_id, [(path, kind)])

    def add_many(self, job_id: str, entries):
        with self.connect() as db:
            db.executemany("INSERT OR IGNORE INTO work_entries(goal_id,path,kind) VALUES(?,?,?)",
                           ((job_id, path, kind) for path, kind in entries))

    def finish_entry(self, job_id: str, path: str, status: str, **values):
        allowed = {"bytes", "sha256", "excerpt", "reason", "mtime_ns"}
        if set(values) - allowed: raise ValueError("Unknown entry field")
        columns = ["status", *values]
        with self.connect() as db:
            db.execute("UPDATE work_entries SET " + ",".join(f"{key}=?" for key in columns) + " WHERE goal_id=? AND path=?",
                       (status, *values.values(), job_id, path))
            db.execute("UPDATE goals SET updated_at=? WHERE id=?", (time.time(), job_id))

    def entries(self, job_id: str, offset: int = 0, limit: int = 100):
        self.get(job_id, include_progress=False)
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM work_entries WHERE goal_id=? ORDER BY rowid LIMIT ? OFFSET ?",
                                                   (job_id, max(1, min(limit, 1000)), max(0, offset)))]
