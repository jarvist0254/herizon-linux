"""Private, per-user root-scoped file metadata and current-read verification."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import sqlite3
import stat
import struct
import threading
import time
import uuid

from li.os_assistance_preferences import private_directory
from li.os_assistance_protocol import Citation, CurrentRead, RootRecord, SearchHit, SearchPage


_SCHEMA_VERSION = 1
_MAX_WATCHED_DIRECTORIES = 1024
_MAX_DIRECTORY_ENTRIES = 10_000
_SEARCH_BATCH_ROWS = 4
_SEARCH_SLOTS = 2
_MAX_SEARCH_CURSORS = 256
_SEARCH_CURSOR_TTL = 600.0
_MAX_SEARCH_SECONDS = 30.0
_IN_MODIFY = 0x00000002
_IN_ATTRIB = 0x00000004
_IN_CLOSE_WRITE = 0x00000008
_IN_MOVED_FROM = 0x00000040
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_DELETE = 0x00000200
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800
_IN_UNMOUNT = 0x00002000
_IN_Q_OVERFLOW = 0x00004000
_IN_IGNORED = 0x00008000
_IN_ONLYDIR = 0x01000000
_INOTIFY_MASK = (
    _IN_MODIFY | _IN_ATTRIB | _IN_CLOSE_WRITE | _IN_MOVED_FROM | _IN_MOVED_TO
    | _IN_CREATE | _IN_DELETE | _IN_DELETE_SELF | _IN_MOVE_SELF | _IN_UNMOUNT | _IN_ONLYDIR
)
_PSEUDO_FILESYSTEMS = frozenset({
    "autofs", "bpf", "cgroup", "cgroup2", "configfs", "debugfs", "devpts",
    "devtmpfs", "hugetlbfs", "mqueue", "nsfs", "proc", "pstore", "ramfs",
    "securityfs", "sysfs", "tracefs", "rpc_pipefs", "fusectl",
})
_SECRET_DIRECTORIES = frozenset({
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".password-store",
    "keyrings",
})
_SECRET_FILES = frozenset({
    ".netrc", ".npmrc", ".pypirc", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "authorized_keys", "known_hosts", "credentials", "credentials.json", "secrets.json",
})
_SECRET_SUFFIXES = (".pem", ".p12", ".pfx", ".key")


class StaleCitation(PermissionError):
    """A citation no longer names readable bytes under its registered root."""


class StaleCursor(ValueError):
    """A resumable scan/search cursor is expired, altered, or belongs elsewhere."""


class ManifestUnavailable(PermissionError):
    """The private index or selected scope cannot be used safely."""


class _RestartRequired(RuntimeError):
    pass


class _TimeSliceExpired(Exception):
    pass


class _WatchInvalidated(Exception):
    def __init__(self, reason: str):
        self.reason = reason


class FileManifest:
    """A rebuildable SQLite index whose citations are re-opened before release.

    ``state_dir`` and ``cache_dir`` are the user's XDG base directories. The
    manifest adds a private ``herizon/index`` child beneath each one. ``limits``
    and ``clock`` are keyword-only seams used to exercise bounded behavior.
    """

    def __init__(self, state_dir: Path, cache_dir: Path, *, limits: dict[str, int | float] | None = None, clock=time.monotonic):
        self._uid = os.geteuid() if os.name == "posix" else None
        self._limits = {
            "file_limit": 10_000,
            "text_file_bytes": 1024 * 1024,
            "total_text_bytes": 128 * 1024 * 1024,
            "depth": 32,
            "readers": 2,
            "slice_seconds": 30.0,
            "page_size": 100,
        }
        if limits is not None:
            if type(limits) is not dict or set(limits) - set(self._limits):
                raise ValueError("Unknown manifest limit")
            for name, value in limits.items():
                expected_numeric = type(value) in (int, float)
                if not expected_numeric or value <= 0 or value > self._limits[name]:
                    raise ValueError("Manifest limits may be lowered, not expanded")
                if name != "slice_seconds" and type(value) is not int:
                    raise ValueError("Manifest count and byte limits must be integers")
                self._limits[name] = value
        self._clock = clock
        self._db_lock = threading.RLock()
        self._reader_slots = threading.BoundedSemaphore(int(self._limits["readers"]))
        self._search_slots = threading.BoundedSemaphore(_SEARCH_SLOTS)
        self._watch_lock = threading.RLock()
        self._cursor_lock = threading.RLock()
        self._search_cursors: dict[str, tuple[float, dict[str, object]]] = {}
        self._watch_fds: dict[str, int] = {}
        self._watch_status: dict[str, str] = {}
        self._watch_paths: dict[str, set[str]] = {}
        self._state_index_dir = Path(state_dir).expanduser().absolute() / "herizon" / "index"
        self._cache_index_dir = Path(cache_dir).expanduser().absolute() / "herizon" / "index"
        self._database = self._state_index_dir / "index.sqlite3"
        self._closed = False
        self._connection: sqlite3.Connection | None = None
        try:
            with private_directory(self._state_index_dir) as state_fd:
                with private_directory(self._cache_index_dir):
                    self._connection = self._open_database(state_fd)
                    self._initialize_schema()
        except PermissionError:
            if self._connection is not None:
                self._connection.close()
            raise ManifestUnavailable("Private manifest storage is unsafe") from None

    def close(self) -> None:
        """Close this instance's SQLite connection and all Linux watches."""
        with self._db_lock:
            if self._closed:
                return
            self._closed = True
            self._connection.close()
        with self._watch_lock:
            for watch_fd in self._watch_fds.values():
                _close_fd(watch_fd)
            self._watch_fds.clear()
            self._watch_paths.clear()
            self._watch_status.clear()

    def _load_search_cursor(self, token: str, query_hash: str, root_ids: list[str]) -> dict[str, object]:
        if type(token) is not str or not token or len(token) > 512:
            raise StaleCursor("Search cursor is invalid")
        now = self._clock()
        with self._cursor_lock:
            expired = [key for key, (expiry, _state) in self._search_cursors.items() if expiry <= now]
            for key in expired:
                del self._search_cursors[key]
            record = self._search_cursors.get(token)
            if record is None:
                raise StaleCursor("Search cursor is expired or unknown")
            _expiry, state = record
            if state["query"] != query_hash or state["roots"] != tuple(root_ids):
                raise StaleCursor("Search cursor does not match this query and root scope")
            return {
                "positions": dict(state["positions"]),
                "done": list(state["done"]),
                "resume": dict(state["resume"]),
                "generations": dict(state["generations"]),
            }

    def _store_search_cursor(self, query_hash: str, root_ids: list[str], *, positions: dict[str, str], done: set[str],
                             generations: dict[str, int], resume: dict[str, str]) -> str:
        token = secrets.token_urlsafe(24)
        state: dict[str, object] = {
            "query": query_hash,
            "roots": tuple(root_ids),
            "positions": dict(positions),
            "done": tuple(sorted(done)),
            "generations": dict(generations),
            "resume": dict(resume),
        }
        now = self._clock()
        with self._cursor_lock:
            expired = [key for key, (expiry, _state) in self._search_cursors.items() if expiry <= now]
            for key in expired:
                del self._search_cursors[key]
            while len(self._search_cursors) >= _MAX_SEARCH_CURSORS:
                del self._search_cursors[next(iter(self._search_cursors))]
            self._search_cursors[token] = (now + _SEARCH_CURSOR_TTL, state)
        return token

    def _start_watcher(self, root_id: str, root_fd: int) -> None:
        with self._watch_lock:
            prior = self._watch_fds.pop(root_id, None)
            _close_fd(prior)
            self._watch_paths.pop(root_id, None)
            try:
                watch_fd = _inotify_init()
            except OSError:
                self._watch_status[root_id] = "watch_unavailable"
                return
            self._watch_fds[root_id] = watch_fd
            self._watch_paths[root_id] = set()
            self._watch_status[root_id] = "active"
        self._register_directory_watch(root_id, root_fd, "")

    def _register_directory_watch(self, root_id: str, directory_fd: int, relative_path: str) -> None:
        with self._watch_lock:
            status = self._watch_status.get(root_id)
            if status != "active":
                return
            watched = self._watch_paths[root_id]
            if relative_path in watched:
                return
            if len(watched) >= _MAX_WATCHED_DIRECTORIES:
                self._watch_status[root_id] = "watch_limit"
                return
            watch_fd = self._watch_fds[root_id]
        try:
            _inotify_add_watch(watch_fd, f"/proc/self/fd/{directory_fd}")
        except OSError:
            with self._watch_lock:
                self._watch_status[root_id] = "watch_unavailable"
            return
        with self._watch_lock:
            if self._watch_status.get(root_id) == "active":
                watched.add(relative_path)

    def _watch_problem(self, root_id: str) -> str | None:
        with self._watch_lock:
            status = self._watch_status.get(root_id, "watch_lost")
            return None if status == "active" else status

    def _drain_watch_events(self, root_id: str) -> str | None:
        with self._watch_lock:
            status = self._watch_status.get(root_id, "watch_lost")
            watch_fd = self._watch_fds.get(root_id)
        if status != "active" or watch_fd is None:
            return status
        header = struct.Struct("=iIII")
        try:
            while True:
                try:
                    raw = os.read(watch_fd, 256 * 1024)
                except BlockingIOError:
                    return None
                if not raw:
                    return None
                offset = 0
                while offset < len(raw):
                    if len(raw) - offset < header.size:
                        return self._fail_watch(root_id, "watch_lost")
                    wd, mask, _cookie, name_length = header.unpack_from(raw, offset)
                    offset += header.size + name_length
                    if offset > len(raw):
                        return self._fail_watch(root_id, "watch_lost")
                    if mask & _IN_Q_OVERFLOW:
                        return self._fail_watch(root_id, "watch_overflow")
                    if mask & _IN_IGNORED or wd < 0:
                        return self._fail_watch(root_id, "watch_lost")
                    if mask & _INOTIFY_MASK:
                        return self._fail_watch(root_id, "watch_event")
        except OSError:
            return self._fail_watch(root_id, "watch_lost")

    def _fail_watch(self, root_id: str, reason: str) -> str:
        with self._watch_lock:
            self._watch_status[root_id] = reason
        return reason

    def add_root(self, path: Path) -> RootRecord:
        requested = Path(path).expanduser()
        try:
            canonical = Path(os.path.abspath(requested))
            fd, identity = _open_root(canonical, self._uid)
        except (OSError, ValueError, ManifestUnavailable) as exc:
            raise ValueError("Selected root is not a safe readable directory") from None
        else:
            _close_fd(fd)

        path_text = str(canonical)
        with self._db_lock:
            existing = self._connection.execute(
                "SELECT root_id, identity, generation FROM roots WHERE path=? AND revoked=0", (path_text,)
            ).fetchone()
            if existing is not None and existing[1] == identity["canonical"]:
                return RootRecord(existing[0], existing[1], path_text, existing[2])
            root_id = uuid.uuid4().hex
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                self._connection.execute(
                    "INSERT INTO roots(root_id,path,identity,device,inode,uid,mount_id,filesystem,generation,current_generation,revoked) "
                    "VALUES(?,?,?,?,?,?,?,?,0,NULL,0)",
                    (root_id, path_text, identity["canonical"], identity["device"], identity["inode"], identity["uid"], identity["mount_id"], identity["filesystem"]),
                )
                self._connection.commit()
            except sqlite3.DatabaseError:
                self._connection.rollback()
                raise ManifestUnavailable("Root registration could not be stored safely") from None
        return RootRecord(root_id, identity["canonical"], path_text, 0)

    def revoke_root(self, root_id: str) -> None:
        _validate_root_id(root_id)
        with self._db_lock:
            row = self._connection.execute("SELECT current_generation FROM roots WHERE root_id=? AND revoked=0", (root_id,)).fetchone()
            if row is None:
                raise StaleCitation("Selected root is no longer authorized")
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute("UPDATE roots SET revoked=1,current_generation=NULL WHERE root_id=?", (root_id,))
            self._connection.execute("UPDATE generations SET status='stale',stale_reason='root_revoked',cursor_token=NULL WHERE root_id=?", (root_id,))
            self._connection.commit()
        with self._watch_lock:
            _close_fd(self._watch_fds.pop(root_id, None))
            self._watch_paths.pop(root_id, None)
            self._watch_status.pop(root_id, None)

    def list_roots(self) -> tuple[RootRecord, ...]:
        with self._db_lock:
            rows = self._connection.execute(
                "SELECT root_id,path,identity,generation FROM roots WHERE revoked=0 ORDER BY path"
            ).fetchall()
        roots: list[RootRecord] = []
        for root_id, path_text, identity, generation in rows:
            try:
                current = self._verified_root(root_id)
            except StaleCitation:
                continue
            roots.append(RootRecord(root_id, identity, path_text, generation))
            _close_fd(current[0])
        return tuple(roots)

    def root_path(self, root_id: str) -> Path:
        fd, row, _identity = self._verified_root(root_id)
        _close_fd(fd)
        return Path(row["path"])

    def reconcile(self, root_id: str, cursor: str | None = None, *, _deadline: float | None = None) -> SearchPage:
        _validate_root_id(root_id)
        root_fd, root_row, identity = self._verified_root(root_id)
        try:
            reader_wait = 30.0 if _deadline is None else max(0.0, _deadline - self._clock())
            if not self._reader_slots.acquire(timeout=reader_wait):
                if _deadline is not None and self._clock() >= _deadline:
                    raise _TimeSliceExpired
                raise ManifestUnavailable("The bounded index readers are busy")
            try:
                if cursor is None:
                    self._start_watcher(root_id, root_fd)
                else:
                    watch_reason = self._drain_watch_events(root_id) or self._watch_problem(root_id)
                    if watch_reason in {"watch_event", "watch_overflow", "watch_lost"}:
                        if root_row["current_generation"] is not None:
                            self._mark_generation_stale(root_id, root_row["current_generation"], watch_reason)
                        raise StaleCursor("Filesystem observation was interrupted; restart reconciliation")
                generation, state = self._prepare_generation(root_row, root_fd, identity, cursor, _deadline)
                watch_problem = self._watch_problem(root_id)
                if watch_problem:
                    state["partial_reasons"] = sorted(set(state["partial_reasons"]) | {watch_problem})
                return self._run_generation(root_row, identity, root_fd, generation, state, _deadline)
            finally:
                self._reader_slots.release()
        finally:
            _close_fd(root_fd)

    def search(self, query: str, root_ids: list[str], cursor: str | None = None, *, _deadline: float | None = None) -> SearchPage:
        if type(query) is not str or not query or len(query) > 4096:
            raise ValueError("Search query must be non-empty text of at most 4096 characters")
        if type(root_ids) is not list or len(root_ids) > 32 or any(type(item) is not str for item in root_ids):
            raise ValueError("Search root IDs must be a bounded list")
        if len(set(root_ids)) != len(root_ids):
            raise ValueError("Search root IDs must be unique")
        if not root_ids:
            return SearchPage((), None, True, None)
        for root_id in root_ids:
            _validate_root_id(root_id)

        query_hash = hashlib.sha256(query.casefold().encode("utf-8")).hexdigest()
        search_deadline = self._clock() + _MAX_SEARCH_SECONDS
        if _deadline is not None:
            search_deadline = min(search_deadline, _deadline)
        positions: dict[str, str] = {}
        done: set[str] = set()
        resume: dict[str, str] = {}
        expected_generations: dict[str, int] = {}
        if cursor is not None:
            decoded = self._load_search_cursor(cursor, query_hash, root_ids)
            positions = decoded["positions"]
            done_values = decoded["done"]
            resume = decoded["resume"]
            expected_generations = decoded["generations"]
            if (not isinstance(positions, dict) or not isinstance(resume, dict)
                    or not isinstance(expected_generations, dict) or not isinstance(done_values, list)):
                raise StaleCursor("Search cursor is invalid")
            for item in done_values:
                if type(item) is not str or item not in root_ids:
                    raise StaleCursor("Search cursor contains an unselected root")
                done.add(item)
            for item, path in positions.items():
                if type(item) is not str or item not in root_ids or type(path) is not str or len(path) > 4096:
                    raise StaleCursor("Search cursor position is invalid")
            resume_items = list(resume.items())
            for item, root_cursor in resume_items:
                if item not in root_ids or type(root_cursor) is not str:
                    raise StaleCursor("Search cursor contains an unselected root")
            pending_resume: dict[str, str] = {}
            for number, (item, root_cursor) in enumerate(resume_items):
                if self._clock() >= search_deadline:
                    pending_resume.update(resume_items[number:])
                    break
                try:
                    self.reconcile(item, root_cursor, _deadline=search_deadline)
                except _TimeSliceExpired:
                    pending_resume.update(resume_items[number:])
                    break
        else:
            pending_resume = {}

        remaining_wait = max(0.0, search_deadline - self._clock())
        if not self._search_slots.acquire(timeout=remaining_wait):
            raise ManifestUnavailable("The bounded index readers are busy")
        try:
            normalized_query = query.casefold()
            page_size = int(self._limits["page_size"])
            hits: list[SearchHit] = []
            generations: dict[str, int] = {}
            incomplete_reasons: list[str] = []
            resume_tokens: dict[str, str] = dict(pending_resume)
            scan_done = set(done)
            has_more = False
            for root_id in sorted(root_ids):
                if self._clock() >= search_deadline:
                    incomplete_reasons.append("time_limit")
                    break
                try:
                    root_fd, root_row, _identity = self._verified_root(root_id)
                except StaleCitation:
                    incomplete_reasons.append("root_unavailable")
                    continue
                else:
                    _close_fd(root_fd)
                current_generation = root_row["current_generation"]
                if current_generation is None:
                    incomplete_reasons.append("not_reconciled")
                    continue
                if root_id in expected_generations and expected_generations[root_id] != current_generation:
                    raise StaleCursor("Search index generation changed; restart the search")
                generations[root_id] = current_generation
                with self._db_lock:
                    generation_row = self._connection.execute(
                        "SELECT status,stale_reason,cursor_token,walk_state FROM generations WHERE root_id=? AND generation=?",
                        (root_id, current_generation),
                    ).fetchone()
                if generation_row is None or generation_row[0] == "stale":
                    incomplete_reasons.append(generation_row[1] if generation_row else "index_unavailable")
                    continue
                watch_reason = self._drain_watch_events(root_id) or self._watch_problem(root_id)
                if watch_reason is not None:
                    self._mark_generation_stale(root_id, current_generation, watch_reason)
                    incomplete_reasons.append(watch_reason)
                    continue
                if root_id in scan_done:
                    continue
                if generation_row[0] != "complete":
                    incomplete_reasons.append(generation_row[1] or "partial_index")
                    if generation_row[2]:
                        resume_tokens[root_id] = generation_row[2]
                    continue
                try:
                    verify_fd, _verified_row, _verified_identity = self._verified_root(root_id)
                    try:
                        self._verify_directory_snapshots(verify_fd, json.loads(generation_row[3]), search_deadline)
                    finally:
                        _close_fd(verify_fd)
                except _TimeSliceExpired:
                    incomplete_reasons.append("time_limit")
                    continue
                except (StaleCitation, _RestartRequired, OSError, ValueError):
                    self._mark_generation_stale(root_id, current_generation, "tree_changed")
                    incomplete_reasons.append("tree_changed")
                    continue

                last_path = positions.get(root_id, "")
                if last_path:
                    row_cursor = self._connection.execute(
                        "SELECT relative_path,size,mtime_ns,digest,source_kind,text,device,inode,uid,mode "
                        "FROM files WHERE root_id=? AND generation=? AND relative_path>? ORDER BY relative_path",
                        (root_id, current_generation, last_path),
                    )
                else:
                    row_cursor = self._connection.execute(
                        "SELECT relative_path,size,mtime_ns,digest,source_kind,text,device,inode,uid,mode "
                        "FROM files WHERE root_id=? AND generation=? ORDER BY relative_path",
                        (root_id, current_generation),
                    )
                exhausted = True
                for batch in _iter_search_batches(row_cursor):
                    for row in batch:
                        if self._clock() >= search_deadline:
                            incomplete_reasons.append("time_limit")
                            exhausted = False
                            break
                        relative_path, size, mtime_ns, digest, source_kind, text_value, device, inode, uid, mode = row
                        if _is_secret_relative_path(relative_path):
                            continue
                        path_matches = normalized_query in relative_path.casefold()
                        content_matches = isinstance(text_value, str) and normalized_query in text_value.casefold()
                        if not (path_matches or content_matches):
                            continue
                        citation = Citation(root_id, relative_path, current_generation, size, mtime_ns, digest, source_kind)
                        try:
                            current = self.read_current(citation, _deadline=search_deadline)
                        except _TimeSliceExpired:
                            incomplete_reasons.append("time_limit")
                            exhausted = False
                            break
                        except StaleCitation:
                            incomplete_reasons.append("stale_citation")
                            self._mark_generation_stale(root_id, current_generation, "stale_citation")
                            continue
                        excerpt = _excerpt(current.text, normalized_query) if current.text else relative_path
                        hits.append(SearchHit(citation, PurePosixPath(relative_path).name, excerpt))
                        if len(hits) > page_size:
                            hits.pop()
                            exhausted = False
                            has_more = True
                            break
                        positions[root_id] = relative_path
                    if not exhausted:
                        break
                if exhausted:
                    scan_done.add(root_id)
                if has_more:
                    break

            # Events queued during matching must prevent a complete/no-hit answer.
            for root_id, generation in generations.items():
                if self._clock() >= search_deadline:
                    incomplete_reasons.append("time_limit")
                    break
                watch_reason = self._drain_watch_events(root_id) or self._watch_problem(root_id)
                if watch_reason is not None:
                    self._mark_generation_stale(root_id, generation, watch_reason)
                    incomplete_reasons.append(watch_reason)
                    continue
                try:
                    verify_fd, current_row, _identity = self._verified_root(root_id)
                    _close_fd(verify_fd)
                except StaleCitation:
                    incomplete_reasons.append("root_unavailable")
                    continue
                if current_row["current_generation"] != generation:
                    incomplete_reasons.append("generation_changed")

            if self._clock() >= search_deadline:
                incomplete_reasons.append("time_limit")
            is_complete = not incomplete_reasons and not resume_tokens and not has_more
            next_cursor = None
            if not is_complete:
                next_cursor = self._store_search_cursor(
                    query_hash,
                    root_ids,
                    positions=positions,
                    done=scan_done,
                    generations=generations,
                    resume=resume_tokens,
                )
            stale_reason = ";".join(sorted(set(incomplete_reasons))) if incomplete_reasons else None
            return SearchPage(tuple(hits), next_cursor, is_complete, stale_reason)
        finally:
            self._search_slots.release()

    def read_current(self, citation: Citation, *, _deadline: float | None = None) -> CurrentRead:
        if not isinstance(citation, Citation):
            raise StaleCitation("Citation is invalid")
        _validate_root_id(citation.root_id)
        if type(citation.relative_path) is not str or _is_secret_relative_path(citation.relative_path):
            raise StaleCitation("Citation is outside the approved index policy")
        reader_wait = 30.0 if _deadline is None else max(0.0, _deadline - self._clock())
        if not self._reader_slots.acquire(timeout=reader_wait):
            if _deadline is not None and self._clock() >= _deadline:
                raise _TimeSliceExpired
            raise ManifestUnavailable("The bounded index readers are busy")
        try:
            root_fd, root_row, _identity = self._verified_root(citation.root_id)
            try:
                with self._db_lock:
                    row = self._connection.execute(
                        "SELECT f.size,f.mtime_ns,f.digest,f.source_kind,f.text,f.device,f.inode,f.uid,f.mode,g.status,r.current_generation "
                        "FROM files f JOIN generations g USING(root_id,generation) "
                        "JOIN roots r USING(root_id) WHERE f.root_id=? AND f.generation=? AND f.relative_path=? AND r.revoked=0",
                        (citation.root_id, citation.generation, citation.relative_path),
                    ).fetchone()
                if row is None or row[9] == "stale" or root_row["current_generation"] != citation.generation:
                    raise StaleCitation("Citation generation is no longer current")
                expected = (citation.size, citation.mtime_ns, citation.digest, citation.source_kind)
                if tuple(row[:4]) != expected:
                    raise StaleCitation("Citation metadata does not match the private index")
                relative = _safe_relative_path(citation.relative_path)
                try:
                    file_fd = _open_relative_file(root_fd, relative)
                except OSError:
                    raise StaleCitation("Current file cannot be safely read") from None
                try:
                    before = os.fstat(file_fd)
                    _verify_file_stat(before, row[5], row[6], row[7], row[0], row[1], row[8])
                    if row[3] == "text":
                        raw = _read_fd_bytes(file_fd, int(self._limits["text_file_bytes"]) + 1)
                        if len(raw) > int(self._limits["text_file_bytes"]):
                            raise StaleCitation("Indexed text now exceeds the supported file limit")
                        digest = hashlib.sha256(raw).hexdigest()
                        if digest != row[2]:
                            self._mark_generation_stale(citation.root_id, citation.generation, "content_changed")
                            raise StaleCitation("Current file bytes do not match the citation")
                        try:
                            text = raw.decode("utf-8", errors="strict")
                        except UnicodeDecodeError:
                            self._mark_generation_stale(citation.root_id, citation.generation, "content_changed")
                            raise StaleCitation("Current file is no longer valid indexed text") from None
                    else:
                        digest = _metadata_digest(citation.relative_path, before)
                        if digest != row[2]:
                            self._mark_generation_stale(citation.root_id, citation.generation, "metadata_changed")
                            raise StaleCitation("Current file identity does not match the citation")
                        text = ""
                    after = os.fstat(file_fd)
                    _verify_file_stat(after, row[5], row[6], row[7], row[0], row[1], row[8])
                    if _stat_signature(before) != _stat_signature(after):
                        raise StaleCitation("File changed while it was being read")
                    return CurrentRead(citation, text, digest)
                except (OSError, ValueError, UnicodeError) as exc:
                    if isinstance(exc, StaleCitation):
                        raise
                    raise StaleCitation("Current file cannot be safely read") from None
                finally:
                    os.close(file_fd)
            finally:
                _close_fd(root_fd)
        finally:
            self._reader_slots.release()

    def _prepare_generation(self, root_row: dict[str, object], root_fd: int, identity: dict[str, object],
                            cursor: str | None, deadline: float | None = None) -> tuple[int, dict[str, object]]:
        with self._db_lock:
            current_generation = root_row["current_generation"]
            if cursor is None:
                generation = self._connection.execute(
                    "SELECT COALESCE(MAX(generation),0)+1 FROM generations WHERE root_id=?", (root_row["root_id"],)
                ).fetchone()[0]
                frame = _make_directory_frame(root_fd, "", _MAX_DIRECTORY_ENTRIES)
                state: dict[str, object] = {
                    "stage": "scan", "stack": [frame], "directories": {"": frame["signature"]},
                    "file_count": 0, "text_bytes": 0, "directory_entries": len(frame["names"]),
                    "verify_index": 0,
                    "partial_reasons": ["directory_entry_limit"] if frame["truncated"] else [],
                }
                token = secrets.token_urlsafe(24)
                self._connection.execute("BEGIN IMMEDIATE")
                if current_generation is not None:
                    self._connection.execute(
                        "UPDATE generations SET status='stale',stale_reason='rebuilding',cursor_token=NULL WHERE root_id=? AND generation=?",
                        (root_row["root_id"], current_generation),
                    )
                self._connection.execute(
                    "INSERT INTO generations(root_id,generation,status,stale_reason,cursor_token,limits_json,walk_state,created_ns) "
                    "VALUES(?,?,'building',NULL,?,?,?,?)",
                    (root_row["root_id"], generation, token, _json_dump(self._limits), _json_dump(state), time.time_ns()),
                )
                self._connection.execute(
                    "UPDATE roots SET current_generation=? WHERE root_id=?", (generation, root_row["root_id"])
                )
                self._connection.commit()
                return generation, state

            if type(cursor) is not str or not cursor or len(cursor) > 128 or current_generation is None:
                raise StaleCursor("Reconciliation cursor is invalid")
            row = self._connection.execute(
                "SELECT status,cursor_token,limits_json,walk_state FROM generations WHERE root_id=? AND generation=?",
                (root_row["root_id"], current_generation),
            ).fetchone()
            if row is None or row[0] != "partial" or not secrets.compare_digest(row[1] or "", cursor):
                raise StaleCursor("Reconciliation cursor is expired or belongs to another root")
            if row[2] != _json_dump(self._limits):
                raise StaleCursor("Manifest limits changed; restart reconciliation")
            state = json.loads(row[3])
            if (not isinstance(state, dict) or "directory_entries" not in state
                    or not isinstance(state.get("stack"), list)
                    or any(not isinstance(frame, dict) or "truncated" not in frame for frame in state["stack"])):
                raise StaleCursor("Manifest cursor predates bounded directory state; restart reconciliation")
            self._verify_directory_snapshots(root_fd, state, deadline)
            return current_generation, state

    def _run_generation(self, root_row: dict[str, object], identity: dict[str, object], root_fd: int,
                        generation: int, state: dict[str, object], deadline: float | None = None) -> SearchPage:
        started = self._clock()
        slice_budget = float(self._limits["slice_seconds"])
        if deadline is not None:
            slice_budget = min(slice_budget, max(0.0, deadline - started))
        root_id = root_row["root_id"]
        rows_to_write: list[tuple[object, ...]] = []
        reasons = set(state["partial_reasons"])
        reasons.discard("time_slice")
        stop_for_slice = slice_budget <= 0.0
        stop_for_limit = False
        try:
            watch_reason = self._drain_watch_events(root_id)
            if watch_reason in {"watch_event", "watch_overflow", "watch_lost"}:
                raise _WatchInvalidated(watch_reason)
            watch_problem = self._watch_problem(root_id)
            if watch_problem:
                reasons.add(watch_problem)
            if state["stage"] == "scan":
                stack = state["stack"]
                while stack:
                    frame = stack[-1]
                    if frame["index"] >= len(frame["names"]):
                        stack.pop()
                        continue
                    if self._clock() - started >= slice_budget:
                        stop_for_slice = True
                        break
                    name = frame["names"][frame["index"]]
                    relative_path = f"{frame['path']}/{name}" if frame["path"] else name
                    if not _valid_relative_name(name):
                        frame["index"] += 1
                        reasons.add("filename_encoding")
                        continue
                    if _is_secret_relative_path(relative_path):
                        frame["index"] += 1
                        continue
                    frame_fd = _open_frame_fd(root_fd, frame)
                    try:
                        entry = os.stat(name, dir_fd=frame_fd, follow_symlinks=False)
                    except OSError:
                        frame["index"] += 1
                        reasons.add("permission_denied")
                        continue
                    finally:
                        os.close(frame_fd)
                    if stat.S_ISLNK(entry.st_mode):
                        frame["index"] += 1
                        continue
                    if stat.S_ISDIR(entry.st_mode):
                        if entry.st_uid != self._uid and self._uid is not None:
                            frame["index"] += 1
                            reasons.add("owner_boundary")
                            continue
                        if _is_mount_boundary(Path(root_row["path"]) / relative_path, identity):
                            frame["index"] += 1
                            reasons.add("mount_boundary")
                            continue
                        if len(PurePosixPath(relative_path).parts) >= int(self._limits["depth"]):
                            frame["index"] += 1
                            reasons.add("depth_limit")
                            continue
                        child_fd = _open_relative_dir(root_fd, relative_path)
                        try:
                            self._register_directory_watch(root_id, child_fd, relative_path)
                            remaining_entries = max(0, _MAX_DIRECTORY_ENTRIES - int(state["directory_entries"]))
                            child_frame = _directory_frame(child_fd, relative_path, remaining_entries)
                        finally:
                            os.close(child_fd)
                        state["directory_entries"] = int(state["directory_entries"]) + len(child_frame["names"])
                        if child_frame["truncated"]:
                            reasons.add("directory_entry_limit")
                        frame["index"] += 1
                        state["directories"][relative_path] = child_frame["signature"]
                        stack.append(child_frame)
                        continue
                    if not stat.S_ISREG(entry.st_mode):
                        frame["index"] += 1
                        continue
                    if self._uid is not None and entry.st_uid != self._uid:
                        frame["index"] += 1
                        reasons.add("owner_boundary")
                        continue
                    if entry.st_dev != identity["device"] or _is_mount_boundary(Path(root_row["path"]) / relative_path, identity):
                        frame["index"] += 1
                        reasons.add("mount_boundary")
                        continue
                    if int(state["file_count"]) >= int(self._limits["file_limit"]):
                        reasons.add("file_limit")
                        stop_for_limit = True
                        break
                    file_fd = _open_relative_file(root_fd, relative_path)
                    try:
                        before = os.fstat(file_fd)
                        if _stat_signature(before) != _stat_signature(entry):
                            raise _RestartRequired("File changed during reconciliation")
                        row = self._index_open_file(root_id, generation, relative_path, file_fd, before, int(state["text_bytes"]), reasons)
                        after = os.fstat(file_fd)
                        if _stat_signature(before) != _stat_signature(after):
                            raise _RestartRequired("File changed while it was being indexed")
                        if row is not None:
                            rows_to_write.append(row)
                            state["file_count"] = int(state["file_count"]) + 1
                            if row[5] is not None:
                                state["text_bytes"] = int(state["text_bytes"]) + len(row[5].encode("utf-8"))
                    finally:
                        os.close(file_fd)
                    frame["index"] += 1
                    if self._clock() - started >= slice_budget:
                        stop_for_slice = bool(stack)
                        break
                if not stack and not stop_for_limit and not stop_for_slice:
                    state["stage"] = "verify"
                    state["verify_index"] = 0

            if state["stage"] == "verify" and not stop_for_slice and not stop_for_limit:
                with self._db_lock:
                    existing = self._connection.execute(
                        "SELECT relative_path FROM files WHERE root_id=? AND generation=? ORDER BY relative_path",
                        (root_id, generation),
                    ).fetchall()
                    newly_written = {row[2] for row in rows_to_write}
                    paths = [row[0] for row in existing] + sorted(newly_written - {row[0] for row in existing})
                verify_index = int(state["verify_index"])
                while verify_index < len(paths):
                    if self._clock() - started >= slice_budget:
                        stop_for_slice = True
                        break
                    relative_path = paths[verify_index]
                    row = next((entry for entry in rows_to_write if entry[2] == relative_path), None)
                    if row is None:
                        with self._db_lock:
                            row = self._connection.execute(
                                "SELECT root_id,generation,relative_path,size,mtime_ns,digest,source_kind,text,device,inode,uid,mode "
                                "FROM files WHERE root_id=? AND generation=? AND relative_path=?",
                                (root_id, generation, relative_path),
                            ).fetchone()
                    self._verify_indexed_row(root_fd, row)
                    verify_index += 1
                    state["verify_index"] = verify_index
                    if self._clock() - started >= slice_budget:
                        stop_for_slice = verify_index < len(paths)
                        break

            watch_reason = self._drain_watch_events(root_id)
            if watch_reason in {"watch_event", "watch_overflow", "watch_lost"}:
                raise _WatchInvalidated(watch_reason)
            watch_problem = self._watch_problem(root_id)
            if watch_problem:
                reasons.add(watch_problem)
            self._verify_root_again(root_id, root_row, identity)
            self._verify_directory_snapshots(root_fd, state, deadline)
        except _TimeSliceExpired:
            stop_for_slice = True
        except _RestartRequired:
            self._mark_generation_stale(root_id, generation, "tree_changed")
            raise StaleCursor("Selected tree changed during reconciliation; restart the scan") from None
        except _WatchInvalidated as exc:
            self._mark_generation_stale(root_id, generation, exc.reason)
            raise StaleCursor("Selected tree changed during reconciliation; restart the scan") from None
        except (OSError, sqlite3.DatabaseError, ValueError, UnicodeError) as exc:
            self._mark_generation_stale(root_id, generation, "reconciliation_failed")
            if isinstance(exc, StaleCitation):
                raise
            raise ManifestUnavailable("Selected root could not be safely reconciled") from None

        if stop_for_slice:
            reasons.add("time_slice")
        state["partial_reasons"] = sorted(reasons)
        if state["stage"] == "verify" and int(state["verify_index"]) >= self._file_count(root_id, generation, rows_to_write):
            final_status = "complete" if not reasons else "partial"
            stop_for_slice = False
        elif stop_for_limit or reasons:
            final_status = "partial"
        else:
            final_status = "partial"

        next_token = secrets.token_urlsafe(24) if final_status == "partial" else None
        with self._db_lock:
            self._connection.execute("BEGIN IMMEDIATE")
            for row in rows_to_write:
                self._connection.execute(
                    "INSERT OR REPLACE INTO files(root_id,generation,relative_path,size,mtime_ns,digest,source_kind,text,device,inode,uid,mode) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", row,
                )
            self._connection.execute(
                "UPDATE generations SET status=?,stale_reason=?,cursor_token=?,walk_state=? WHERE root_id=? AND generation=?",
                (final_status, ";".join(sorted(reasons)) if reasons else None, next_token, _json_dump(state), root_id, generation),
            )
            self._connection.execute(
                "UPDATE roots SET generation=? WHERE root_id=? AND current_generation=?", (generation, root_id, generation)
            )
            self._connection.commit()
        self._write_manifest_views(root_id, generation)
        return SearchPage((), next_token, final_status == "complete", ";".join(sorted(reasons)) if reasons else None)

    def _index_open_file(self, root_id: str, generation: int, relative_path: str, file_fd: int, st: os.stat_result, current_text_bytes: int, reasons: set[str]) -> tuple[object, ...] | None:
        if st.st_size > int(self._limits["text_file_bytes"]):
            reasons.add("file_size_limit")
            digest = _metadata_digest(relative_path, st)
            source_kind = "metadata"
            text_value = None
        else:
            try:
                raw = _read_fd_bytes(file_fd, int(self._limits["text_file_bytes"]) + 1)
            except OSError:
                reasons.add("permission_denied")
                return None
            if len(raw) != st.st_size:
                raise _RestartRequired("File size changed while reading")
            try:
                decoded = raw.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                decoded = None
            if decoded is None or "\x00" in decoded:
                source_kind = "metadata"
                text_value = None
                digest = _metadata_digest(relative_path, st)
            elif current_text_bytes + len(raw) > int(self._limits["total_text_bytes"]):
                reasons.add("text_bytes_limit")
                source_kind = "metadata"
                text_value = None
                digest = _metadata_digest(relative_path, st)
            else:
                source_kind = "text"
                text_value = decoded
                digest = hashlib.sha256(raw).hexdigest()
        return (root_id, generation, relative_path, st.st_size, st.st_mtime_ns, digest, source_kind, text_value, st.st_dev, st.st_ino, st.st_uid, stat.S_IMODE(st.st_mode))

    def _verify_indexed_row(self, root_fd: int, row: tuple[object, ...]) -> None:
        _root_id, _generation, relative_path, size, mtime_ns, digest, source_kind, _text, device, inode, uid, mode = row
        file_fd = _open_relative_file(root_fd, relative_path)
        try:
            st = os.fstat(file_fd)
            _verify_file_stat(st, device, inode, uid, size, mtime_ns, mode)
            if source_kind == "text":
                raw = _read_fd_bytes(file_fd, int(self._limits["text_file_bytes"]) + 1)
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise _RestartRequired("Indexed bytes changed before publication")
            elif _metadata_digest(relative_path, st) != digest:
                raise _RestartRequired("Indexed metadata changed before publication")
        finally:
            os.close(file_fd)

    def _file_count(self, root_id: str, generation: int, new_rows: list[tuple[object, ...]]) -> int:
        with self._db_lock:
            existing_rows = self._connection.execute(
                "SELECT relative_path FROM files WHERE root_id=? AND generation=?", (root_id, generation)
            ).fetchall()
        new_paths = {row[2] for row in new_rows}
        existing_paths = {item[0] for item in existing_rows}
        return len(existing_paths | new_paths)

    def _verify_directory_snapshots(self, root_fd: int, state: dict[str, object], deadline: float | None = None) -> None:
        for relative_path, signature in state["directories"].items():
            if deadline is not None and self._clock() >= deadline:
                raise _TimeSliceExpired
            fd = _open_relative_dir(root_fd, relative_path)
            try:
                entry_limit = int(signature[5]) if isinstance(signature, list) and len(signature) >= 7 else _MAX_DIRECTORY_ENTRIES
                current = _directory_signature(fd, entry_limit)
                if current != signature:
                    raise _RestartRequired("Directory entries changed during reconciliation")
            finally:
                os.close(fd)

    def _verify_root_again(self, root_id: str, row: dict[str, object], identity: dict[str, object]) -> None:
        fd, current = _open_root(Path(row["path"]), self._uid)
        try:
            if current != identity:
                self._revoke_changed_root(root_id)
                raise StaleCitation("Selected root identity changed")
        finally:
            os.close(fd)

    def _verified_root(self, root_id: str) -> tuple[int, dict[str, object], dict[str, object]]:
        _validate_root_id(root_id)
        with self._db_lock:
            row = self._connection.execute(
                "SELECT root_id,path,identity,device,inode,uid,mount_id,filesystem,generation,current_generation,revoked "
                "FROM roots WHERE root_id=?", (root_id,)
            ).fetchone()
        if row is None or row[10]:
            raise StaleCitation("Selected root is no longer authorized")
        keys = ("root_id", "path", "identity", "device", "inode", "uid", "mount_id", "filesystem", "generation", "current_generation", "revoked")
        root_row = dict(zip(keys, row))
        try:
            fd, identity = _open_root(Path(root_row["path"]), self._uid)
        except (OSError, ValueError, ManifestUnavailable):
            self._revoke_changed_root(root_id)
            raise StaleCitation("Selected root is no longer readable") from None
        expected = {
            "canonical": root_row["identity"], "device": root_row["device"], "inode": root_row["inode"],
            "uid": root_row["uid"], "mount_id": root_row["mount_id"], "filesystem": root_row["filesystem"],
        }
        if identity != expected:
            _close_fd(fd)
            self._revoke_changed_root(root_id)
            raise StaleCitation("Selected root identity changed")
        return fd, root_row, identity

    def _revoke_changed_root(self, root_id: str) -> None:
        with self._db_lock:
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute("UPDATE roots SET revoked=1,current_generation=NULL WHERE root_id=?", (root_id,))
            self._connection.execute("UPDATE generations SET status='stale',stale_reason='root_identity_changed',cursor_token=NULL WHERE root_id=?", (root_id,))
            self._connection.commit()

    def _mark_generation_stale(self, root_id: str, generation: int, reason: str) -> None:
        with self._db_lock:
            self._connection.execute(
                "UPDATE generations SET status='stale',stale_reason=?,cursor_token=NULL WHERE root_id=? AND generation=?",
                (reason, root_id, generation),
            )

    def _write_manifest_views(self, root_id: str, generation: int) -> None:
        with self._db_lock:
            row = self._connection.execute("SELECT path FROM roots WHERE root_id=? AND revoked=0", (root_id,)).fetchone()
            files = self._connection.execute(
                "SELECT relative_path,size,source_kind FROM files WHERE root_id=? AND generation=? ORDER BY relative_path",
                (root_id, generation),
            ).fetchall()
        if row is None:
            return
        lines = ["# Herizon private file manifest", "", f"Root ID: {root_id}", f"Generation: {generation}", ""]
        lines.extend(f"- `{path}` ({size} bytes; {kind})" for path, size, kind in files)
        markdown = "\n".join(lines) + "\n"
        paths = "".join(f"{path}\n" for path, _size, _kind in files)
        _atomic_private_write(self._cache_index_dir / ".MANIFEST.md", markdown.encode("utf-8"))
        _atomic_private_write(self._cache_index_dir / ".MANIFEST.paths.txt", paths.encode("utf-8"))

    def _open_database(self, directory_fd: int | None) -> sqlite3.Connection:
        self._prepare_sqlite_artifacts(directory_fd)
        try:
            conn = sqlite3.connect(self._database, timeout=5.0, check_same_thread=False, isolation_level=None)
            conn.row_factory = None
            journal_mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if journal_mode is None or journal_mode[0].lower() != "wal":
                conn.close()
                raise ManifestUnavailable("SQLite WAL mode is unavailable")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            check = conn.execute("PRAGMA quick_check").fetchone()
            if check is None or check[0] != "ok":
                raise sqlite3.DatabaseError("integrity check failed")
            self._prepare_sqlite_artifacts(directory_fd, create=False)
            return conn
        except sqlite3.DatabaseError:
            try:
                conn.close()
            except (UnboundLocalError, sqlite3.Error):
                pass
            self._quarantine_database(directory_fd)
            self._prepare_sqlite_artifacts(directory_fd)
            conn = sqlite3.connect(self._database, timeout=5.0, check_same_thread=False, isolation_level=None)
            journal_mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if journal_mode is None or journal_mode[0].lower() != "wal":
                conn.close()
                raise ManifestUnavailable("SQLite WAL mode is unavailable")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            check = conn.execute("PRAGMA quick_check").fetchone()
            if check is None or check[0] != "ok":
                conn.close()
                raise ManifestUnavailable("Fresh SQLite database failed integrity check")
            self._prepare_sqlite_artifacts(directory_fd, create=False)
            return conn

    def _prepare_sqlite_artifacts(self, directory_fd: int | None, *, create: bool = True) -> None:
        for name in ("index.sqlite3", "index.sqlite3-wal", "index.sqlite3-shm"):
            self._validate_private_artifact(name, directory_fd, create=create)

    def _validate_private_artifact(self, name: str, directory_fd: int | None, *, create: bool) -> bool:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        path = self._state_index_dir / name
        if directory_fd is None and path.is_symlink():
            raise ManifestUnavailable("SQLite artifact must not be a symlink")
        opener = lambda open_flags, mode=0: os.open(
            name if directory_fd is not None else path,
            open_flags,
            mode,
            **({"dir_fd": directory_fd} if directory_fd is not None else {}),
        )
        try:
            fd = opener(flags)
        except FileNotFoundError:
            if not create:
                return False
            create_flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = opener(create_flags, 0o600)
            except FileExistsError:
                return self._validate_private_artifact(name, directory_fd, create=False)
            except OSError:
                raise ManifestUnavailable("SQLite artifact cannot be created safely") from None
        except OSError:
            raise ManifestUnavailable("SQLite artifact cannot be opened safely") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ManifestUnavailable("SQLite artifact is not a regular file")
            if os.name == "posix" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
                raise ManifestUnavailable("SQLite artifact ownership or permissions are unsafe")
        finally:
            os.close(fd)
        return True

    def _quarantine_database(self, directory_fd: int | None) -> None:
        suffix = uuid.uuid4().hex
        for name in ("index.sqlite3", "index.sqlite3-wal", "index.sqlite3-shm"):
            if self._validate_private_artifact(name, directory_fd, create=False):
                target_name = f"{name}.corrupt-{suffix}"
                if directory_fd is None:
                    os.replace(self._state_index_dir / name, self._state_index_dir / target_name)
                else:
                    os.replace(name, target_name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)

    def _initialize_schema(self) -> None:
        with self._db_lock:
            self._connection.executescript(
                "CREATE TABLE IF NOT EXISTS roots("
                "root_id TEXT PRIMARY KEY,path TEXT NOT NULL,identity TEXT NOT NULL,device INTEGER NOT NULL,inode INTEGER NOT NULL,"
                "uid INTEGER NOT NULL,mount_id TEXT NOT NULL,filesystem TEXT NOT NULL,generation INTEGER NOT NULL DEFAULT 0,"
                "current_generation INTEGER,revoked INTEGER NOT NULL DEFAULT 0);"
                "CREATE TABLE IF NOT EXISTS generations("
                "root_id TEXT NOT NULL,generation INTEGER NOT NULL,status TEXT NOT NULL,stale_reason TEXT,cursor_token TEXT,"
                "limits_json TEXT NOT NULL,walk_state TEXT NOT NULL,created_ns INTEGER NOT NULL,"
                "PRIMARY KEY(root_id,generation),FOREIGN KEY(root_id) REFERENCES roots(root_id));"
                "CREATE TABLE IF NOT EXISTS files("
                "root_id TEXT NOT NULL,generation INTEGER NOT NULL,relative_path TEXT NOT NULL,size INTEGER NOT NULL,mtime_ns INTEGER NOT NULL,"
                "digest TEXT NOT NULL,source_kind TEXT NOT NULL,text TEXT,device INTEGER NOT NULL,inode INTEGER NOT NULL,uid INTEGER NOT NULL,"
                "mode INTEGER NOT NULL,PRIMARY KEY(root_id,generation,relative_path),"
                "FOREIGN KEY(root_id,generation) REFERENCES generations(root_id,generation));"
                "CREATE INDEX IF NOT EXISTS files_generation_path ON files(root_id,generation,relative_path);"
            )
            version = self._connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, _SCHEMA_VERSION):
                raise ManifestUnavailable("Index schema version is unsupported")
            self._connection.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")


