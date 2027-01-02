"""Durable, append-only conversations shared by terminal and gateway clients."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


ROLES = frozenset({"user", "assistant", "system"})


@dataclass(frozen=True)
class Conversation:
    id: str
    title: str
    created_at: str
    updated_at: str
    pinned: bool
    archived_at: str | None
    active_branch_id: str | None
    project_id: str | None = None


@dataclass(frozen=True)
class Message:
    id: int
    conversation_id: str
    role: str
    content: str
    model: str | None
    created_at: str


@dataclass(frozen=True)
class ModelSwitch:
    id: int
    conversation_id: str
    source: str
    target: str
    created_at: str


@dataclass(frozen=True)
class Checkpoint:
    id: int
    conversation_id: str
    summary: dict
    start_message_id: int
    end_message_id: int
    source_hash: str
    created_at: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ConversationStore:
    """Owns the local conversation database; callers never mutate raw rows."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._closed = False
        self._conn.row_factory = sqlite3.Row
        # Install the lock wait before any pragma which may itself need an
        # exclusive database lock.  In particular, two first-run processes can
        # otherwise race while switching a legacy database into WAL mode and
        # one receives an immediate ``database is locked`` error.
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._enable_wal()
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                pinned INTEGER NOT NULL DEFAULT 0,
                archived_at TEXT,
                active_branch_id TEXT
                ,project_id TEXT
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id),
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                model TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS switches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id),
                source TEXT NOT NULL,
                target TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id),
                summary_json TEXT NOT NULL,
                start_message_id INTEGER NOT NULL REFERENCES messages(id),
                end_message_id INTEGER NOT NULL REFERENCES messages(id),
                source_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id),
                message_id INTEGER REFERENCES messages(id),
                original_name TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                kind TEXT NOT NULL,
                extraction_status TEXT NOT NULL,
                extracted_text TEXT,
                reservation_id TEXT,
                created_at TEXT NOT NULL
            );
            """
        )

        self._migrate_conversations()
        self._migrate_attachments()
        self._conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_conversations_active_updated
                ON conversations(archived_at, pinned DESC, updated_at DESC, id ASC);
            CREATE INDEX IF NOT EXISTS idx_conversations_title_nocase
                ON conversations(title COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_messages_conversation_id
                ON messages(conversation_id, id);
            CREATE INDEX IF NOT EXISTS idx_attachments_conversation
                ON attachments(conversation_id, message_id, id);
            CREATE INDEX IF NOT EXISTS idx_attachments_sha256 ON attachments(sha256);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        """Release the SQLite handle deterministically; safe for nested cleanup."""
        if not self._closed:
            self._conn.close()
            self._closed = True

    @classmethod
    def open_portable_readonly(cls, path: Path):
        """Read a quiescent offline fixture without migrations or recovery.

        Immutable SQLite reads bypass journal recovery and locking. Reject both
        WAL frames and rollback journals before opening, or spilled uncommitted
        rollback pages could be exported as committed conversation records.
        """
        store = cls.__new__(cls)
        store.path = Path(path)
        for suffix, label in (('-wal', 'WAL'), ('-journal', 'rollback journal')):
            journal = Path(str(store.path) + suffix)
            if journal.exists() and journal.stat().st_size:
                raise ValueError(f'non-quiescent {label} fixture refused; close all writers first')
        store._conn = sqlite3.connect(store.path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
        store._conn.row_factory = sqlite3.Row
        store._closed = False
        return store

    def export_portable_records(self, conversation_ids: list[str]) -> dict[str, list[dict]]:
        from li.portable_bundle import ALLOWED_FIELDS
        if any(type(value) is not str or not value for value in conversation_ids) or len(set(conversation_ids)) != len(conversation_ids):
            raise ValueError('invalid conversation selection')
        result = {key: [] for key in ALLOWED_FIELDS if key != 'projects'}
        for cid in conversation_ids:
            exported = self.export(cid)
            result['conversations'].append(exported.pop('conversation'))
            for key, rows in exported.items():
                result[key].extend(rows)
            for row in self._conn.execute('SELECT id, conversation_id, message_id, original_name, mime_type, size_bytes, sha256, relative_path, kind, created_at FROM attachments WHERE conversation_id=? ORDER BY id', (cid,)):
                record = dict(row)
                record['payload_available'] = True  # adapter must verify bytes before publication
                result['attachments'].append(record)
        return result

    def export_portable_records_v2(self, conversation_ids):
        records = self.export_portable_records(conversation_ids)
        extraction = []
        for attachment in records['attachments']:
            row = self._conn.execute('SELECT extraction_status,extracted_text,reservation_id FROM attachments WHERE id=?', (attachment['id'],)).fetchone()
            if row['reservation_id'] is not None:
                raise ValueError('active attachment reservation: close source workflow first')
            extraction.append(dict(id=attachment['id'], extraction_status=row['extraction_status'], extracted_text=row['extracted_text']))
        return records, extraction

    def import_portable_records_v2(self, records, extraction):
        from li.portable_schema import SCHEMA, CONVERSATION_TABLES
        extracted = {row['id']:row for row in extraction}
        with self._conn:
            for table in CONVERSATION_TABLES:
                names = SCHEMA[table].split()
                for original in records[table]:
                    row = dict(original)
                    expected = int if table in ('messages','switches','checkpoints') else str
                    if type(row['id']) is not expected:
                        raise ValueError('native v2 ID type mismatch')
                    if table == 'checkpoints':
                        row['summary_json'] = json.dumps(row['summary'], sort_keys=True)
                    if table == 'attachments':
                        row.update(extracted[row['id']], reservation_id=None)
                    self._conn.execute(f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", tuple(row[name] for name in names))
            if self._conn.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('v2 native conversation foreign-key failure')

    def import_portable_records(self, records: dict[str, list[dict]]) -> None:
        """Insert fixed native columns with original typed identities, never generate IDs."""
        columns = {
            'conversations': ('id','title','created_at','updated_at','pinned','archived_at','active_branch_id','project_id'),
            'messages': ('id','conversation_id','role','content','model','created_at'),
            'switches': ('id','conversation_id','source','target','created_at'),
            'checkpoints': ('id','conversation_id','summary_json','start_message_id','end_message_id','source_hash','created_at'),
            'attachments': ('id','conversation_id','message_id','original_name','mime_type','size_bytes','sha256','relative_path','kind','extraction_status','extracted_text','reservation_id','created_at'),
        }
        with self._conn:
            for table, names in columns.items():
                for original in records.get(table, []):
                    row = dict(original)
                    expected = int if table in ('messages','switches','checkpoints') else str
                    if type(row['id']) is not expected:
                        raise ValueError('native ID type mismatch')
                    if table == 'checkpoints':
                        row['summary_json'] = json.dumps(row['summary'], sort_keys=True)
                    if table == 'attachments':
                        from li.os_attachments import IMAGE_MIMES
                        if row['kind'] != 'image' or row['mime_type'] not in IMAGE_MIMES:
                            raise ValueError('image-only attachment slice: non-image import refused')
                        row.update(extraction_status='not_applicable', extracted_text=None, reservation_id=None)
                    self._conn.execute(f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", tuple(row[name] for name in names))
            if self._conn.execute('PRAGMA foreign_key_check').fetchall() or self._conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('native conversation integrity failure')

    def _enable_wal(self) -> None:
        """Switch first-run databases to WAL despite concurrent openers.

        SQLite does not consistently apply ``busy_timeout`` while changing the
        journal mode, so concurrent desktop/gateway startup needs a bounded
        retry around this one pragma.  Other operational failures still surface
        immediately.
        """
        deadline = time.monotonic() + 5.0
        while True:
            try:
                self._conn.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)

    def _migrate_conversations(self) -> None:
        """Add organization metadata without rewriting append-only message rows."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(conversations)")}
            additions = {
                "updated_at": "updated_at TEXT",
                "pinned": "pinned INTEGER NOT NULL DEFAULT 0",
                "archived_at": "archived_at TEXT",
                "active_branch_id": "active_branch_id TEXT",
                "project_id": "project_id TEXT",
            }
            for name, definition in additions.items():
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE conversations ADD COLUMN {definition}")
            self._conn.execute(
                "UPDATE conversations SET updated_at = created_at "
                "WHERE updated_at IS NULL OR updated_at = ''"
            )
        except BaseException:
            self._conn.rollback()
            raise
        self._conn.commit()

    def _migrate_attachments(self) -> None:
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(attachments)")}
        if "reservation_id" not in columns:
            with self._conn:
                self._conn.execute("ALTER TABLE attachments ADD COLUMN reservation_id TEXT")

    def _require(self, conversation_id: str) -> None:
        self._get(conversation_id)

    def _get(self, conversation_id: str) -> Conversation:
        row = self._conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown conversation: {conversation_id}")
        return self._conversation(row)

    @staticmethod
    def _conversation(row: sqlite3.Row) -> Conversation:
        return Conversation(id=row["id"], title=row["title"], created_at=row["created_at"],
                            updated_at=row["updated_at"], pinned=bool(row["pinned"]),
                            archived_at=row["archived_at"],
                            active_branch_id=row["active_branch_id"], project_id=row["project_id"])

    @staticmethod
    def _message(row: sqlite3.Row) -> Message:
        return Message(id=row["id"], conversation_id=row["conversation_id"], role=row["role"],
                       content=row["content"], model=row["model"], created_at=row["created_at"])

    def create(self, title: str) -> Conversation:
        normalized = str(title).strip()
        if not normalized:
            raise ValueError("title must not be empty")
        now = _now()
        conversation = Conversation(id=str(uuid.uuid4()), title=normalized, created_at=now,
                                    updated_at=now, pinned=False, archived_at=None,
                                    active_branch_id=None, project_id=None)
        with self._conn:
            self._conn.execute(
                "INSERT INTO conversations(id, title, created_at, updated_at, pinned, "
                "archived_at, active_branch_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (conversation.id, conversation.title, conversation.created_at,
                 conversation.updated_at, int(conversation.pinned), conversation.archived_at,
                 conversation.active_branch_id),
            )
        return conversation

    def list(self) -> list[Conversation]:
        rows = self._conn.execute(
            "SELECT * FROM conversations ORDER BY pinned DESC, updated_at DESC, id ASC"
        ).fetchall()
        return [self._conversation(row) for row in rows]

    def rename(self, conversation_id: str, title: str) -> Conversation:
        normalized = str(title).strip()
        if not normalized:
            raise ValueError("title must not be empty")
        self._require(conversation_id)
        with self._conn:
            self._conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (normalized, _now(), conversation_id),
            )
        return self._get(conversation_id)

    def set_pinned(self, conversation_id: str, pinned: bool) -> Conversation:
        if not isinstance(pinned, bool):
            raise ValueError("pinned must be a boolean")
        self._require(conversation_id)
        with self._conn:
            self._conn.execute(
                "UPDATE conversations SET pinned = ?, updated_at = ? WHERE id = ?",
                (int(pinned), _now(), conversation_id),
            )
        return self._get(conversation_id)

    def set_archived(self, conversation_id: str, archived: bool) -> Conversation:
        if not isinstance(archived, bool):
            raise ValueError("archived must be a boolean")
        self._require(conversation_id)
        at = _now()
        with self._conn:
            self._conn.execute(
                "UPDATE conversations SET archived_at = ?, updated_at = ? WHERE id = ?",
                (at if archived else None, at, conversation_id),
            )
        return self._get(conversation_id)

    def search(self, query: str, *, archived: bool, limit: int, offset: int) -> list[Conversation]:
        if not isinstance(query, str):
            raise ValueError("query must be text")
        if not isinstance(archived, bool):
            raise ValueError("archived must be a boolean")
        if not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be positive")
        if not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be non-negative")
        escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self._conn.execute(
            "SELECT * FROM conversations "
            "WHERE archived_at IS " + ("NOT " if archived else "") + "NULL "
            "AND title LIKE ? ESCAPE '\\' COLLATE NOCASE "
            "ORDER BY pinned DESC, updated_at DESC, id ASC LIMIT ? OFFSET ?",
            (f"%{escaped}%", limit, offset),
        ).fetchall()
        return [self._conversation(row) for row in rows]

    def export(self, conversation_id: str) -> dict:
        conversation = self._get(conversation_id)
        checkpoints = self._conn.execute(
            "SELECT * FROM checkpoints WHERE conversation_id = ? ORDER BY id", (conversation_id,)
        ).fetchall()
        return {
            "conversation": {
                "id": conversation.id, "title": conversation.title,
                "created_at": conversation.created_at, "updated_at": conversation.updated_at,
                "pinned": conversation.pinned, "archived_at": conversation.archived_at,
                "active_branch_id": conversation.active_branch_id,
                "project_id": conversation.project_id,
            },
            "messages": [
                {"id": message.id, "conversation_id": message.conversation_id,
                 "role": message.role, "content": message.content, "model": message.model,
                 "created_at": message.created_at}
                for message in self.messages(conversation_id)
            ],
            "switches": [
                {"id": switch.id, "conversation_id": switch.conversation_id,
                 "source": switch.source, "target": switch.target,
                 "created_at": switch.created_at}
                for switch in self.switches(conversation_id)
            ],
            "checkpoints": [
                {"id": row["id"], "conversation_id": row["conversation_id"],
                 "summary": json.loads(row["summary_json"]),
                 "start_message_id": row["start_message_id"], "end_message_id": row["end_message_id"],
                 "source_hash": row["source_hash"], "created_at": row["created_at"]}
                for row in checkpoints
            ],
        }

    def associate_project(self, conversation_id: str, project_id: str | None) -> Conversation:
        """Associate organization metadata without touching immutable message rows."""
        self._require(conversation_id)
        if project_id is not None and (not isinstance(project_id, str) or not project_id):
            raise ValueError("project_id must be a non-empty string or null")
        with self._conn:
            self._conn.execute("UPDATE conversations SET project_id=?, updated_at=? WHERE id=?",
                               (project_id, _now(), conversation_id))
        return self._get(conversation_id)

    def project_id(self, conversation_id: str) -> str | None:
        return self._get(conversation_id).project_id

    def by_project(self, project_id: str) -> list[Conversation]:
        rows = self._conn.execute("SELECT * FROM conversations WHERE project_id=? ORDER BY updated_at DESC", (project_id,)).fetchall()
        return [self._conversation(row) for row in rows]

    def append_message(self, conversation_id: str, role: str, content: str,
                       model: str | None) -> Message:
        self._require(conversation_id)
        if role not in ROLES:
            raise ValueError(f"role must be one of {sorted(ROLES)}")
        if not isinstance(content, str) or not content:
            raise ValueError("content must not be empty")
        at = _now()
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO messages(conversation_id, role, content, model, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (conversation_id, role, content, model, at),
            )
            self._conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (at, conversation_id)
            )
        return Message(id=int(cursor.lastrowid), conversation_id=conversation_id, role=role,
                       content=content, model=model, created_at=at)

    def record_turn(self, conversation_id: str, user_content: str,
                    assistant_content: str, model: str) -> tuple[Message, Message]:
        """Atomically append one completed user/assistant turn and model switch."""
        if not isinstance(user_content, str) or not user_content:
            raise ValueError("user content must not be empty")
        if not isinstance(assistant_content, str) or not assistant_content:
            raise ValueError("assistant content must not be empty")
        if not isinstance(model, str) or not model:
            raise ValueError("model must not be empty")
        at = _now()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._require(conversation_id)
            prior = self._conn.execute(
                "SELECT model FROM messages WHERE conversation_id = ? "
                "AND role = 'assistant' AND model IS NOT NULL AND model != '' "
                "ORDER BY id DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            user_cursor = self._conn.execute(
                "INSERT INTO messages(conversation_id, role, content, model, created_at) "
                "VALUES (?, 'user', ?, NULL, ?)",
                (conversation_id, user_content, at),
            )
            assistant_cursor = self._conn.execute(
                "INSERT INTO messages(conversation_id, role, content, model, created_at) "
                "VALUES (?, 'assistant', ?, ?, ?)",
                (conversation_id, assistant_content, model, at),
            )
            previous_model = prior["model"] if prior else None
            if previous_model and previous_model != model:
                self._conn.execute(
                    "INSERT INTO switches(conversation_id, source, target, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (conversation_id, previous_model, model, at),
                )
            self._conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (at, conversation_id)
            )
        except BaseException:
            self._conn.rollback()
            raise
        self._conn.commit()
        return (
            Message(id=int(user_cursor.lastrowid), conversation_id=conversation_id,
                    role="user", content=user_content, model=None, created_at=at),
            Message(id=int(assistant_cursor.lastrowid), conversation_id=conversation_id,
                    role="assistant", content=assistant_content, model=model, created_at=at),
        )

    def recent(self, conversation_id: str, limit: int) -> list[Message]:
        self._require(conversation_id)
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
        return [self._message(row) for row in reversed(rows)]

    def messages(self, conversation_id: str) -> list[Message]:
        """Return the immutable source history in chronological order."""
        self._require(conversation_id)
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)
        ).fetchall()
        return [self._message(row) for row in rows]

    def record_switch(self, conversation_id: str, source: str, target: str) -> None:
        self._require(conversation_id)
        if not source or not target:
            raise ValueError("source and target are required")
        at = _now()
        with self._conn:
            self._conn.execute(
                "INSERT INTO switches(conversation_id, source, target, created_at) VALUES (?, ?, ?, ?)",
                (conversation_id, source, target, at),
            )
            self._conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (at, conversation_id)
            )

    def switches(self, conversation_id: str) -> list[ModelSwitch]:
        self._require(conversation_id)
        rows = self._conn.execute(
            "SELECT * FROM switches WHERE conversation_id = ? ORDER BY id", (conversation_id,)
        ).fetchall()
        return [ModelSwitch(id=row["id"], conversation_id=row["conversation_id"],
                            source=row["source"], target=row["target"],
                            created_at=row["created_at"]) for row in rows]

    def checkpoint(self, conversation_id: str, summary: dict, start_id: int, end_id: int,
                   source_hash: str) -> Checkpoint:
        self._require(conversation_id)
        if not isinstance(summary, dict) or not source_hash:
            raise ValueError("summary and source_hash are required")
        rows = self._conn.execute(
            "SELECT id FROM messages WHERE conversation_id = ? AND id IN (?, ?)",
            (conversation_id, start_id, end_id),
        ).fetchall()
        if len(rows) != 2 or start_id > end_id:
            raise ValueError("checkpoint range must belong to the conversation")
        at = _now()
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO checkpoints(conversation_id, summary_json, start_message_id, "
                "end_message_id, source_hash, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, json.dumps(summary, sort_keys=True), start_id, end_id,
                 source_hash, at),
            )
            self._conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (at, conversation_id)
            )
        return Checkpoint(id=int(cursor.lastrowid), conversation_id=conversation_id,
                          summary=summary, start_message_id=start_id, end_message_id=end_id,
                          source_hash=source_hash, created_at=at)
