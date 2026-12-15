"""Durable, bounded project memory; it never discovers projects by scanning."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import json
import hashlib
import sqlite3
import uuid
from typing import Any


_WINDOWS_DENIED_TOP_LEVEL = frozenset({"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information", "recovery", "perflogs"})
_REFRESH_MODES = frozenset({"qrag_current", "manifest_then_live", "manifest_current", "live_current"})


def is_windows_protected_or_broad(value: str | Path) -> bool:
    """Pure lexical policy for native-drive and WSL drive spellings."""
    text = str(value).replace("\\", "/").lower()
    native = re.match(r"^[a-z]:/*(.*)$", text)
    wsl = re.match(r"^/mnt/[a-z]/*(.*)$", text)
    match = native or wsl
    if match is None:
        return False
    parts: list[str] = []
    for part in (match.group(1) or "").split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if not parts:
                return True
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        return True
    top = parts[0]
    return top in _WINDOWS_DENIED_TOP_LEVEL or (top == "users" and len(parts) == 1)


def canonical_project_root(value: str | Path, *, platform: str | None = None) -> str:
    raw = str(value)
    if not raw or "\x00" in raw or raw.startswith(("\\\\", "//")):
        raise ValueError("project root is unsafe")
    if is_windows_protected_or_broad(raw):
        raise ValueError("project root is protected or too broad")
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", raw)
    native_windows = (platform or __import__("os").name) == "nt"
    if match and native_windows:
        # Preserve native drive identity instead of treating a Windows path as
        # a relative POSIX filename.  Existence is checked by the native host.
        raw = match.group(1).upper() + ":\\" + match.group(2).replace("/", "\\")
    path = Path(raw) if native_windows else (Path("/mnt") / match.group(1).lower() / match.group(2).replace("\\", "/") if match else Path(raw))
    if not path.is_absolute() or not path.exists() or not path.is_dir() or path.is_symlink():
        raise ValueError("project root must be an existing absolute directory")
    path = path.resolve()
    if is_windows_protected_or_broad(path):
        raise ValueError("project root is protected or too broad")
    # Python's WindowsPath implementation raises on is_mount() under a
    # non-native test host.  The lexical drive-root policy above has already
    # rejected broad Windows roots; retain the native mount check where it is
    # supported without making ordinary safe projects unusable in that host.
    try:
        is_mount = path.is_mount()
    except NotImplementedError:
        is_mount = False
    if path in {Path("/"), Path.home().resolve()} or is_mount:
        raise ValueError("project root is too broad")
    return str(path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Project:
    id: str
    root: str
    name: str
    created_at: str
    updated_at: str
    active: bool


class ProjectStore:
    MAX_SUMMARY_CHARS = 8_000
    MAX_LIST_ITEMS = 64
    MAX_LIST_ITEM_CHARS = 300
    MAX_RECEIPT_CHARS = 4_000
    MAX_CURRENT_BYTES = 1_000_000
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, timeout=2.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=2000")
        self._migrate()

    def _migrate(self) -> None:
        with self._conn:
            self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, root TEXT UNIQUE NOT NULL, name TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS project_details (project_id TEXT PRIMARY KEY REFERENCES projects(id), summary TEXT NOT NULL DEFAULT '', entrypoints TEXT NOT NULL DEFAULT '[]', config_notes TEXT NOT NULL DEFAULT '[]', source_hash TEXT, current_hash TEXT, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS refreshes (id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), status TEXT NOT NULL, truth TEXT NOT NULL, complete INTEGER NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS retrievals (id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), source TEXT NOT NULL, path TEXT, content_hash TEXT, line_start INTEGER, line_end INTEGER, excerpt TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), operation TEXT NOT NULL, before_hash TEXT, after_hash TEXT, diff TEXT, checkpoint_id TEXT, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), label TEXT NOT NULL, command TEXT NOT NULL, status TEXT NOT NULL, evidence TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS project_conversations (project_id TEXT NOT NULL REFERENCES projects(id), conversation_id TEXT NOT NULL, PRIMARY KEY(project_id, conversation_id));
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_project ON projects(active) WHERE active = 1;
            """)
            # Additive migration keeps existing Task-4 databases usable.
            refresh_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(refreshes)")}
            for column, ddl in (("manifest_generation", "TEXT"), ("verified_current", "INTEGER NOT NULL DEFAULT 0"), ("mode", "TEXT")):
                if column not in refresh_columns:
                    self._conn.execute(f"ALTER TABLE refreshes ADD COLUMN {column} {ddl}")
            retrieval_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(retrievals)")}
            for column, ddl in (("manifest_generation", "TEXT"), ("verified_at", "TEXT"), ("verified_current", "INTEGER NOT NULL DEFAULT 0")):
                if column not in retrieval_columns:
                    self._conn.execute(f"ALTER TABLE retrievals ADD COLUMN {column} {ddl}")

    def close(self) -> None:
        self._conn.close()

    @classmethod
    def open_portable_readonly(cls, path: Path):
        """Existing native fixture only; no schema/WAL mutation on export."""
        store = cls.__new__(cls)
        store.path = Path(path)
        wal = Path(str(store.path) + '-wal')
        if wal.exists() and wal.stat().st_size:
            raise ValueError('non-quiescent WAL fixture refused; close all writers first')
        store._conn = sqlite3.connect(store.path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
        store._conn.row_factory = sqlite3.Row
        return store

    def export_portable_projects(self, project_ids: list[str]) -> tuple[list[dict], dict]:
        if any(type(value) is not str or not value for value in project_ids) or len(set(project_ids)) != len(project_ids):
            raise ValueError('invalid project selection')
        records, unsupported = [], {}
        for pid in project_ids:
            row = self._conn.execute('SELECT id,root,name,created_at,updated_at,active FROM projects WHERE id=?', (pid,)).fetchone()
            if row is None:
                raise ValueError('missing selected project')
            records.append(dict(row))
            inventory = {}
            details = self._conn.execute('SELECT summary,entrypoints,config_notes,source_hash,current_hash FROM project_details WHERE project_id=?', (pid,)).fetchone()
            if details is not None and (details['summary'] != '' or json.loads(details['entrypoints']) != [] or json.loads(details['config_notes']) != [] or details['source_hash'] is not None or details['current_hash'] is not None):
                inventory['project_details'] = 1
            for table in ('refreshes','retrievals','changes','tests'):
                count = self._conn.execute(f'SELECT count(*) FROM {table} WHERE project_id=?', (pid,)).fetchone()[0]
                if count:
                    inventory[table] = count
            if inventory:
                unsupported[pid] = inventory
        return records, unsupported

    def export_portable_projects_v2(self, project_ids):
        from li.portable_migration import SCHEMA
        projects, _ = self.export_portable_projects(project_ids)
        histories = {table:[] for table in ('project_details','refreshes','retrievals','changes','tests')}
        for table in histories:
            for pid in project_ids:
                for raw in self._conn.execute(f"SELECT {','.join(SCHEMA[table].split())} FROM {table} WHERE project_id=?", (pid,)):
                    row = dict(raw)
                    if table == 'project_details':
                        for key in ('entrypoints','config_notes'): row[key] = json.loads(row[key])
                    histories[table].append(row)
        return projects, histories

    def import_portable_projects_v2(self, projects, associations, histories, active_project_id):
        from li.portable_migration import SCHEMA
        with self._conn:
            for row in projects:
                if type(row['id']) is not str:
                    raise ValueError('native v2 project ID type mismatch')
                self._conn.execute('INSERT INTO projects(id,root,name,created_at,updated_at,active) VALUES (?,?,?,?,?,?)', tuple(row[k] for k in ('id','root','name','created_at','updated_at'))+(int(row['id']==active_project_id),))
            for table in ('project_details','refreshes','retrievals','changes','tests'):
                names = SCHEMA[table].split()
                for original in histories[table]:
                    row = dict(original)
                    if type(row['project_id']) is not str or (table != 'project_details' and type(row['id']) is not int):
                        raise ValueError('native v2 history ID type mismatch')
                    if table == 'project_details':
                        for key in ('entrypoints','config_notes'): row[key] = json.dumps(row[key])
                    self._conn.execute(f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})", tuple(row[name] for name in names))
            self._conn.executemany('INSERT INTO project_conversations VALUES (?,?)', associations)
            if self._conn.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('v2 native project foreign-key failure')

    def import_portable_projects(self, projects: list[dict], associations: list[tuple[str, str]]) -> None:
        with self._conn:
            for row in projects:
                if type(row['id']) is not str:
                    raise ValueError('native project ID type mismatch')
                self._conn.execute('INSERT INTO projects(id,root,name,created_at,updated_at,active) VALUES (?,?,?,?,?,0)', tuple(row[name] for name in ('id','root','name','created_at','updated_at')))
                self._conn.execute('INSERT INTO project_details(project_id,updated_at) VALUES (?,?)', (row['id'], row['updated_at']))
            self._conn.executemany('INSERT INTO project_conversations(project_id,conversation_id) VALUES (?,?)', associations)
            if self._conn.execute('PRAGMA foreign_key_check').fetchall() or self._conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('native project integrity failure')

    def __enter__(self): return self
    def __exit__(self, *_): self.close()

    def _row(self, row: sqlite3.Row) -> Project:
        return Project(row["id"], row["root"], row["name"], row["created_at"], row["updated_at"], bool(row["active"]))

    def add_project(self, root: str | Path, name: str, *, active: bool = False) -> Project:
        canonical, label, now = canonical_project_root(root), str(name).strip(), _now()
        if not label:
            raise ValueError("project name required")
        with self._conn:
            row = self._conn.execute("SELECT * FROM projects WHERE root=?", (canonical,)).fetchone()
            if row:
                self._conn.execute("UPDATE projects SET name=?, updated_at=? WHERE id=?", (label, now, row["id"]))
                project_id = row["id"]
            else:
                project_id = uuid.uuid4().hex
                self._conn.execute("INSERT INTO projects VALUES (?,?,?,?,?,0)", (project_id, canonical, label, now, now))
            if active:
                self._conn.execute("UPDATE projects SET active=0")
                self._conn.execute("UPDATE projects SET active=1, updated_at=? WHERE id=?", (now, project_id))
        return self.get(project_id)

    def get(self, project_id: str) -> Project:
        row = self._conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None: raise KeyError("project not found")
        return self._row(row)
    def list(self) -> list[Project]: return [self._row(row) for row in self._conn.execute("SELECT * FROM projects ORDER BY created_at")]
    def current(self) -> Project:
        row = self._conn.execute("SELECT * FROM projects WHERE active=1").fetchone()
        if row is None: raise KeyError("no active project")
        return self._row(row)
    def select(self, project_id: str) -> Project:
        self.get(project_id)
        with self._conn:
            self._conn.execute("UPDATE projects SET active=0")
            self._conn.execute("UPDATE projects SET active=1,updated_at=? WHERE id=?", (_now(), project_id))
        return self.get(project_id)

    def update_summary(self, project_id: str, *, summary: str, entrypoints: list[str], config_notes: list[str], source_hash: str | None, current_hash: str | None) -> None:
        self.get(project_id)
        lists = (entrypoints, config_notes)
        valid_hash = lambda value: value is None or (isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value))
        if not isinstance(summary, str) or not summary.strip() or len(summary) > self.MAX_SUMMARY_CHARS or not all(isinstance(items, list) and 1 <= len(items) <= self.MAX_LIST_ITEMS and all(isinstance(item, str) and item.strip() and len(item) <= self.MAX_LIST_ITEM_CHARS for item in items) for items in lists) or not valid_hash(source_hash) or not valid_hash(current_hash):
            raise ValueError("project details must be text lists")
        with self._conn:
            self._conn.execute("INSERT INTO project_details(project_id,summary,entrypoints,config_notes,source_hash,current_hash,updated_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET summary=excluded.summary,entrypoints=excluded.entrypoints,config_notes=excluded.config_notes,source_hash=excluded.source_hash,current_hash=excluded.current_hash,updated_at=excluded.updated_at", (project_id, summary, json.dumps(entrypoints), json.dumps(config_notes), source_hash, current_hash, _now()))

    def summary(self, project_id: str) -> dict:
        self.get(project_id)
        row = self._conn.execute("SELECT * FROM project_details WHERE project_id=?", (project_id,)).fetchone()
        if row is None: return {"summary": "", "entrypoints": [], "config_notes": [], "source_hash": None, "current_hash": None}
        data = dict(row); data["entrypoints"] = json.loads(data["entrypoints"]); data["config_notes"] = json.loads(data["config_notes"]); return data

    def record_refresh(self, project_id: str, *, status: str, truth: str, complete: bool, manifest_generation: str | None = None, verified_current: bool = False, mode: str | None = None) -> None:
        if type(complete) is not bool or type(verified_current) is not bool or not isinstance(status, str) or not isinstance(truth, str): raise ValueError("invalid refresh fields")
        allowed = {("complete", "CONFIRMED", True), ("incomplete", "PARTIAL", False), ("unavailable", "NOT_CHECKED", False), ("no_match", "NO_MATCH", False)}
        if (status, truth, complete) not in allowed: raise ValueError("contradictory refresh truth")
        if manifest_generation is not None and not isinstance(manifest_generation, str): raise ValueError("invalid refresh fields")
        if mode is not None and mode not in _REFRESH_MODES: raise ValueError("invalid refresh mode")
        if verified_current and (status, truth, complete) != ("complete", "CONFIRMED", True): raise ValueError("unavailable refresh cannot be current")
        self.get(project_id)
        with self._conn: self._conn.execute("INSERT INTO refreshes(project_id,status,truth,complete,created_at,manifest_generation,verified_current,mode) VALUES (?,?,?,?,?,?,?,?)", (project_id, status, truth, int(complete), _now(), manifest_generation, int(verified_current), mode))
    def record_retrieval(self, project_id: str, **fields) -> None:
        required = {"source", "path", "content_hash", "line_start", "line_end", "excerpt", "status"}
        if set(fields) - (required | {"manifest_generation", "verified_at", "verified_current"}) or not required <= set(fields): raise ValueError("invalid retrieval fields")
        if not isinstance(fields["source"], str) or not fields["source"] or fields["status"] not in {"CONFIRMED", "PARTIAL", "NOT_CHECKED", "NO_MATCH"} or not isinstance(fields["path"], (str, type(None))) or not isinstance(fields["content_hash"], (str, type(None))) or not isinstance(fields["excerpt"], (str, type(None))): raise ValueError("invalid retrieval fields")
        for key in ("line_start", "line_end"):
            if fields[key] is not None and (type(fields[key]) is not int or fields[key] < 1): raise ValueError("invalid retrieval line")
        if fields.get("verified_current", False) is not False and type(fields.get("verified_current")) is not bool: raise ValueError("invalid retrieval verification")
        current = fields.get("verified_current") is True
        if current:
            project = self.get(project_id); path = fields["path"]
            if fields["status"] != "CONFIRMED" or not path or not fields["content_hash"] or not re.fullmatch(r"[0-9a-f]{64}", fields["content_hash"]): raise ValueError("current citation requires path and hash")
            try: resolved = Path(path).resolve(); root = Path(project.root).resolve()
            except OSError as exc: raise ValueError("invalid current citation") from exc
            if not _is_within(resolved, root) or not resolved.is_file() or any(part.lower() in {".git", ".ssh", ".env"} or any(token in part.lower() for token in ("secret", "token", "password", "credential", "private", "apikey", "api_key")) for part in resolved.parts): raise ValueError("invalid current citation")
            verified_at = fields.get("verified_at")
            try:
                stamp = datetime.fromisoformat(verified_at[:-1] + "+00:00") if isinstance(verified_at, str) and verified_at.endswith("Z") else None
            except ValueError: stamp = None
            if stamp is None or stamp.tzinfo != timezone.utc or resolved.stat().st_size > self.MAX_CURRENT_BYTES: raise ValueError("invalid current citation")
            data = resolved.read_bytes()
            if _sha256(data) != fields["content_hash"]: raise ValueError("current citation hash mismatch")
            if fields["line_start"] is not None and fields["line_end"] is not None and fields["line_end"] > len(data.decode("utf-8", "replace").splitlines()): raise ValueError("invalid retrieval line")
        elif fields["line_start"] is not None or fields["line_end"] is not None or fields["excerpt"]:
            raise ValueError("text citation requires current verification")
        if fields["line_start"] is not None and fields["line_end"] is not None and fields["line_start"] > fields["line_end"]: raise ValueError("invalid retrieval line")
        generation = fields.get("manifest_generation")
        if generation is not None and (not isinstance(generation, str) or not generation.strip() or len(generation) > 200): raise ValueError("invalid manifest generation")
        fields.setdefault("manifest_generation", None); fields.setdefault("verified_at", None); fields.setdefault("verified_current", False)
        self.get(project_id)
        with self._conn: self._conn.execute("INSERT INTO retrievals(project_id,source,path,content_hash,line_start,line_end,excerpt,status,created_at,manifest_generation,verified_at,verified_current) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (project_id, fields["source"], fields["path"], fields["content_hash"], fields["line_start"], fields["line_end"], fields["excerpt"], fields["status"], _now(), fields["manifest_generation"], fields["verified_at"], int(fields["verified_current"])))
    def record_change(self, project_id: str, *, operation: str, before_hash: str | None, after_hash: str | None, diff: str, checkpoint_id: str | None) -> None:
        valid_hash = lambda value: value is None or (isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value))
        if operation not in {"create", "amend", "restore", "audit"} or not valid_hash(before_hash) or not valid_hash(after_hash) or not valid_hash(checkpoint_id) or not isinstance(diff, str) or len(diff) > self.MAX_RECEIPT_CHARS: raise ValueError("invalid change receipt")
        self.get(project_id)
        with self._conn: self._conn.execute("INSERT INTO changes(project_id,operation,before_hash,after_hash,diff,checkpoint_id,created_at) VALUES (?,?,?,?,?,?,?)", (project_id, operation, before_hash, after_hash, diff, checkpoint_id, _now()))
    def record_test(self, project_id: str, *, label: str, command: str, status: str, evidence: str) -> None:
        if not isinstance(label, str) or not label.strip() or len(label) > 300 or not isinstance(command, str) or not command.strip() or len(command) > 1000 or status not in {"passed", "failed", "error", "skipped"} or not isinstance(evidence, str) or len(evidence) > self.MAX_RECEIPT_CHARS: raise ValueError("invalid test receipt")
        self.get(project_id)
        with self._conn: self._conn.execute("INSERT INTO tests(project_id,label,command,status,evidence,created_at) VALUES (?,?,?,?,?,?)", (project_id, label, command, status, evidence, _now()))
    def _rows(self, table: str, project_id: str) -> list[dict]: return [dict(row) for row in self._conn.execute(f"SELECT * FROM {table} WHERE project_id=? ORDER BY id", (project_id,))]
    def refreshes(self, project_id: str): return self._rows("refreshes", project_id)
    def retrievals(self, project_id: str): return self._rows("retrievals", project_id)
    def changes(self, project_id: str): return self._rows("changes", project_id)
    def tests(self, project_id: str): return self._rows("tests", project_id)
    def associate_conversation(self, project_id: str, conversation_id: str) -> None:
        self.get(project_id); self._conn.execute("INSERT OR IGNORE INTO project_conversations VALUES (?,?)", (project_id, conversation_id)); self._conn.commit()
    def conversations(self, project_id: str) -> list[str]: return [row[0] for row in self._conn.execute("SELECT conversation_id FROM project_conversations WHERE project_id=?", (project_id,))]