def _open_root(path: Path, uid: int | None) -> tuple[int, dict[str, object]]:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Root path must be absolute and normalized")
    if os.name == "posix":
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path.anchor, directory_flags)
        try:
            for component in path.parts[1:]:
                next_fd = os.open(component, directory_flags, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("Root is not a directory")
            if uid is not None and info.st_uid != uid:
                raise ValueError("Root is owned by another user")
            mount_id, filesystem = _mount_details(path)
            if mount_id == "unavailable" or filesystem in {"", "unknown"}:
                raise ManifestUnavailable("Filesystem identity cannot be verified")
            if filesystem in _PSEUDO_FILESYSTEMS:
                raise ValueError("Pseudo-filesystem roots are not indexable")
            identity = _identity_values(path, info, uid, mount_id, filesystem)
            return fd, identity
        except BaseException:
            os.close(fd)
            raise
    if not path.is_dir():
        raise ValueError("Root is not a directory")
    for component in (path, *path.parents):
        if component.is_symlink():
            raise ValueError("Root path includes a symlink")
    info = path.stat()
    identity = _identity_values(path, info, None, "windows", "windows")
    return -1, identity


def _identity_values(path: Path, info: os.stat_result, uid: int | None, mount_id: str, filesystem: str) -> dict[str, object]:
    identity = {
        "path": str(path), "device": int(info.st_dev), "inode": int(info.st_ino),
        "uid": int(info.st_uid if uid is not None else 0), "mount_id": str(mount_id), "filesystem": str(filesystem),
    }
    canonical = hashlib.sha256(_json_dump(identity).encode("utf-8")).hexdigest()
    return {"canonical": canonical, **{key: identity[key] for key in ("device", "inode", "uid", "mount_id", "filesystem")}}


def _mount_details(path: Path) -> tuple[str, str]:
    if os.name != "posix":
        return "windows", "windows"
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
    except OSError:
        return "unavailable", "unknown"
    candidates: list[tuple[int, str, str]] = []
    target = str(path)
    for line in lines:
        left, separator, right = line.partition(" - ")
        if not separator:
            continue
        fields = left.split()
        right_fields = right.split()
        if len(fields) < 5 or not right_fields:
            continue
        mountpoint = _unescape_mount(fields[4])
        if target == mountpoint or target.startswith(mountpoint.rstrip("/") + "/"):
            candidates.append((len(mountpoint), fields[0], right_fields[0]))
    if not candidates:
        return "unavailable", "unknown"
    _length, mount_id, filesystem = max(candidates)
    return mount_id, filesystem


def _unescape_mount(value: str) -> str:
    return value.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def _directory_frame(fd: int, relative_path: str, entry_limit: int = _MAX_DIRECTORY_ENTRIES) -> dict[str, object]:
    info = os.fstat(fd)
    names, truncated = _bounded_directory_names(fd, entry_limit)
    signature = _directory_signature_from(info, names, truncated, entry_limit)
    return {"path": relative_path, "names": names, "index": 0, "signature": signature, "truncated": truncated}


def _open_frame_fd(root_fd: int, frame: dict[str, object]) -> int:
    return _open_relative_dir(root_fd, str(frame["path"]))


def _make_directory_frame(root_fd: int, relative_path: str, entry_limit: int) -> dict[str, object]:
    fd = _open_relative_dir(root_fd, relative_path)
    try:
        return _directory_frame(fd, relative_path, entry_limit)
    finally:
        os.close(fd)


def _bounded_directory_names(fd: int, entry_limit: int) -> tuple[list[str], bool]:
    if type(entry_limit) is not int or entry_limit < 0:
        raise ValueError("Directory entry limit is invalid")
    names: list[str] = []
    with os.scandir(fd) as entries:
        for entry in entries:
            if len(names) == entry_limit:
                return sorted(names), True
            names.append(entry.name)
    return sorted(names), False


def _directory_signature_from(info: os.stat_result, names: list[str], truncated: bool, entry_limit: int) -> list[object]:
    return [
        int(info.st_dev), int(info.st_ino), int(info.st_uid), int(info.st_mtime_ns),
        _names_digest(names), entry_limit, truncated,
    ]


def _directory_signature(fd: int, entry_limit: int = _MAX_DIRECTORY_ENTRIES) -> list[object]:
    info = os.fstat(fd)
    names, truncated = _bounded_directory_names(fd, entry_limit)
    return _directory_signature_from(info, names, truncated, entry_limit)


def _names_digest(names: list[str]) -> str:
    digest = hashlib.sha256()
    for name in names:
        if not _valid_relative_name(name):
            continue
        raw = name.encode("utf-8")
        digest.update(len(raw).to_bytes(4, "big"))
        digest.update(raw)
    return digest.hexdigest()


def _open_relative_dir(root_fd: int, relative_path: str) -> int:
    if os.name != "posix":
        raise OSError("Descriptor-safe traversal is available on Linux only")
    fd = os.dup(root_fd)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    if not relative_path:
        return fd
    try:
        for component in _safe_relative_path(relative_path).parts:
            next_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_relative_file(root_fd: int, relative_path: str) -> int:
    if os.name != "posix":
        raise OSError("Descriptor-safe reads are available on Linux only")
    safe_path = _safe_relative_path(relative_path)
    parent = str(safe_path.parent)
    if parent == ".":
        parent_fd = os.dup(root_fd)
    else:
        parent_fd = _open_relative_dir(root_fd, parent)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(safe_path.name, flags, dir_fd=parent_fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            raise OSError("Not a regular file")
        return fd
    finally:
        os.close(parent_fd)


def _safe_relative_path(value: str | PurePosixPath) -> PurePosixPath:
    if isinstance(value, PurePosixPath):
        value = value.as_posix()
    if type(value) is not str or not value or "\\" in value or value.startswith("/") or _contains_control(value):
        raise StaleCitation("Indexed path is not root-relative")
    path = PurePosixPath(value)
    if any(part in ("", ".", "..") for part in path.parts):
        raise StaleCitation("Indexed path is not root-relative")
    return path


def _valid_relative_name(value: str) -> bool:
    if not value or value in {".", ".."} or "/" in value or "\\" in value or _contains_control(value):
        return False
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return True


def _contains_control(value: str) -> bool:
    return any(ord(char) < 0x20 or 0x7F <= ord(char) < 0xA0 for char in value)


def _is_secret_relative_path(value: str) -> bool:
    try:
        components = _safe_relative_path(value).parts
    except (StaleCitation, TypeError):
        return True
    lowered = tuple(part.casefold() for part in components)
    for index, name in enumerate(lowered):
        if name in _SECRET_DIRECTORIES or name in _SECRET_FILES or name == ".env" or name.startswith(".env."):
            return True
        if any(name.endswith(suffix) for suffix in _SECRET_SUFFIXES):
            return True
        if index >= 1 and lowered[index - 1] == ".config" and name in {"credentials", "credentials.json", "secrets.json"}:
            return True
    if len(lowered) >= 3 and lowered[-3:] == (".local", "share", "keyrings"):
        return True
    return False


def _is_mount_boundary(path: Path, root_identity: dict[str, object]) -> bool:
    mount_id, filesystem = _mount_details(path)
    if filesystem in _PSEUDO_FILESYSTEMS:
        return True
    return mount_id != root_identity["mount_id"]


def _metadata_digest(relative_path: str, info: os.stat_result) -> str:
    material = "\0".join((relative_path, str(info.st_dev), str(info.st_ino), str(info.st_uid), str(info.st_size), str(info.st_mtime_ns), str(stat.S_IMODE(info.st_mode))))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _stat_signature(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_uid, info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode))


def _verify_file_stat(info: os.stat_result, device: object, inode: object, uid: object, size: object, mtime_ns: object, mode: object) -> None:
    if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino, info.st_uid, info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode)) != (device, inode, uid, size, mtime_ns, mode):
        raise StaleCitation("File identity or metadata changed")


def _read_fd_bytes(fd: int, maximum: int) -> bytes:
    chunks: list[bytes] = []
    remaining = maximum
    while remaining > 0:
        chunk = os.read(fd, min(64 * 1024, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _close_fd(fd: int) -> None:
    if type(fd) is int and fd >= 0:
        os.close(fd)


def _inotify_init() -> int:
    if os.name != "posix":
        raise OSError("inotify is unavailable")
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        initialize = libc.inotify_init1
    except AttributeError:
        raise OSError("inotify_init1 is unavailable") from None
    initialize.argtypes = [ctypes.c_int]
    initialize.restype = ctypes.c_int
    fd = initialize(os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


def _inotify_add_watch(watch_fd: int, descriptor_path: str) -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        add_watch = libc.inotify_add_watch
    except AttributeError:
        raise OSError("inotify_add_watch is unavailable") from None
    add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    add_watch.restype = ctypes.c_int
    watch = add_watch(watch_fd, os.fsencode(descriptor_path), _INOTIFY_MASK)
    if watch < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return watch


def _atomic_private_write(path: Path, contents: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temporary, flags, 0o600)
    try:
        view = memoryview(contents)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temporary, path)
    if os.name == "posix":
        os.chmod(path, 0o600)


def _json_dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _excerpt(text: str, query: str, maximum: int = 240) -> str:
    folded = text.casefold()
    index = folded.find(query)
    if index < 0:
        return text[:maximum]
    start = max(0, index - maximum // 3)
    return text[start:start + maximum]


def _fetch_search_batch(cursor: sqlite3.Cursor) -> list[tuple[object, ...]]:
    return cursor.fetchmany(_SEARCH_BATCH_ROWS)


def _iter_search_batches(cursor: sqlite3.Cursor):
    while True:
        batch = _fetch_search_batch(cursor)
        if not batch:
            return
        yield batch


def _validate_root_id(value: object) -> None:
    if type(value) is not str or not value or len(value) > 128 or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-" for char in value):
        raise StaleCitation("Selected root identifier is invalid")
