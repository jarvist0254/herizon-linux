"""Persistent disk-backed metadata + FTS5 index for the Herizon search core.

One index, shared by every future search client (files, desktop search, terminal,
assistant). The properties that matter for the contract:

* ``MAX_FILES is None``. Bounds exist per resumable *batch* for low-I/O pacing,
  never as a permanent system-wide file ceiling.
* Every row carries device / inode / mount / size / mtime / content-hash
  identity. A hit is only ``trusted`` after the *current* filesystem agrees, and
  "agree" means the stored content hash is rechecked against bytes read now, not
  just inode, size and mtime. Bytes always come from a fresh open of the current
  file, never from the index.
* Filesystem access goes through symlink-free component traversal: every path is
  walked from ``/`` with ``openat`` and ``O_NOFOLLOW``, so an intermediate
  directory symlink can never redirect a scan or a read outside its scope root.
  Pseudo and transient namespaces, symlinks, devices, FIFOs and sockets are
  refused as traversal or read targets instead of being opened.
* Credential-named files stay discoverable by name and metadata, while their
  contents are never copied into the database.
"""

from __future__ import annotations

import ctypes
import copy
import errno
import hashlib
import os
import re
import sqlite3
import stat as stat_module
import threading
import time

from li import os_core_policy as policy

# --- bounded, tunable runtime knobs ----------------------------------------

DEFAULT_BATCH_SIZE = 4096
#: No permanent ceiling: a batch bound is pacing, not scope.
MAX_FILES = None

#: One progress measurement is a set of full-table counts, which on a large index
#: costs seconds of disk. So a *control* answer (``ping``, an owner pause, a policy
#: status) may only reuse a measurement that is at most this old, and must say it
#: is stale beyond that. Nothing here invents a number: an answer with no usable
#: measurement reports ``counts_available: false`` instead of a zero.
PROGRESS_CACHE_TTL_SECONDS = 2.0
# Bound SQLite query work independently of the client's transport timeout. A
# broad LIKE/FTS query must release a retrieval worker even after its peer leaves.
SEARCH_QUERY_TIMEOUT_SECONDS = 2.0
#: Floor between two background measurements. The refresher runs only while some
#: control answer actually asked, so keeping the cache warm cannot turn into a
#: continuous count scan of the whole index.
PROGRESS_REFRESH_MIN_INTERVAL_SECONDS = 1.0
#: The fields that are *conclusions* rather than observations. Once the index has
#: changed since they were drawn they are dropped, because "nothing is left to do"
#: is a statement about now that an older count cannot support.
PROGRESS_CONCLUSION_FIELDS = ("complete", "partial")
#: Everything ``progress()`` derives from the tables, as opposed to the cheap live
#: fields it also carries. Listed so an unmeasured answer can say "unknown" for
#: each of them instead of guessing. ``remaining_is_directories`` is not one of them:
#: it says what unit ``remaining`` is counted in, which is true whether or not the
#: number itself is known.
PROGRESS_MEASURED_FIELDS = (
    "pass",
    "processed",
    "files_recorded",
    "remaining",
    "total",
    "complete",
    "partial",
    "stale_entries",
    "voided_dirs",
    "error_dirs",
    "invalidations",
    "stop_reason",
)

SQLITE_PAGE_SIZE = 4096
SQLITE_CACHE_SIZE_KIB = -2000  # ~2 MiB page cache, deliberately small
SQLITE_MMAP_SIZE = 0
SQLITE_BUSY_TIMEOUT_MS = 5000

HASH_CHUNK_BYTES = 1 << 20
MAX_HASH_BYTES = 64 << 20
MAX_TEXT_BYTES = 512 << 10
BINARY_SNIFF_BYTES = 8 << 10
MAX_READ_BYTES = 2 << 20
DEFAULT_READ_BYTES = 256 << 10
MAX_SEARCH_LIMIT = 1000
MAX_SEARCH_OFFSET = 100000
DEFAULT_SEARCH_LIMIT = 50
MAX_VERIFY_CALLS = 4000
#: Content verification is the default, so it needs a byte budget of its own next
#: to the call cap: one search may re-read at most this many bytes to prove an
#: indexed hash is still current. A page that runs out is reported as unverified,
#: never silently trusted.
MAX_VERIFY_BYTES = 16 << 20
DIRECTORY_COMMIT_STRIDE = 512

VERIFY_NONE = "none"
VERIFY_IDENTITY = "identity"
VERIFY_CONTENT = "content"
VERIFY_HASH = "hash"
VERIFY_MODES = frozenset({VERIFY_NONE, VERIFY_IDENTITY, VERIFY_CONTENT, VERIFY_HASH})
#: Retrieval revalidates *content*, not just inode/size/mtime, unless a caller
#: explicitly asks for a weaker mode.
VERIFY_DEFAULT = VERIFY_CONTENT

#: How a served hit's evidence was checked. ``identity_only`` and
#: ``budget_exhausted`` hits are never trusted.
EVIDENCE_CONTENT_HASH = "content_hash"
EVIDENCE_IDENTITY_ONLY = "identity_only"
EVIDENCE_NOT_CHECKED = "not_checked"
EVIDENCE_BUDGET_EXHAUSTED = "budget_exhausted"
EVIDENCE_METADATA_ONLY = "metadata_only"

STATE_INDEXED = "content_indexed"
STATE_PROTECTED = "metadata_only_protected"
#: Protected because its *bytes* carried a credential marker under an ordinary
#: name, not because its filename looked secret.
STATE_PROTECTED_CONTENT = "metadata_only_protected_content_marker"
STATE_BINARY = "content_binary"
STATE_TOO_LARGE = "content_too_large"
STATE_SPECIAL = "not_a_document_special_file"
STATE_SYMLINK = "not_a_document_symlink"
STATE_DIRECTORY = "directory_metadata"
STATE_UNREADABLE = "content_unreadable"
STATE_DENIED = "content_denied_by_os_privilege"
STATE_HASH_SKIPPED = "identity_only_too_large_to_hash"

VALIDATION_VERIFIED = "verified"
VALIDATION_STALE = "stale"
VALIDATION_MISSING = "missing"
VALIDATION_UNVERIFIED = "unverified"
#: Identity still agrees but the stored content hash does not: the indexed text is
#: stale evidence and must never be served as a hit.
VALIDATION_CONTENT_STALE = "content_stale"
#: The file cannot be opened right now, so its indexed content cannot be proven.
VALIDATION_UNREADABLE = "unreadable"

KIND_DIR = "dir"
KIND_FILE = "file"
KIND_SYMLINK = "symlink"
NON_DOCUMENT_KINDS = frozenset({"fifo", "socket", "chardev", "blockdev", "other", "symlink"})
ALL_KINDS = frozenset({"dir", "file", "symlink", "fifo", "socket", "chardev", "blockdev", "other"})

TEXT_SUFFIXES = frozenset(
    {
        ".txt", ".md", ".rst", ".org", ".adoc", ".log", ".json", ".jsonl", ".yaml", ".yml",
        ".toml", ".ini", ".cfg", ".conf", ".csv", ".tsv", ".xml", ".html", ".htm", ".tex",
        ".py", ".pyi", ".c", ".h", ".cc", ".cpp", ".hpp", ".rs", ".go", ".js", ".mjs", ".ts",
        ".tsx", ".jsx", ".sh", ".bash", ".zsh", ".fish", ".sql", ".css", ".scss", ".java",
        ".kt", ".swift", ".rb", ".php", ".pl", ".lua", ".mk", ".cmake", ".desktop",
        ".service", ".socket", ".timer", ".mount", ".editorconfig", ".gitignore", ".po", ".pot",
    }
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mounts (
    mount_id TEXT PRIMARY KEY,
    mountpoint TEXT NOT NULL,
    source TEXT,
    fstype TEXT,
    dev INTEGER NOT NULL,
    root_ino INTEGER NOT NULL,
    read_only INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    first_seen_unix REAL,
    last_seen_unix REAL,
    generation INTEGER
);
CREATE INDEX IF NOT EXISTS mounts_mountpoint ON mounts (mountpoint);
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    parent TEXT NOT NULL,
    name TEXT NOT NULL,
    mount_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    dev INTEGER NOT NULL,
    ino INTEGER NOT NULL,
    mode INTEGER,
    uid INTEGER,
    gid INTEGER,
    size INTEGER,
    mtime_ns INTEGER,
    ctime_ns INTEGER,
    nlink INTEGER,
    content_state TEXT,
    hash_algo TEXT,
    hash_hex TEXT,
    hash_bytes INTEGER,
    hash_truncated INTEGER NOT NULL DEFAULT 0,
    protected INTEGER NOT NULL DEFAULT 0,
    cross_mount TEXT,
    error TEXT,
    stale INTEGER NOT NULL DEFAULT 0,
    policy_generation INTEGER,
    last_seen_pass INTEGER,
    indexed_unix REAL
);
CREATE INDEX IF NOT EXISTS entries_parent ON entries (parent);
CREATE INDEX IF NOT EXISTS entries_name ON entries (name);
CREATE INDEX IF NOT EXISTS entries_mount ON entries (mount_id, stale);
CREATE INDEX IF NOT EXISTS entries_state ON entries (content_state);
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    mount_id TEXT NOT NULL,
    depth INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    queued_unix REAL
);
CREATE INDEX IF NOT EXISTS queue_state ON queue (state, id);
CREATE TABLE IF NOT EXISTS passes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_unix REAL,
    reason TEXT,
    processed INTEGER NOT NULL DEFAULT 0,
    recorded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS scanned (
    dev INTEGER NOT NULL,
    ino INTEGER NOT NULL,
    pass_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (dev, ino, pass_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    name,
    path,
    text,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class IndexError_(Exception):
    """Index-layer refusal carrying a stable machine readable code."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# --- best effort low priority for a manually started draft service ----------

IOPRIO_WHO_PROCESS = 1
IOPRIO_CLASS_IDLE = 3
_IOPRIO_SET_SYSCALL = {"x86_64": 372, "aarch64": 252, "i686": 274}


def set_iopriority_idle(classvalue=IOPRIO_CLASS_IDLE, classdata=0):
    """Idle I/O scheduling for the calling thread, where the kernel permits it.

    The shipped unit carries ``IOSchedulingClass=idle`` as the durable
    mechanism; this is the equivalent for an unprivileged draft run.
    """
    number = _IOPRIO_SET_SYSCALL.get(os.uname().machine)
    if number is None:
        return False
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        return (
            libc.syscall(
                ctypes.c_long(number),
                ctypes.c_int(IOPRIO_WHO_PROCESS),
                ctypes.c_int(0),
                ctypes.c_int((classvalue << 13) | classdata),
            )
            == 0
        )
    except (OSError, AttributeError, ValueError):
        return False


def apply_nice(value):
    """Lower CPU priority of the calling thread (Linux nice is per task)."""
    try:
        os.nice(int(value))
        return True
    except (OSError, ValueError):
        return False


# --- database ---------------------------------------------------------------


def _apply_pragmas(connection, *, readonly):
    connection.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    if readonly:
        connection.execute("PRAGMA query_only=ON")
        return
    connection.execute(f"PRAGMA page_size={SQLITE_PAGE_SIZE}")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute(f"PRAGMA cache_size={SQLITE_CACHE_SIZE_KIB}")
    connection.execute(f"PRAGMA mmap_size={SQLITE_MMAP_SIZE}")
    connection.execute("PRAGMA temp_store=1")  # FILE: keep spills out of RAM


class IndexDatabase:
    """The one persistent index file, with per-thread connections."""

    def __init__(self, db_path):
        self.path = policy.normalize_path(db_path, field_name="db_path")
        self._local = threading.local()
        self.write_lock = threading.RLock()
        self._created = os.path.exists(self.path)

    @property
    def directory(self):
        return os.path.dirname(self.path) or "/"

    def connect(self, *, readonly=False):
        slot = "ro" if readonly else "rw"
        cache = getattr(self._local, slot, None)
        key = (os.getpid(), threading.get_ident())
        if cache is not None and cache[1] == key:
            return cache[0]
        try:
            if readonly:
                connection = sqlite3.connect(
                    f"file:{self.path}?mode=ro", uri=True, isolation_level=None, timeout=5.0
                )
            else:
                # Shared by the request thread and the indexer thread; every
                # mutation holds ``write_lock``.
                connection = sqlite3.connect(
                    self.path, isolation_level=None, timeout=5.0, check_same_thread=False
                )
        except sqlite3.Error as exc:
            raise IndexError_("database_unavailable", f"cannot open index database: {exc}") from exc
        connection.row_factory = sqlite3.Row
        _apply_pragmas(connection, readonly=readonly)
        setattr(self._local, slot, (connection, key))
        return connection

    def create(self):
        with self.write_lock:
            if not self._created:
                # The state directory has to exist before SQLite can open the file.
                os.makedirs(self.directory, mode=0o700, exist_ok=True)
            connection = self.connect(readonly=False)
            if not self._created:
                connection.executescript(_SCHEMA)
                self._created = True
            return connection

    def read(self):
        if self._created:
            return self.connect(readonly=True)
        self.create()
        return self.connect(readonly=True)

    def close(self):
        for slot in ("ro", "rw"):
            cache = getattr(self._local, slot, None)
            if cache is not None:
                try:
                    cache[0].close()
                except sqlite3.Error:
                    pass
                setattr(self._local, slot, None)

    def byte_size(self):
        total = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                total += os.stat(self.path + suffix).st_size
            except OSError:
                continue
        return total


# --- identity ---------------------------------------------------------------


def kind_of_mode(mode):
    if stat_module.S_ISDIR(mode):
        return "dir"
    if stat_module.S_ISREG(mode):
        return "file"
    if stat_module.S_ISLNK(mode):
        return "symlink"
    if stat_module.S_ISFIFO(mode):
        return "fifo"
    if stat_module.S_ISSOCK(mode):
        return "socket"
    if stat_module.S_ISCHR(mode):
        return "chardev"
    if stat_module.S_ISBLK(mode):
        return "blockdev"
    return "other"


def identity_from_stat(info, kind=None):
    return {
        "dev": info.st_dev,
        "ino": info.st_ino,
        "size": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
        "mode": stat_module.S_IMODE(info.st_mode),
        "uid": info.st_uid,
        "gid": info.st_gid,
        "nlink": info.st_nlink,
        "kind": kind or kind_of_mode(info.st_mode),
    }


def open_failure_code(exc):
    return {
        errno.ENOENT: "missing",
        errno.ENOTDIR: "not_a_directory_component",
        errno.EACCES: "denied_by_os_privilege",
        errno.EPERM: "denied_by_os_privilege",
        errno.ELOOP: "symlink_not_followed",
        errno.ENAMETOOLONG: "name_too_long",
        errno.ENXIO: "device_unavailable",
        errno.EISDIR: "not_a_regular_file",
        errno.EROFS: "read_only_filesystem",
        errno.ENODEV: "mount_unavailable",
    }.get(exc.errno, "open_failed")


class RefusedOpen(OSError):
    """A path was refused *before* its bytes were touched, with a stable code.

    It subclasses ``OSError`` because every refusal here originates in one, so a
    caller that already treats filesystem errors as "skip this path" keeps
    working, while ``code`` stays the machine-readable verdict the API reports.
    """

    def __init__(self, code, *, os_errno=None):
        if os_errno is None:
            super().__init__(code)
        else:
            super().__init__(os_errno, os.strerror(os_errno))
        self.code = code


# --- containment: symlink-free component traversal -------------------------
#
# ``O_NOFOLLOW`` guards only the *final* component of an open, and an ``openat``
# given a multi-component relative path follows every intermediate link. Both
# facts are exploited by the same attack: plant a directory symlink below a
# restricted root, name a file under it, and a path-string policy check still
# says "inside the root" while the kernel hands back bytes from somewhere else.
# Containment therefore walks one component at a time, requiring a real directory
# at each step, and the literal path that survives that walk is provably where the
# opened object actually is.

_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_DIR_FLAGS = os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC
_DIR_FLAGS_NOFOLLOW = _DIR_FLAGS | _O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC


def _refusal(exc):
    return RefusedOpen(open_failure_code(exc), os_errno=exc.errno)


def _components(path):
    """Concrete directory names of an absolute path, outermost first."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise RefusedOpen("path_not_absolute")
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise RefusedOpen("path_traversal")
    return parts


def _descend(parent_fd, name):
    """Open one *directory* child of ``parent_fd``, refusing it if it is a link."""
    try:
        info = os.lstat(name, dir_fd=parent_fd)
    except OSError as exc:
        raise _refusal(exc) from None
    kind = kind_of_mode(info.st_mode)
    if kind == "symlink":
        raise RefusedOpen("symlink_not_followed", os_errno=errno.ELOOP)
    if kind != "dir":
        raise RefusedOpen("not_a_directory_component")
    try:
        return os.open(name, _DIR_FLAGS_NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        raise _refusal(exc) from None


def open_root_fd():
    """Descriptor for the real ``/``: the anchor every traversal starts from."""
    try:
        return os.open("/", _DIR_FLAGS)
    except OSError as exc:
        raise _refusal(exc) from None


def resolve_parent(path):
    """``(open parent descriptor, final name)`` reached without following a link.

    ``final name`` is ``None`` for the filesystem root, whose own descriptor is
    the one returned.
    """
    parts = _components(path)
    fd = open_root_fd()
    try:
        for name in parts[:-1]:
            child = _descend(fd, name)
            os.close(fd)
            fd = child
    except Exception:
        os.close(fd)
        raise
    return fd, (parts[-1] if parts else None)


def open_directory_fd(path):
    """Open ``path`` as a directory through a link-free chain from ``/``."""
    fd = open_root_fd()
    try:
        for name in _components(path):
            child = _descend(fd, name)
            os.close(fd)
            fd = child
    except Exception:
        os.close(fd)
        raise
    return fd


def safe_lstat(path):
    """``lstat`` the final component of a chain that followed no symlink."""
    parent_fd, name = resolve_parent(path)
    try:
        if name is None:
            return os.fstat(parent_fd)
        return os.lstat(name, dir_fd=parent_fd)
    except OSError as exc:
        raise _refusal(exc) from None
    finally:
        os.close(parent_fd)


def current_identity(path):
    """Identity of the object at ``path`` right now, resolved link-free.

    Deliberately not ``os.lstat(path)``: that follows every *intermediate*
    symlink, so a restricted root reached through a link would report -- and then
    hand out the bytes of -- a directory outside it.
    """
    return identity_from_stat(safe_lstat(path))


def _verify_opened_regular_file(fd, info):
    """Refuse a descriptor that is no longer the regular file we asked for."""
    try:
        now = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise _refusal(exc) from None
    if not stat_module.S_ISREG(now.st_mode):
        os.close(fd)
        raise RefusedOpen("special_file_not_read")
    if (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino):
        os.close(fd)
        raise RefusedOpen("stale_identity")
    return fd, now


def open_child_document(parent_fd, name):
    """Open one regular-file child of an already-contained directory descriptor."""
    try:
        info = os.lstat(name, dir_fd=parent_fd)
    except OSError as exc:
        raise _refusal(exc) from None
    kind = kind_of_mode(info.st_mode)
    if kind == "symlink":
        raise RefusedOpen("symlink_not_followed", os_errno=errno.ELOOP)
    if kind != "file":
        raise RefusedOpen(
            "special_file_not_read" if kind in NON_DOCUMENT_KINDS else "not_a_regular_file"
        )
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise _refusal(exc) from None
    return _verify_opened_regular_file(fd, info)


def open_document(path, *, dir_fd=None, name=None):
    """Open a current regular file, or refuse without blocking.

    Ordering and containment both matter. Opening a FIFO with ``O_RDONLY`` waits
    for a writer, and opening a character device can start a stream or spin a
    drive, so the type is checked with ``lstat`` before any open and re-checked
    against ``fstat`` after it. The path itself is walked one component at a time
    from ``/`` with ``O_NOFOLLOW``, which is what makes a symlink planted below a
    restricted root a refusal instead of a redirect.

    When ``dir_fd`` is given the caller already holds a contained descriptor for
    the parent, so only the final component is resolved.
    """
    if dir_fd is not None:
        return open_child_document(dir_fd, name)
    parent_fd, final = resolve_parent(path)
    try:
        if final is None:
            raise RefusedOpen("not_a_regular_file")
        return open_child_document(parent_fd, final)
    finally:
        os.close(parent_fd)


def _join(dirpath, name):
    """Literal child path of a directory this service has already contained."""
    return dirpath + name if dirpath.endswith("/") else dirpath + "/" + name


def hash_open_document(fd, info, *, max_bytes=MAX_HASH_BYTES, chunk=HASH_CHUNK_BYTES):
    """Bounded streaming sha256 over an already-open regular-file descriptor."""
    digest = hashlib.sha256()
    total = 0
    try:
        if info.st_size > max_bytes:
            return STATE_HASH_SKIPPED, None, 0
        with os.fdopen(fd, "rb", closefd=False) as handle:
            handle.seek(0)
            while total < info.st_size:
                block = handle.read(min(chunk, info.st_size - total))
                if not block:
                    break
                digest.update(block)
                total += len(block)
        if total != info.st_size:
            # Short read: not proof of anything, so it is reported as unreadable
            # rather than as a matching hash.
            return STATE_UNREADABLE, None, total
        return "hashed", digest.hexdigest(), total
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            return STATE_DENIED, None, total
        return STATE_UNREADABLE, None, total


def stream_hash(path, *, max_bytes=MAX_HASH_BYTES, chunk=HASH_CHUNK_BYTES, dir_fd=None, name=None):
    """Bounded streaming sha256: (state, hexdigest, bytes_read)."""
    try:
        fd, info = open_document(path, dir_fd=dir_fd, name=name)
    except RefusedOpen as refused:
        if refused.code == "denied_by_os_privilege":
            return STATE_DENIED, None, 0
        if refused.code == "missing":
            return VALIDATION_MISSING, None, 0
        if refused.code in ("symlink_not_followed",):
            return STATE_SYMLINK, None, 0
        if refused.code == "special_file_not_read":
            return STATE_SPECIAL, None, 0
        return STATE_UNREADABLE, None, 0
    try:
        return hash_open_document(fd, info, max_bytes=max_bytes, chunk=chunk)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def inspect_file(path, *, protected, size_hint=None, dir_fd=None, name=None):
    """One bounded pass over a file: identity hash plus indexable text.

    A file counts as protected either because its *name* says credential or
    because its *bytes* carry an unambiguous credential marker under an ordinary
    name. Both cases keep the name and metadata searchable and hash the content
    for identity, while never returning the text that would be copied into the
    index.
    """
    result = {
        "hash_state": None,
        "hash_hex": None,
        "hash_bytes": 0,
        "hash_truncated": 0,
        "text": None,
        "content_state": None,
        "error": None,
        "protected_by_content": False,
    }
    try:
        fd, info = open_document(path, dir_fd=dir_fd, name=name)
    except RefusedOpen as refused:
        if refused.code == "denied_by_os_privilege":
            result.update(hash_state=STATE_DENIED, content_state=STATE_DENIED, error=refused.code)
        elif refused.code == "missing":
            result.update(hash_state=VALIDATION_MISSING, content_state=STATE_UNREADABLE, error=refused.code)
        elif refused.code in ("special_file_not_read", "symlink_not_followed", "not_a_regular_file",
                              "not_a_directory_component"):
            result.update(hash_state=STATE_SPECIAL, content_state=STATE_SPECIAL, error=refused.code)
        else:
            result.update(hash_state=STATE_UNREADABLE, content_state=STATE_UNREADABLE, error=refused.code)
        return result
    digest = hashlib.sha256()
    try:
        size = size_hint if size_hint is not None else info.st_size
        skip_hash = info.st_size > MAX_HASH_BYTES
        read_text = (not protected) and size <= MAX_TEXT_BYTES
        head = b""
        collected = bytearray()
        total = 0
        with os.fdopen(fd, "rb", closefd=False) as handle:
            while True:
                if skip_hash and read_text and total >= MAX_TEXT_BYTES:
                    break
                block = handle.read(HASH_CHUNK_BYTES)
                if not block:
                    break
                if not skip_hash:
                    digest.update(block)
                if read_text:
                    if total == 0:
                        head = block[:BINARY_SNIFF_BYTES]
                    room = MAX_TEXT_BYTES - len(collected)
                    if room > 0:
                        collected.extend(block[:room])
                total += len(block)
        if skip_hash:
            result.update(hash_state=STATE_HASH_SKIPPED, hash_truncated=1)
        else:
            result.update(hash_state="hashed", hash_hex=digest.hexdigest(), hash_bytes=total)
        if protected:
            result["content_state"] = STATE_PROTECTED
            return result
        if not read_text:
            result["content_state"] = STATE_TOO_LARGE
            return result
        body = bytes(collected)
        if b"\x00" in (head or body[:BINARY_SNIFF_BYTES]):
            result["content_state"] = STATE_BINARY
            return result
        if policy.credential_content_detected(body):
            result["protected_by_content"] = True
            result["content_state"] = STATE_PROTECTED_CONTENT
            return result
        suffix = os.path.splitext(path)[1].lower()
        if suffix and suffix not in TEXT_SUFFIXES and not _looks_textual(head or body):
            result["content_state"] = STATE_BINARY
            return result
        try:
            result["text"] = body.decode("utf-8")
        except UnicodeDecodeError:
            result["text"] = body.decode("utf-8", errors="replace")
        result["content_state"] = STATE_INDEXED
        return result
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            result.update(hash_state=STATE_DENIED, content_state=STATE_DENIED, error="denied_by_os_privilege")
        else:
            result.update(hash_state=STATE_UNREADABLE, content_state=STATE_UNREADABLE, error=str(exc))
        return result
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _identity_agrees(row, now):
    """Whether a link-free current identity still matches the recorded row."""
    if now["ino"] != row["ino"] or now["dev"] != row["dev"]:
        return False
    if now["kind"] != row["kind"]:
        return False
    if row["kind"] == "dir":
        return True
    return now["size"] == row["size"] and now["mtime_ns"] == row["mtime_ns"]


def verify_row_evidence(row, *, content_hash=False, byte_budget=None):
    """Recheck one indexed row against the filesystem as it is *now*.

    Returns ``(state, evidence, bytes_read)``. ``state`` is a ``VALIDATION_*``
    code; ``evidence`` says how far the check actually got, which is what lets a
    caller distinguish "content proven current" from "inode and size agree, content
    unknown". Identity alone cannot see a same-size rewrite that restored the old
    mtime, so a row served as trusted text evidence must be proven by hash.
    """
    path = row["path"]
    if row["kind"] == "file":
        try:
            fd, info = open_document(path)
        except RefusedOpen as refused:
            if refused.code == "missing":
                return VALIDATION_MISSING, EVIDENCE_NOT_CHECKED, 0
            if refused.code == "denied_by_os_privilege":
                return VALIDATION_UNREADABLE, EVIDENCE_NOT_CHECKED, 0
            return VALIDATION_STALE, EVIDENCE_NOT_CHECKED, 0
        try:
            now = identity_from_stat(info)
            if not _identity_agrees(row, now):
                return VALIDATION_STALE, EVIDENCE_NOT_CHECKED, 0
            if not content_hash:
                return VALIDATION_VERIFIED, EVIDENCE_IDENTITY_ONLY, 0
            stored = row["hash_hex"]
            if not stored:
                # Oversized when indexed: no hash was ever stored, so content
                # cannot be proven inside the bounds this core allows.
                return VALIDATION_VERIFIED, EVIDENCE_IDENTITY_ONLY, 0
            if byte_budget is not None and info.st_size > byte_budget:
                return VALIDATION_VERIFIED, EVIDENCE_BUDGET_EXHAUSTED, 0
            state, hexdigest, used = hash_open_document(fd, info)
            if state != "hashed":
                if state == VALIDATION_MISSING:
                    return VALIDATION_MISSING, EVIDENCE_NOT_CHECKED, used
                return VALIDATION_UNREADABLE, EVIDENCE_NOT_CHECKED, used
            if hexdigest != stored:
                return VALIDATION_CONTENT_STALE, EVIDENCE_CONTENT_HASH, used
            return VALIDATION_VERIFIED, EVIDENCE_CONTENT_HASH, used
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    # Directories, symlinks and special files hold no indexed text that could go
    # stale, so a link-free identity comparison is the whole check.
    try:
        now = current_identity(path)
    except RefusedOpen as refused:
        if refused.code == "missing":
            return VALIDATION_MISSING, EVIDENCE_METADATA_ONLY, 0
        return VALIDATION_STALE, EVIDENCE_METADATA_ONLY, 0
    except OSError:
        return VALIDATION_MISSING, EVIDENCE_METADATA_ONLY, 0
    if not _identity_agrees(row, now):
        return VALIDATION_STALE, EVIDENCE_METADATA_ONLY, 0
    return VALIDATION_VERIFIED, EVIDENCE_METADATA_ONLY, 0


def verify_row_identity(row, *, recheck_hash=False):
    """Recheck an indexed row against the filesystem as it is *now*.

    Thin compatibility wrapper: identity only, unless ``recheck_hash`` also
    demands that the stored content hash still matches the current bytes.
    """
    state, _evidence, _used = verify_row_evidence(row, content_hash=recheck_hash)
    now = None
    if state in (VALIDATION_VERIFIED, VALIDATION_STALE):
        try:
            now = current_identity(row["path"])
        except (OSError, RefusedOpen):
            now = None
    return state, now


# --- the index --------------------------------------------------------------


class SystemFileIndex:
    """One persistent index shared by indexing, retrieval and current reads."""

    def __init__(
        self,
        db_path,
        engine,
        *,
        batch_size=DEFAULT_BATCH_SIZE,
        max_files=MAX_FILES,
        throttle_us=0,
        nice_value=10,
        io_idle=True,
    ):
        self.db = IndexDatabase(db_path)
        self.engine = engine
        self.batch_size = max(1, int(batch_size))
        self.max_files = max_files
        self.throttle_us = max(0, int(throttle_us))
        self.nice_value = int(nice_value)
        self.io_idle = bool(io_idle)
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._job = None
        self._background_enabled = False
        self._scope_reseed_pending = False
        self._state = "idle"
        self._startup_complete = threading.Event()
        self._startup_complete.set()
        self._startup_error = None
        self._visited = None
        self._visited_pass = None
        #: The last completed measurement, with the epoch of the index it described.
        #: ``progress()`` writes it, ``progress_snapshot()`` reads it, and the epoch
        #: is what makes "counts taken before a change" impossible to mistake for
        #: counts about the change.
        self._progress_cache = None
        self._progress_lock = threading.Lock()
        self._progress_epoch = 0
        self._progress_refresher = None
        self._progress_refresh_running = False
        self._progress_refresh_unix = 0.0
        self._status_cache = None
        self._status_refresh_requested = False
        #: The scope the denial pass last ran against, recorded by the pass itself.
        #: Carrying it is what lets an owner pause and resume stay cheap without ever
        #: skipping a revocation that a *changed* scope requires: an owner change that
        #: alters mode, roots or exclusions cannot match it, and a rescan or generation
        #: change overwrites it with what was actually reconciled.
        self._voided_scope = None
        self.progress_cache_ttl_seconds = PROGRESS_CACHE_TTL_SECONDS
        self.progress_refresh_min_interval_seconds = PROGRESS_REFRESH_MIN_INTERVAL_SECONDS
        if engine.policy.indexing_paused:
            self._pause.set()

    # -- meta --
    def _meta_get(self, connection, key, default=None):
        row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return default if row is None else row["value"]

    def _meta_set(self, connection, key, value):
        connection.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def current_pass(self):
        connection = self.db.create()
        return int(self._meta_get(connection, "pass", "0") or 0)

    # -- scope --
    def scope_scan_roots(self):
        """Where a scan may start, under the policy that is in force right now.

        Full authority resolves to the locally mounted namespaces; a restricted
        owner policy resolves to *only* its own roots, so a restricted service can
        never fall back to walking the whole tree.
        """
        roots = []
        owner_policy = self.engine.policy
        if owner_policy.mode == policy.POLICY_MODE_FULL:
            for mount in self.engine.mounts.scope:
                roots.append((mount.mountpoint, mount.mount_id))
            return roots
        for declared in owner_policy.roots:
            if not self.engine.allowed(declared):
                continue
            mount = self.engine.mounts.mount_for_path(declared)
            try:
                identity = current_identity(declared)
            except OSError:
                continue
            mount_id = mount.mount_id if mount else f"implicit:dev={identity['dev']:x}"
            roots.append((declared, mount_id))
        return roots

    def refresh_mounts(self, mounts_report=None):
        """Reconcile recorded mounts; anything under a replaced one stops being trusted."""
        report = mounts_report if mounts_report is not None else self.engine.mounts
        connection = self.db.create()
        replaced, added, lost = [], [], []
        with self.db.write_lock:
            known_before = {row["mountpoint"] for row in connection.execute("SELECT mountpoint FROM mounts")}
            connection.execute("BEGIN IMMEDIATE")
            try:
                seen = set()
                now = time.time()
                for mount in report.scope:
                    seen.add(mount.mount_id)
                    existing = connection.execute(
                        "SELECT mount_id FROM mounts WHERE mountpoint = ?", (mount.mountpoint,)
                    ).fetchone()
                    if existing and existing["mount_id"] != mount.mount_id:
                        self._invalidate_mount(connection, existing["mount_id"], "mount_replaced")
                        connection.execute(
                            "UPDATE mounts SET state = 'replaced', last_seen_unix = ? WHERE mount_id = ?",
                            (now, existing["mount_id"]),
                        )
                        replaced.append(
                            {"mountpoint": mount.mountpoint, "previous_mount_id": existing["mount_id"]}
                        )
                    if existing is None and mount.mountpoint not in known_before:
                        added.append(mount.mountpoint)
                    connection.execute(
                        "INSERT INTO mounts (mount_id, mountpoint, source, fstype, dev, root_ino, read_only,"
                        " state, first_seen_unix, last_seen_unix, generation)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                        " ON CONFLICT(mount_id) DO UPDATE SET last_seen_unix = excluded.last_seen_unix,"
                        " state = 'active', generation = excluded.generation",
                        (
                            mount.mount_id,
                            mount.mountpoint,
                            mount.source,
                            mount.fstype,
                            mount.dev,
                            mount.root_ino,
                            1 if mount.read_only else 0,
                            "active",
                            now,
                            now,
                            self.engine.policy.generation,
                        ),
                    )
                for row in connection.execute(
                    "SELECT mount_id, mountpoint FROM mounts WHERE state = 'active'"
                ).fetchall():
                    if row["mount_id"] not in seen:
                        self._invalidate_mount(connection, row["mount_id"], "mount_unmounted_or_unavailable")
                        connection.execute(
                            "UPDATE mounts SET state = 'unavailable', last_seen_unix = ? WHERE mount_id = ?",
                            (now, row["mount_id"]),
                        )
                        lost.append(row["mountpoint"])
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        return {"replaced": replaced, "added": sorted(set(added)), "lost": lost}

    def _invalidate_mount(self, connection, mount_id, reason):
        ids = [row["id"] for row in connection.execute("SELECT id FROM entries WHERE mount_id = ?", (mount_id,))]
        for start in range(0, len(ids), 500):
            chunk = tuple(ids[start : start + 500])
            placeholders = ",".join("?" for _ in chunk)
            connection.execute(
                f"UPDATE entries SET stale = 1, error = ? WHERE id IN ({placeholders})", (reason, *chunk)
            )
            connection.execute(f"DELETE FROM fts WHERE rowid IN ({placeholders})", chunk)
        connection.execute("DELETE FROM queue WHERE mount_id = ?", (mount_id,))
        self._bump_progress_epoch()

    # -- passes --
    def seed_pass(self, *, reason="initial", rescan=False):
        """Reconcile mounts, then make the pending queue reflect current scope."""
        self.engine.rediscover_mounts()
        reconciled = self.refresh_mounts()
        connection = self.db.create()
        with self.db.write_lock:
            connection.execute("BEGIN IMMEDIATE")
            try:
                pass_id = int(self._meta_get(connection, "pass", "0") or 0)
                pending = connection.execute("SELECT 1 FROM queue WHERE state = 'pending' LIMIT 1").fetchone()
                if rescan or pending is None:
                    pass_id += 1
                    self._meta_set(connection, "pass", pass_id)
                    connection.execute("DELETE FROM queue")
                    for path, mount_id in self.scope_scan_roots():
                        if not self.engine.allowed(path):
                            continue
                        try:
                            identity = current_identity(path)
                        except OSError:
                            continue
                        name = os.path.basename(path.rstrip("/")) or "/"
                        if identity["kind"] == "dir":
                            self._record_entry(
                                connection,
                                path=path,
                                name=name,
                                parent="",
                                kind="dir",
                                identity=identity,
                                mount_id=mount_id,
                                content_state=STATE_DIRECTORY,
                                pass_id=pass_id,
                            )
                            self._enqueue(connection, path, mount_id, depth=path.count("/"))
                        else:
                            self._record_child(
                                connection,
                                path,
                                name,
                                os.path.dirname(path) or "/",
                                identity,
                                mount_id,
                                pass_id,
                            )
                voided = self._void_out_of_scope(connection, pass_id)
                connection.execute(
                    "INSERT INTO passes (started_unix, reason) VALUES (?,?)", (time.time(), reason)
                )
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        self._visited = None
        self._visited_pass = None
        # The queue was just rebuilt and the denial pass inside the transaction
        # recorded the scope it reconciled, which is what lets a later owner pause -
        # a change to nothing about scope - skip repeating that scan.
        self._bump_progress_epoch()
        return {
            "pass": pass_id,
            "voided_out_of_scope": voided,
            "queued_dirs": self.pending_dirs(),
            "mounts": reconciled,
        }

    def rescan(self, *, reason):
        """Seed the current authorized scope and ensure it has an indexing worker."""
        with self.db.write_lock:
            result = self.seed_pass(reason=reason, rescan=True)
            self._wake_background_locked()
            return result

    def _void_out_of_scope(self, connection, pass_id):
        """Queue and cached rows the authority in force now no longer permits.

        The scope is read on entry and recorded only when the pass ran to the end:
        ``adopt_policy`` compares against exactly what a completed pass reconciled, so
        a scope that moved while this was in flight cannot be mistaken for one that
        has already been enforced.
        """
        scope_reconciled = self._scope_signature()
        voided = 0
        for row in connection.execute("SELECT id, path FROM queue WHERE state IN ('pending','scanning')").fetchall():
            if not self.engine.allowed(row["path"]):
                connection.execute(
                    "UPDATE queue SET state = 'voided', error = 'policy_scope_changed' WHERE id = ?",
                    (row["id"],),
                )
                voided += 1
        stale_ids = self._denied_entry_ids(connection)
        for start in range(0, len(stale_ids), 500):
            chunk = tuple(stale_ids[start : start + 500])
            placeholders = ",".join("?" for _ in chunk)
            connection.execute(
                f"UPDATE entries SET stale = 1, error = 'policy_scope_changed'"
                f" WHERE id IN ({placeholders})",
                chunk,
            )
            connection.execute(f"DELETE FROM fts WHERE rowid IN ({placeholders})", chunk)
        if voided or stale_ids:
            self._meta_set(
                connection, "invalidations", int(self._meta_get(connection, "invalidations", "0") or 0) + 1
            )
            # Rows left the served set, so any count taken before this point is
            # history rather than an answer.
            self._bump_progress_epoch()
        self._voided_scope = scope_reconciled
        return {"queued_dirs": voided, "entries": len(stale_ids)}

    def _denied_entry_ids(self, connection):
        """Set-based detection, so a policy change does not need per-row Python.

        A row is denied when it is outside every permitted root **or** inside any
        owner exclusion. Joining those two tests with ``OR`` is the whole point:
        an exclusion must remove rows that the root list would otherwise allow.
        """
        owner_policy = self.engine.policy
        parts, params = [], []
        if owner_policy.mode == policy.POLICY_MODE_RESTRICTED and owner_policy.roots:
            allowed = " OR ".join(["(path = ? OR substr(path, 1, ?) = ?)"] * len(owner_policy.roots))
            parts.append(f"NOT ({allowed})")
            for root in owner_policy.roots:
                params.extend((root, len(root) + 1, root + "/"))
        for exclusion in owner_policy.exclusions:
            parts.append("(path = ? OR substr(path, 1, ?) = ?)")
            params.extend((exclusion, len(exclusion) + 1, exclusion + "/"))
        if not parts:
            return []
        rows = connection.execute(
            "SELECT id FROM entries WHERE stale = 0 AND (" + " OR ".join(parts) + ")", params
        ).fetchall()
        return [row["id"] for row in rows]

    # -- queue --
    def _enqueue(self, connection, path, mount_id, depth):
        connection.execute(
            "INSERT INTO queue (path, mount_id, depth, state, queued_unix) VALUES (?,?,?,'pending',?)"
            " ON CONFLICT(path) DO UPDATE SET state = CASE WHEN queue.state IN ('done','voided','gone')"
            " THEN 'pending' ELSE queue.state END, mount_id = excluded.mount_id",
            (path, mount_id, depth, time.time()),
        )

    def _next_queued(self, connection):
        return connection.execute(
            "SELECT id, path, mount_id, depth FROM queue WHERE state = 'pending' ORDER BY id LIMIT 1"
        ).fetchone()

    def pending_dirs(self):
        connection = self.db.read()
        return int(
            connection.execute("SELECT COUNT(*) FROM queue WHERE state IN ('pending','scanning')").fetchone()[0]
        )

    # -- progress / status --
    def progress(self):
        """Measure the index exactly. This is the expensive path: full-table counts.

        The explicit ``progress`` action calls this. Search coverage and control
        answers use :meth:`progress_snapshot` with explicit freshness instead of
        making successful retrieval wait for unrelated full-index counts.
        """
        with self._progress_lock:
            if not self._startup_complete.is_set():
                return self._unknown_progress("startup_in_progress")
            epoch = self._progress_epoch
        connection = self.db.read()
        # Count the wide entries table once. Separate file/stale counts force
        # repeated scans on large indexes; no extra index or migration is needed.
        recorded, files, stale = map(int, connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(kind = 'file'), 0),"
            " COALESCE(SUM(stale = 1), 0) FROM entries"
        ).fetchone())
        remaining_dirs = int(
            connection.execute("SELECT COUNT(*) FROM queue WHERE state IN ('pending','scanning')").fetchone()[0]
        )
        voided = int(connection.execute("SELECT COUNT(*) FROM queue WHERE state = 'voided'").fetchone()[0])
        errored = int(connection.execute("SELECT COUNT(*) FROM queue WHERE state = 'error'").fetchone()[0])
        total = recorded + remaining_dirs
        partial = remaining_dirs != 0 or self._scope_reseed_pending
        measured = {
            "state": self._state,
            "pass": int(self._meta_get(connection, "pass", "0") or 0),
            "processed": recorded,
            "files_recorded": files,
            "remaining": remaining_dirs,
            "remaining_is_directories": True,
            "total": total,
            "complete": not partial,
            "partial": partial,
            "batch_size": self.batch_size,
            "max_files": self.max_files,
            "no_permanent_file_ceiling": self.max_files is None,
            "throttle_us": self.throttle_us,
            "stale_entries": stale,
            "voided_dirs": voided,
            "error_dirs": errored,
            "invalidations": int(self._meta_get(connection, "invalidations", "0") or 0),
            "stop_reason": self._meta_get(connection, "last_stop_reason"),
            "policy_generation": self.engine.policy.generation,
            "indexing_paused": self.is_paused(),
        }
        if not self._publish_progress(measured, epoch):
            return self._unknown_progress("measurement_superseded")
        return measured

    def progress_snapshot(self, *, max_age_seconds=None, refresh=True):
        """The bounded progress answer, and the only one a control path may use.

        It never measures on the calling thread. Three honest states:

        * ``fresh`` — a measurement no older than the bound, reusable as it stands;
        * ``stale`` — a real measurement, reported with ``measured_unix`` and
          ``age_seconds`` so the caller can see how old it is; its conclusions are
          dropped if the index changed since it was taken;
        * ``unknown`` — nothing usable has been measured yet, so every counted
          field is ``None`` with ``counts_available: false``. A zero, or worse a
          ``complete: true``, would be a fabrication, and this refuses to say it.

        Inexpensive live facts (state, the owner's pause flag, the generation, the
        pacing configuration) are always current, because reading them costs
        nothing. A cold or aged snapshot also asks for one background measurement,
        throttled and single, so the next answer can be honest about numbers.
        """
        ttl = (
            self.progress_cache_ttl_seconds if max_age_seconds is None else float(max_age_seconds)
        )
        with self._progress_lock:
            if not self._startup_complete.is_set():
                snapshot = self._unknown_progress("startup_in_progress")
                snapshot["progress_cache_ttl_seconds"] = ttl
                snapshot["refresh_requested"] = False
                return snapshot
            cache = self._progress_cache
            epoch = self._progress_epoch
        now = time.time()
        if cache is None:
            snapshot = self._unknown_progress("not_measured_yet")
            usable = False
        else:
            age = max(0.0, now - cache["measured_unix"])
            changed = epoch != cache["measured_epoch"]
            snapshot = dict(cache)
            snapshot.update(self._live_progress_fields())
            snapshot["measured_unix"] = cache["measured_unix"]
            snapshot["age_seconds"] = round(age, 3)
            snapshot["counts_available"] = True
            snapshot["dirty_since_measurement"] = changed
            if changed:
                # The numbers still describe the index at measured_unix; what they
                # may not do is certify the present.
                for field in PROGRESS_CONCLUSION_FIELDS:
                    snapshot[field] = None
            usable = not changed and age <= ttl
            snapshot["freshness"] = "fresh" if usable else "stale"
        snapshot["progress_cache_ttl_seconds"] = ttl
        snapshot["refresh_requested"] = bool(
            not usable and refresh and self._schedule_progress_refresh()
        )
        return snapshot

    def _unknown_progress(self, reason):
        """An explicitly unmeasured progress answer. Carries no counts at all."""
        snapshot = self._live_progress_fields()
        snapshot.update({field: None for field in PROGRESS_MEASURED_FIELDS})
        snapshot["remaining_is_directories"] = True
        snapshot.update(
            {
                "freshness": "unknown",
                "counts_available": False,
                "measured_unix": None,
                "age_seconds": None,
                "dirty_since_measurement": None,
                "unknown_reason": reason,
            }
        )
        return snapshot

    def _live_progress_fields(self):
        """What progress can be answered without touching the tables."""
        return {
            "state": self._state,
            "indexing_paused": self.is_paused(),
            "policy_generation": self.engine.policy.generation,
            "batch_size": self.batch_size,
            "max_files": self.max_files,
            "no_permanent_file_ceiling": self.max_files is None,
            "throttle_us": self.throttle_us,
        }

    def _publish_progress(self, measured, epoch):
        with self._progress_lock:
            if not self._startup_complete.is_set() or epoch != self._progress_epoch:
                return False
            self._progress_cache = dict(
                measured, measured_unix=time.time(), measured_epoch=epoch
            )
            return True

    def _bump_progress_epoch(self):
        """Note that the index changed, so an older count is only history."""
        with self._progress_lock:
            self._progress_epoch += 1

    def _schedule_progress_refresh(self):
        """One active sampler, with atomic ownership and queued full-status work."""
        now = time.time()
        with self._progress_lock:
            if self._progress_refresh_running:
                return False
            if (not self._status_refresh_requested
                    and now - self._progress_refresh_unix < self.progress_refresh_min_interval_seconds):
                return False
            thread = threading.Thread(target=self._refresh_progress, name="herizon-core-progress", daemon=True)
            self._progress_refresher = thread
            self._progress_refresh_running = True
            try:
                thread.start()
            except BaseException:
                self._progress_refresh_running = False
                raise
        return True

    def _refresh_progress(self):
        try:
            apply_nice(self.nice_value)
            if self.io_idle:
                set_iopriority_idle()
            while True:
                with self._progress_lock:
                    delay = max(0.0, self.progress_refresh_min_interval_seconds - (
                        time.time() - self._progress_refresh_unix
                    ))
                if self._stop.wait(delay):
                    return
                with self._progress_lock:
                    detailed = self._status_refresh_requested
                    self._status_refresh_requested = False
                    epoch = self._progress_epoch
                    generation = self.engine.policy.generation
                    self._progress_refresh_unix = time.time()
                try:
                    if detailed:
                        measured = self.status()
                        with self._progress_lock:
                            if (self._startup_complete.is_set()
                                    and epoch == self._progress_epoch
                                    and generation == self.engine.policy.generation
                                    and measured["progress"].get("counts_available", True)):
                                self._status_cache = {
                                    "value": measured,
                                    "measured_unix": time.time(),
                                    "measured_epoch": epoch,
                                    "policy_generation": generation,
                                }
                                # This measurement also satisfies requests that
                                # joined it while the same epoch was in flight.
                                self._status_refresh_requested = False
                    else:
                        self.progress()
                except Exception:
                    # Failed measurements preserve the last honest cache.
                    pass
                finally:
                    self.db.close()
                with self._progress_lock:
                    if (not self._status_refresh_requested or self._stop.is_set()
                            or not self._startup_complete.is_set()):
                        self._progress_refresh_running = False
                        return
                    # A full request joined a progress-only or superseded scan.
                    # Keep sole ownership and drain it after the pacing interval.
        finally:
            self.db.close()
            with self._progress_lock:
                # Normal return relinquishes ownership above, atomically with
                # the pending-work check. An exceptional exit still releases it.
                if self._progress_refresher is threading.current_thread():
                    self._progress_refresh_running = False

    def status_snapshot(self, *, max_age_seconds=None, refresh=True):
        """Return full status without filesystem or SQLite reads on this thread.

        Aggregate statistics use the same single background sampler as progress.
        Until a measurement matches the current epoch and policy, aggregate fields
        are unknown, rather than fabricated zeros or an assertion of completion.
        """
        ttl = self.progress_cache_ttl_seconds if max_age_seconds is None else float(max_age_seconds)
        with self._progress_lock:
            startup = not self._startup_complete.is_set()
            cache = self._status_cache
            epoch = self._progress_epoch
            generation = self.engine.policy.generation
            age = None if cache is None else max(0.0, time.time() - cache["measured_unix"])
            changed = cache is not None and (
                cache["measured_epoch"] != epoch or cache["policy_generation"] != generation
            )
            usable = not startup and cache is not None and not changed and age <= ttl
            if usable:
                snapshot = copy.deepcopy(cache["value"])
            else:
                snapshot = {
                    "database": {
                        "path": self.db.path,
                        "bytes": None,
                        "journal": "wal",
                        "page_size": SQLITE_PAGE_SIZE,
                        "cache_size_kib": abs(SQLITE_CACHE_SIZE_KIB),
                        "mmap_size": SQLITE_MMAP_SIZE,
                        "fts_rows": None,
                    },
                    "content_states": None,
                    "kinds": None,
                    "recorded_mounts": None,
                    "scan_roots": None,
                    "unknown_reason": "startup_in_progress" if startup else (
                        "not_measured_yet" if cache is None else "measurement_not_current"
                    ),
                }
            snapshot.update({
                "state": "initializing" if startup else self._state,
                "counts_available": bool(usable),
                "refused_mounts": self.engine.mounts.status()["unavailable_or_refused_mounts"],
                "scope_roots": self.engine.scope_roots(),
                "policy_generation": generation,
            })
            if not usable and refresh and not startup:
                self._status_refresh_requested = True
        snapshot["progress"] = self.progress_snapshot(max_age_seconds=ttl, refresh=False)
        requested = not usable and refresh and not startup
        if requested:
            self._schedule_progress_refresh()
        snapshot["statistics_measurement"] = {
            "freshness": "fresh" if usable else ("stale" if cache is not None else "unknown"),
            "counts_available": bool(usable),
            "measured_unix": None if cache is None else cache["measured_unix"],
            "age_seconds": None if age is None else round(age, 3),
            "dirty_since_measurement": changed if cache is not None else None,
            "cache_ttl_seconds": ttl,
            "refresh_requested": bool(requested),
            "consistency": "completed_measurement_at_index_epoch_not_atomic_live_state",
        }
        return snapshot

    def progress_measurement_report(self):
        """How this index's progress measurement is bounded, as an answer can state it.

        Reported per index: "at most one measurement thread" is a promise about one
        index's own background work, not about every object a process happens to hold.
        """
        with self._progress_lock:
            refresher = self._progress_refresher
            cache = self._progress_cache
            epoch = self._progress_epoch
        return {
            "control_answers_measure_index": False,
            "measurement_threads": 1 if (refresher is not None and refresher.is_alive()) else 0,
            "measurement_thread_bound": 1,
            "cache_ttl_seconds": self.progress_cache_ttl_seconds,
            "refresh_min_interval_seconds": self.progress_refresh_min_interval_seconds,
            "measured": cache is not None,
            "measured_unix": None if cache is None else cache["measured_unix"],
            "index_epoch": epoch,
        }

    def status(self):
        # Initial reconciliation can hold or scan a large existing database.
        # Status must describe that work without opening/counting the same tables
        # on a request worker. Unknown counts are not an empty or complete index.
        with self._progress_lock:
            startup_progress = (
                self._unknown_progress("startup_in_progress")
                if not self._startup_complete.is_set() else None
            )
        if startup_progress is not None:
            return {
                "state": "initializing",
                "counts_available": False,
                "unknown_reason": "startup_in_progress",
                "database": {
                    "path": self.db.path,
                    "bytes": None,
                    "journal": "wal",
                    "page_size": SQLITE_PAGE_SIZE,
                    "cache_size_kib": abs(SQLITE_CACHE_SIZE_KIB),
                    "mmap_size": SQLITE_MMAP_SIZE,
                    "fts_rows": None,
                },
                "content_states": None,
                "kinds": None,
                "recorded_mounts": None,
                "refused_mounts": self.engine.mounts.status()["unavailable_or_refused_mounts"],
                "scope_roots": self.engine.scope_roots(),
                "scan_roots": None,
                "policy_generation": self.engine.policy.generation,
                "progress": startup_progress,
            }
        connection = self.db.read()
        content_states = {
            row["state"]: row["total"]
            for row in connection.execute(
                "SELECT COALESCE(content_state,'unknown') AS state, COUNT(*) AS total"
                " FROM entries GROUP BY 1"
            )
        }
        kinds = {
            row["kind"]: row["total"]
            for row in connection.execute("SELECT kind, COUNT(*) AS total FROM entries GROUP BY 1")
        }
        mounts = connection.execute(
            "SELECT mountpoint, state, mount_id FROM mounts ORDER BY mountpoint"
        ).fetchall()
        return {
            "database": {
                "path": self.db.path,
                "bytes": self.db.byte_size(),
                "journal": "wal",
                "page_size": SQLITE_PAGE_SIZE,
                "cache_size_kib": abs(SQLITE_CACHE_SIZE_KIB),
                "mmap_size": SQLITE_MMAP_SIZE,
                "fts_rows": connection.execute("SELECT COUNT(*) FROM fts").fetchone()[0],
            },
            "content_states": content_states,
            "kinds": kinds,
            "recorded_mounts": [dict(row) for row in mounts],
            "refused_mounts": self.engine.mounts.status()["unavailable_or_refused_mounts"],
            "scope_roots": self.engine.scope_roots(),
            "scan_roots": [path for path, _ in self.scope_scan_roots()],
            "policy_generation": self.engine.policy.generation,
            "progress": self.progress(),
        }

    # -- bounded, resumable indexing --
    def _ensure_visited(self, connection, pass_id):
        """Directory identities already walked this pass, mapped to their path.

        Deliberately keyed by identity but compared by path: a directory whose
        scan was interrupted and is now *resumed* is the same path, so it must be
        allowed, while the same identity appearing under a second path is a bind
        loop or a cross-mount duplicate and must be refused.
        """
        if self._visited is None or self._visited_pass != pass_id:
            self._visited = {
                (row["dev"], row["ino"]): row["path"]
                for row in connection.execute("SELECT dev, ino, path FROM scanned WHERE pass_id = ?", (pass_id,))
            }
            self._visited_pass = pass_id
        return self._visited

    def run_batch(self, limit=None):
        """Index at most ``limit`` recorded entries, then stop. Resumable."""
        budget = self.batch_size if limit is None else max(1, int(limit))
        connection = self.db.create()
        if self.is_paused():
            self._state = "paused"
            return {"recorded": 0, "remaining": self.pending_dirs(), "reason": "paused", "partial": True}
        recorded = 0
        stop_reason = None
        with self.db.write_lock:
            pass_id = self.current_pass()
            visited = self._ensure_visited(connection, pass_id)
            generation_at_start = self.engine.policy.generation
            while recorded < budget:
                if self._stop.is_set():
                    stop_reason = "stopped"
                    break
                if self.is_paused():
                    stop_reason = "paused"
                    break
                if self.engine.policy.generation != generation_at_start:
                    # Restrictions invalidate pending and in-flight work.
                    self._void_out_of_scope(connection, pass_id)
                    self._ensure_visited(connection, self.current_pass())
                    stop_reason = "policy_generation_changed"
                    break
                if self.max_files is not None:
                    total_files = int(
                        connection.execute("SELECT COUNT(*) FROM entries WHERE kind = 'file'").fetchone()[0]
                    )
                    if total_files >= self.max_files:
                        stop_reason = "max_files_reached"
                        break
                connection.execute("BEGIN IMMEDIATE")
                row = self._next_queued(connection)
                if row is None:
                    connection.execute("COMMIT")
                    stop_reason = "queue_empty"
                    break
                file_quota = None
                if self.max_files is not None:
                    total_files = int(
                        connection.execute("SELECT COUNT(*) FROM entries WHERE kind = 'file'").fetchone()[0]
                    )
                    if total_files >= self.max_files:
                        connection.execute("COMMIT")
                        stop_reason = "max_files_reached"
                        break
                    file_quota = self.max_files - total_files
                try:
                    connection.execute(
                        "UPDATE queue SET state = 'scanning', attempts = attempts + 1 WHERE id = ?",
                        (row["id"],),
                    )
                    processed, finished, quota_reached = self._scan_directory(
                        connection, row, visited, pass_id, budget - recorded, file_quota
                    )
                    if finished:
                        connection.execute(
                            "UPDATE queue SET state = 'done' WHERE id = ? AND state = 'scanning'", (row["id"],)
                        )
                    else:
                        # Resume this same directory on the next batch.
                        connection.execute(
                            "UPDATE queue SET state = 'pending' WHERE id = ? AND state = 'scanning'",
                            (row["id"],),
                        )
                    connection.execute("COMMIT")
                    if quota_reached:
                        stop_reason = "max_files_reached"
                        break
                except Exception as exc:
                    connection.execute("ROLLBACK")
                    connection.execute(
                        "UPDATE queue SET state = 'error', error = ? WHERE id = ?",
                        (f"{type(exc).__name__}:{exc}"[:400], row["id"]),
                    )
                    processed = 1
                recorded += processed
                if self.throttle_us:
                    time.sleep(self.throttle_us / 1_000_000)
            connection.execute(
                "UPDATE passes SET processed = processed + ?, recorded = recorded + ?"
                " WHERE id = (SELECT MAX(id) FROM passes)",
                (recorded, recorded),
            )
            self._meta_set(connection, "last_stop_reason", stop_reason or "batch_budget")
        remaining = self.pending_dirs()
        if recorded:
            self._bump_progress_epoch()
        if stop_reason == "queue_empty":
            self._state = "complete"
        elif self.is_paused():
            self._state = "paused"
        else:
            self._state = "resumable"
        return {
            "recorded": recorded,
            "remaining": remaining,
            "reason": stop_reason or "batch_budget",
            "partial": remaining != 0,
            "pass": pass_id,
        }

    def run_until_idle(self, *, max_batches=None):
        """Drain the queue in bounded batches; never loads a whole tree at once."""
        batches = 0
        while True:
            result = self.run_batch()
            batches += 1
            terminal = result["reason"] in (
                "queue_empty",
                "paused",
                "stopped",
                "policy_generation_changed",
                "max_files_reached",
            )
            if terminal or (max_batches is not None and batches >= max_batches):
                return {"batches": batches, "last": result, "remaining": result["remaining"]}

    def _scan_directory(self, connection, queue_row, visited, pass_id, budget, file_quota=None):
        """Walk one directory, honouring the batch budget and any file quota.

        Returns ``(recorded, finished, quota_reached)``. When the budget runs out
        mid-directory the queue row stays pending and the next batch resumes it,
        because already-recorded children are skipped by ``last_seen_pass``.
        """
        dirpath = queue_row["path"]
        mount_id = queue_row["mount_id"]
        try:
            dir_info = safe_lstat(dirpath)
        except RefusedOpen as refused:
            if refused.code == "missing":
                connection.execute(
                    "UPDATE queue SET state = 'gone', error = 'directory_missing' WHERE id = ?",
                    (queue_row["id"],),
                )
            elif refused.code in ("denied_by_os_privilege",):
                connection.execute(
                    "UPDATE queue SET state = 'error', error = ? WHERE id = ?",
                    (f"opendir:{refused.strerror or refused.code}"[:400], queue_row["id"]),
                )
            else:
                # A symlink, or a non-directory, standing in the chain: this
                # literal path is not a directory this service may walk, and
                # resolving it any further would leave the declared scope.
                connection.execute(
                    "UPDATE queue SET state = 'voided', error = ? WHERE id = ?",
                    (f"unwalkable_path:{refused.code}"[:400], queue_row["id"]),
                )
            return 1, True, False
        except OSError:
            connection.execute(
                "UPDATE queue SET state = 'gone', error = 'directory_missing' WHERE id = ?", (queue_row["id"],)
            )
            return 1, True, False
        dir_kind = kind_of_mode(dir_info.st_mode)
        if dir_kind == "symlink":
            # A queue row naming a symlink is refused, never resolved: following
            # it would move the walk outside the root that authorised it.
            connection.execute(
                "UPDATE queue SET state = 'voided', error = 'symlink_not_walked' WHERE id = ?",
                (queue_row["id"],),
            )
            return 1, True, False
        if dir_kind != "dir":
            connection.execute(
                "UPDATE queue SET state = 'voided', error = 'not_a_directory' WHERE id = ?", (queue_row["id"],)
            )
            return 1, True, False
        if not self.engine.allowed(dirpath):
            connection.execute(
                "UPDATE queue SET state = 'voided', error = 'policy_scope_changed' WHERE id = ?",
                (queue_row["id"],),
            )
            return 1, True, False
        key = (dir_info.st_dev, dir_info.st_ino)
        seen_path = visited.get(key)
        if seen_path is not None and seen_path != dirpath:
            # The same filesystem directory already walked under a different path:
            # a bind loop or cross-mount duplicate, not new content. A queue row
            # for the *same* path is an interrupted scan resuming, which is legal.
            connection.execute(
                "UPDATE queue SET state = 'voided', error = 'cycle_or_already_visited' WHERE id = ?",
                (queue_row["id"],),
            )
            return 1, True, False
        visited[key] = dirpath
        try:
            dir_fd = open_directory_fd(dirpath)
        except OSError as exc:
            reason = getattr(exc, "strerror", None) or str(exc)
            connection.execute(
                "UPDATE queue SET state = 'error', error = ? WHERE id = ?",
                (f"opendir:{reason}"[:400], queue_row["id"]),
            )
            self._record_entry(
                connection,
                path=dirpath,
                name=os.path.basename(dirpath.rstrip("/")) or "/",
                parent=os.path.dirname(dirpath) or "",
                kind="dir",
                identity=identity_from_stat(dir_info),
                mount_id=mount_id,
                content_state=STATE_UNREADABLE,
                pass_id=pass_id,
                error=f"unreadable_directory:{reason}"[:400],
            )
            return 1, True, False
        recorded = 0
        quota_reached = False
        finished = False
        try:
            # Children are reached through this already-contained descriptor, one
            # name at a time: re-resolving the parent path could land somewhere
            # else after a concurrent rename.
            names = sorted(os.listdir(dir_fd))
            for name in names:
                if recorded >= budget:
                    break
                path = _join(dirpath, name)
                if self._recorded_this_pass(connection, path, pass_id):
                    continue
                try:
                    info = os.lstat(name, dir_fd=dir_fd)
                except OSError as exc:
                    if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.EACCES):
                        continue
                    raise
                if file_quota is not None and stat_module.S_ISREG(info.st_mode):
                    if file_quota <= 0:
                        quota_reached = True
                        break
                    file_quota -= 1
                recorded += self._record_child(
                    connection,
                    path,
                    name,
                    dirpath,
                    identity_from_stat(info),
                    mount_id,
                    pass_id,
                    foreign_device=info.st_dev != dir_info.st_dev,
                    dir_fd=dir_fd,
                )
                if recorded and recorded % DIRECTORY_COMMIT_STRIDE == 0:
                    # Bound memory and I/O burst inside very large directories.
                    connection.execute("COMMIT")
                    connection.execute("BEGIN IMMEDIATE")
            else:
                # Every name was walked: this directory is genuinely finished.
                finished = True
                connection.execute(
                    "INSERT OR IGNORE INTO scanned (dev, ino, pass_id, path) VALUES (?,?,?,?)",
                    (dir_info.st_dev, dir_info.st_ino, pass_id, dirpath),
                )
        finally:
            os.close(dir_fd)
        return recorded, finished, quota_reached

    def _recorded_this_pass(self, connection, path, pass_id):
        return bool(
            connection.execute(
                "SELECT 1 FROM entries WHERE path = ? AND last_seen_pass = ?", (path, pass_id)
            ).fetchone()
        )

    def _record_child(
        self, connection, path, name, parent, identity, mount_id, pass_id,
        *, foreign_device=False, dir_fd=None,
    ):
        kind = identity["kind"]
        decision = self.engine.evaluate(path)
        if not decision.allowed:
            if decision.reason in ("excluded_by_owner", "outside_restricted_roots", "outside_local_mounts"):
                connection.execute(
                    "UPDATE entries SET stale = 1, error = ? WHERE path = ?",
                    (f"scope_denied:{decision.reason}", path),
                )
                connection.execute(
                    "DELETE FROM fts WHERE rowid = (SELECT id FROM entries WHERE path = ?)", (path,)
                )
            return 1
        governing = self.engine.mounts.mount_for_path(path)
        cross_mount = None
        if governing is not None and governing.mount_id != mount_id:
            # A different filesystem now sits here: carry its own identity rather
            # than the one we arrived with, so a remount cannot serve stale rows.
            mount_id = governing.mount_id
            cross_mount = "mount_boundary"
        elif foreign_device:
            cross_mount = "unlisted_foreign_device"
        elif governing is None:
            mount_id = f"implicit:dev={identity['dev']:x}"
        content_state = None
        hash_state = hash_hex = hash_bytes = None
        hash_truncated = 0
        text = None
        protected = decision.protected
        if kind == "dir":
            content_state = STATE_DIRECTORY
        elif kind == "file":
            inspect = inspect_file(
                path,
                protected=protected,
                size_hint=identity["size"],
                dir_fd=dir_fd,
                name=name if dir_fd is not None else None,
            )
            hash_state = inspect["hash_state"]
            hash_hex = inspect["hash_hex"]
            hash_bytes = inspect["hash_bytes"]
            hash_truncated = inspect["hash_truncated"]
            text = inspect["text"]
            content_state = inspect["content_state"]
            # A credential marker in the bytes protects the content even when the
            # filename said nothing; the name and metadata stay searchable.
            protected = protected or inspect["protected_by_content"]
        else:
            content_state = STATE_SYMLINK if kind == "symlink" else STATE_SPECIAL
        entry_id = self._record_entry(
            connection,
            path=path,
            name=name,
            parent=parent,
            kind=kind,
            identity=identity,
            mount_id=mount_id,
            content_state=content_state,
            pass_id=pass_id,
            hash_algo="sha256" if hash_hex else None,
            hash_hex=hash_hex,
            hash_bytes=hash_bytes,
            hash_truncated=hash_truncated,
            protected=1 if protected else 0,
            cross_mount=cross_mount,
            error=None if hash_state not in (STATE_DENIED, STATE_UNREADABLE) else hash_state,
        )
        if entry_id is not None:
            connection.execute("DELETE FROM fts WHERE rowid = ?", (entry_id,))
            connection.execute(
                "INSERT INTO fts (rowid, name, path, text) VALUES (?,?,?,?)",
                (entry_id, name, path, text or ""),
            )
        if kind == "dir":
            self._enqueue(connection, path, mount_id, depth=path.count("/"))
        return 1

    def _record_entry(self, connection, **kwargs):
        identity = kwargs["identity"]
        connection.execute(
            "INSERT INTO entries (path, parent, name, mount_id, kind, dev, ino, mode, uid, gid, size,"
            " mtime_ns, ctime_ns, nlink, content_state, hash_algo, hash_hex, hash_bytes, hash_truncated,"
            " protected, cross_mount, error, stale, policy_generation, last_seen_pass, indexed_unix)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)"
            " ON CONFLICT(path) DO UPDATE SET parent = excluded.parent, name = excluded.name,"
            " mount_id = excluded.mount_id, kind = excluded.kind, dev = excluded.dev,"
            " ino = excluded.ino, mode = excluded.mode, uid = excluded.uid, gid = excluded.gid,"
            " size = excluded.size, mtime_ns = excluded.mtime_ns, ctime_ns = excluded.ctime_ns,"
            " nlink = excluded.nlink, content_state = excluded.content_state,"
            " hash_algo = excluded.hash_algo, hash_hex = excluded.hash_hex,"
            " hash_bytes = excluded.hash_bytes, hash_truncated = excluded.hash_truncated,"
            " protected = excluded.protected, cross_mount = excluded.cross_mount,"
            " error = excluded.error, stale = 0, policy_generation = excluded.policy_generation,"
            " last_seen_pass = excluded.last_seen_pass, indexed_unix = excluded.indexed_unix",
            (
                kwargs["path"],
                kwargs["parent"],
                kwargs["name"],
                kwargs["mount_id"],
                kwargs["kind"],
                identity["dev"],
                identity["ino"],
                identity["mode"],
                identity["uid"],
                identity["gid"],
                identity["size"],
                identity["mtime_ns"],
                identity["ctime_ns"],
                identity["nlink"],
                kwargs.get("content_state"),
                kwargs.get("hash_algo"),
                kwargs.get("hash_hex"),
                kwargs.get("hash_bytes"),
                kwargs.get("hash_truncated", 0),
                kwargs.get("protected", 0),
                kwargs.get("cross_mount"),
                kwargs.get("error"),
                self.engine.policy.generation,
                kwargs.get("pass_id"),
                time.time(),
            ),
        )
        row = connection.execute("SELECT id FROM entries WHERE path = ?", (kwargs["path"],)).fetchone()
        return row["id"] if row else None

    # -- control --
    def pause(self):
        self._pause.set()
        self._state = "paused"

    def resume(self):
        self._pause.clear()
        if self._state == "paused":
            self._state = "resumable"

    def is_paused(self):
        return self._pause.is_set() or self.engine.policy.indexing_paused

    def request_stop(self):
        self._stop.set()

    def adopt_policy(self, engine):
        """Adopt a new policy generation and drop the work it no longer permits.

        The denial pass scans the whole entries table, so it runs when the *scope*
        changed and not when the owner merely paused or resumed: a pause moves the
        generation and stops the walker, and cannot make a recorded row less
        permitted than it was a moment before. Any change to mode, roots or
        exclusions still takes the full path, and the per-request authority check in
        ``search`` and ``read`` is untouched, so no answer leans on this bookkeeping.
        """
        self.engine = engine
        if engine.policy.indexing_paused:
            self._pause.set()
        else:
            self._pause.clear()
        signature = self._scope_signature()
        if self._voided_scope is not None and signature == self._voided_scope:
            return {"queued_dirs": 0, "entries": 0, "scope_unchanged": True}
        connection = self.db.create()
        with self.db.write_lock:
            invalidated = self._void_out_of_scope(connection, self.current_pass())
            if self._background_enabled:
                self._scope_reseed_pending = True
                self._bump_progress_epoch()
                self._wake_background_locked()
            return invalidated

    def _scope_signature(self):
        """The policy fields that decide which recorded rows may be served.

        ``_denied_entry_ids`` consults exactly these three, which is what makes the
        signature a fair test of whether a denial pass could change its answer: an
        unchanged mode, root list and exclusion list cannot deny a row it did not
        already deny.
        """
        owner_policy = self.engine.policy
        return (owner_policy.mode, tuple(owner_policy.roots), tuple(owner_policy.exclusions))

    def start_background(self, *, initial_delay=0.0, seed_reason=None):
        """Run optional initial reconciliation and indexing on the owned worker.

        The service can accept control requests while the initial seed pass does
        storage work. Startup completion and failure remain explicit to its caller.
        """
        with self.db.write_lock:
            if self._job is not None and self._job.is_alive():
                return self._job
            self._background_enabled = True
            self._stop.clear()
            return self._start_background_locked(initial_delay=initial_delay, seed_reason=seed_reason)

    def _wake_background_locked(self):
        # The retiring worker checks for work under the same lock. Work
        # queued just as it exits always has either that worker or its successor.
        if self._background_enabled and not self._stop.is_set() and not self.background_running():
            self._start_background_locked()

    def _start_background_locked(self, *, initial_delay=0.0, seed_reason=None):
        self._startup_error = None
        if seed_reason is not None:
            with self._progress_lock:
                self._startup_complete.clear()
                self._progress_cache = None
                self._progress_epoch += 1
                self._state = "initializing"
        else:
            self._startup_complete.set()

        def index_batches():
            if seed_reason is not None:
                try:
                    apply_nice(self.nice_value)
                    if self.io_idle:
                        set_iopriority_idle()
                    if initial_delay:
                        time.sleep(initial_delay)
                    self.seed_pass(reason=seed_reason)
                except BaseException as failure:
                    self._startup_error = failure
                    self._state = "error"
                finally:
                    with self._progress_lock:
                        self._progress_epoch += 1
                        self._startup_complete.set()
                if self._startup_error is not None or self._stop.is_set():
                    return
            else:
                apply_nice(self.nice_value)
                if self.io_idle:
                    set_iopriority_idle()
                if initial_delay:
                    time.sleep(initial_delay)
            self._state = "running"
            next_sample = 0.0
            constrained = False
            while not self._stop.is_set():
                if self.is_paused():
                    self._state = "paused"
                    self._stop.wait(0.5)
                    continue
                with self.db.write_lock:
                    if self._scope_reseed_pending and not self._stop.is_set() and not self.is_paused():
                        self.seed_pass(reason="owner-scope-change", rescan=True)
                        self._scope_reseed_pending = False
                        self._bump_progress_epoch()
                if time.monotonic() >= next_sample:
                    try:
                        from li.adaptive import snapshot
                        constrained = bool(snapshot()["constrained"])
                    except Exception:
                        # Sensor failure must not make search unavailable.
                        constrained = False
                    next_sample = time.monotonic() + 5.0
                if constrained:
                    result = self.run_batch(limit=min(32, self.batch_size))
                else:
                    result = self.run_batch()
                reason = result["reason"]
                if reason == "queue_empty":
                    with self.db.write_lock:
                        if self._scope_reseed_pending or self.pending_dirs():
                            continue
                        self._job = None
                        return
                if reason == "max_files_reached":
                    self._state = "bounded"
                    return
                if reason == "stopped":
                    return
                if constrained:
                    # Never sleep while holding the database write lock.
                    self._stop.wait(0.10)

        def worker():
            try:
                index_batches()
            finally:
                self.db.close()

        job = threading.Thread(target=worker, name="herizon-core-indexer", daemon=True)
        self._job = job
        try:
            job.start()
        except BaseException as failure:
            if seed_reason is not None:
                self._startup_error = failure
                self._state = "error"
                self._startup_complete.set()
            raise
        return job

    @property
    def startup_error(self):
        """Failure from the optional service-start seed pass, if any."""
        return self._startup_error

    def wait_for_startup(self):
        """Wait until startup reconciliation has stopped using the index DB."""
        self._startup_complete.wait()

    def stop_background(self, timeout=5.0):
        self._stop.set()
        job = self._job
        if job is not None and job.is_alive():
            job.join(timeout)
        return not (job is not None and job.is_alive())

    def background_running(self):
        return self._job is not None and self._job.is_alive()

    # -- retrieval --
    def search(
        self,
        query,
        *,
        mode="auto",
        limit=DEFAULT_SEARCH_LIMIT,
        offset=0,
        kinds=None,
        mount_id=None,
        verify=VERIFY_DEFAULT,
    ):
        if mode not in ("auto", "name", "text", "path", "glob"):
            raise IndexError_("invalid_search_mode", f"unknown search mode {mode!r}")
        if verify not in VERIFY_MODES:
            raise IndexError_("invalid_verify", "verify must be none|identity|content|hash")
        if not isinstance(query, str):
            raise IndexError_("invalid_type", "query must be a string")
        if len(query) > 512:
            raise IndexError_("query_too_long", "query exceeds 512 characters")
        limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
        offset = max(0, min(int(offset), MAX_SEARCH_OFFSET))
        connection = self.db.read()
        deadline = time.monotonic() + SEARCH_QUERY_TIMEOUT_SECONDS
        connection.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
        try:
            return self._search(
                query, mode=mode, limit=limit, offset=offset, kinds=kinds,
                mount_id=mount_id, verify=verify, connection=connection,
            )
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise IndexError_("query_timeout", "search query exceeded its work deadline") from exc
            raise
        finally:
            # Connections are per thread and reused: a cancelled query must not
            # poison the next request or an explicit progress measurement.
            connection.set_progress_handler(None, 0)

    def _search(
        self, query, *, mode, limit, offset, kinds, mount_id, verify, connection,
    ):
        where = ["entries.stale = 0"]
        params = []
        if kinds:
            where.append(f"kind IN ({','.join('?' for _ in kinds)})")
            params.extend(kinds)
        if mount_id:
            where.append("entries.mount_id = ?")
            params.append(mount_id)
        stripped = query.strip()
        join = ""
        order = "entries.indexed_unix DESC"
        use_fts = False
        if stripped and mode in ("auto", "text"):
            use_fts = True
            join = " JOIN fts ON fts.rowid = entries.id"
            where.append("fts MATCH ?")
            params.append(build_fts_expression(stripped, scope="text" if mode == "text" else None))
            order = "bm25(fts)"
        elif stripped:
            column = "entries.path" if mode in ("path", "glob") else "entries.name"
            if mode in ("glob", "path") or "*" in stripped or "?" in stripped:
                where.append(f"{column} LIKE ? ESCAPE '\\'")
                params.append(_glob_pattern(stripped) if mode == "glob" else _glob_pattern(stripped))
            else:
                where.append(f"{column} LIKE ? ESCAPE '\\'")
                params.append(_like_pattern(stripped))
            order = "entries.name"
        fetch_limit = min(limit + offset + 512, MAX_SEARCH_OFFSET)
        params.extend((fetch_limit, offset))
        sql = f"SELECT entries.* FROM entries{join} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?"
        rows = connection.execute(sql, params)
        hits = []
        dropped = {
            "denied_now": 0,
            "stale": 0,
            "missing": 0,
            "content_stale": 0,
            "unreadable": 0,
            "unverifiable": 0,
        }
        verified_calls = 0
        verified_bytes = 0
        verify_capped = False
        content_capped = False
        untrusted_served = 0
        page_truncated = False
        # A trusted hit must be proven *current*, and inode/size/mtime alone cannot
        # see a same-size rewrite that restored the old mtime. Content hashes are
        # rechecked against bytes read now unless the caller explicitly accepts a
        # weaker mode.
        want_content = verify in (VERIFY_CONTENT, VERIFY_HASH)
        for row in rows:
            if len(hits) >= limit:
                page_truncated = True
                break
            decision = self.engine.evaluate(row["path"])
            if not decision.allowed:
                dropped["denied_now"] += 1
                continue
            state = VALIDATION_UNVERIFIED
            evidence = EVIDENCE_NOT_CHECKED
            if verify != VERIFY_NONE and row["kind"] in (KIND_FILE, KIND_DIR):
                if verified_calls >= MAX_VERIFY_CALLS:
                    verify_capped = True
                    evidence = EVIDENCE_BUDGET_EXHAUSTED
                else:
                    budget = MAX_VERIFY_BYTES - verified_bytes
                    if want_content and budget <= 0:
                        content_capped = True
                        evidence = EVIDENCE_BUDGET_EXHAUSTED
                    else:
                        verified_calls += 1
                        state, evidence, used = verify_row_evidence(
                            row,
                            content_hash=want_content,
                            byte_budget=(budget if want_content else None),
                        )
                        verified_bytes += used
                        if state == VALIDATION_MISSING:
                            dropped["missing"] += 1
                            continue
                        if state == VALIDATION_STALE:
                            dropped["stale"] += 1
                            continue
                        if state == VALIDATION_CONTENT_STALE:
                            # The indexed text is no longer this file's text: refuse
                            # to serve it rather than launder stale evidence.
                            dropped["content_stale"] += 1
                            continue
                        if state == VALIDATION_UNREADABLE:
                            dropped["unreadable"] += 1
                            continue
                        if verify == VERIFY_HASH and row["kind"] == "file" and evidence != EVIDENCE_CONTENT_HASH:
                            # Strict mode: no stored hash means the content cannot
                            # be proven, so nothing is served for it.
                            dropped["unverifiable"] += 1
                            continue
            trusted = state == VALIDATION_VERIFIED and (
                evidence in (EVIDENCE_CONTENT_HASH, EVIDENCE_METADATA_ONLY)
                or (evidence == EVIDENCE_IDENTITY_ONLY and verify == VERIFY_IDENTITY)
            )
            if not trusted:
                untrusted_served += 1
                if evidence == EVIDENCE_BUDGET_EXHAUSTED:
                    content_capped = True
            hits.append(
                {
                    "id": row["id"],
                    "path": row["path"],
                    "name": row["name"],
                    "kind": row["kind"],
                    "size": row["size"],
                    "mode": row["mode"],
                    "uid": row["uid"],
                    "gid": row["gid"],
                    "mtime_ns": row["mtime_ns"],
                    "dev": row["dev"],
                    "ino": row["ino"],
                    "mount_id": row["mount_id"],
                    "content_state": row["content_state"],
                    "content_hash": row["hash_hex"],
                    "hash_truncated": bool(row["hash_truncated"]),
                    "protected_content": bool(row["protected"]),
                    "identity_state": state,
                    "evidence": evidence,
                    "trusted": trusted,
                    "policy_generation": decision.generation,
                }
            )
        progress = self.progress_snapshot()
        return {
            "query": query,
            "mode": mode,
            "hits": hits,
            "returned": len(hits),
            "limit": limit,
            "offset": offset,
            "next_offset": offset + len(hits) if (page_truncated or len(hits) == limit) else None,
            "page_truncated": page_truncated,
            "dropped": dropped,
            "verify_capped": verify_capped or content_capped,
            "content_capped": content_capped,
            "untrusted": untrusted_served,
            "partial": bool(
                self._scope_reseed_pending
                or progress.get("counts_available") is not True
                or progress.get("freshness") != "fresh"
                or progress["partial"]
                or page_truncated
                or dropped["denied_now"]
                or dropped["content_stale"]
                or dropped["unreadable"]
                or dropped["unverifiable"]
                or verify_capped
                or content_capped
            ),
            "coverage": {
                "indexed_entries": progress["processed"],
                "remaining_dirs": progress["remaining"],
                "complete": progress["complete"],
                "counts_available": progress["counts_available"],
                "freshness": progress["freshness"],
                "measured_unix": progress.get("measured_unix"),
                "age_seconds": progress.get("age_seconds"),
                "dirty_since_measurement": progress.get("dirty_since_measurement"),
                "verification": verify,
                "verified_lookups": verified_calls,
                "verified_bytes": verified_bytes,
                "verify_byte_budget": MAX_VERIFY_BYTES,
            },
        }

    def resolve_entry(self, entry_id=None, path=None):
        connection = self.db.read()
        if entry_id is not None:
            return connection.execute("SELECT * FROM entries WHERE id = ?", (int(entry_id),)).fetchone()
        return connection.execute(
            "SELECT * FROM entries WHERE path = ?", (policy.normalize_path(path),)
        ).fetchone()

    def _row_marks_protected(self, path):
        """Whether the index already knows this content is a credential.

        A filename can be innocent while the bytes are not, so the flag a caller
        sees on a current read reflects both the name rule and the marker rule.
        """
        connection = self.db.read()
        row = connection.execute(
            "SELECT protected FROM entries WHERE path = ? AND stale = 0", (path,)
        ).fetchone()
        return bool(row and row["protected"])

    def read(
        self,
        path,
        *,
        offset=0,
        max_bytes=DEFAULT_READ_BYTES,
        entry_id=None,
        expect_dev=None,
        expect_ino=None,
        expect_size=None,
        expect_mtime_ns=None,
        expect_hash=None,
    ):
        """Bytes from the *current* file only, after a policy check that runs now."""
        clean = policy.normalize_path(path)
        decision = self.engine.evaluate(clean, for_read=True)
        if not decision.allowed:
            return {
                "ok": False,
                "code": f"denied_{decision.reason}",
                "detail": decision.detail,
                "path": clean,
                "policy": decision.to_dict(),
            }
        max_bytes = max(0, min(int(max_bytes), MAX_READ_BYTES))
        offset = max(0, int(offset))
        row = None
        if entry_id is not None:
            row = self.resolve_entry(entry_id=entry_id)
            if row is None:
                return {"ok": False, "code": "unknown_entry", "path": clean}
            if row["path"] != clean:
                return {"ok": False, "code": "entry_path_mismatch", "path": clean}
        expected = {
            "dev": expect_dev if expect_dev is not None else (row["dev"] if row is not None else None),
            "ino": expect_ino if expect_ino is not None else (row["ino"] if row is not None else None),
            "size": expect_size if expect_size is not None else (row["size"] if row is not None else None),
            "mtime_ns": (
                expect_mtime_ns if expect_mtime_ns is not None else (row["mtime_ns"] if row is not None else None)
            ),
            "hash": expect_hash,
        }
        try:
            fd, info = open_document(clean)
        except RefusedOpen as refused:
            return {"ok": False, "code": refused.code, "path": clean}
        digest = hashlib.sha256()
        try:
            if expected["ino"] is not None and (info.st_ino != expected["ino"] or info.st_dev != expected["dev"]):
                return {"ok": False, "code": "stale_identity", "reason": "device_or_inode_changed", "path": clean}
            if expected["size"] is not None and info.st_size != expected["size"]:
                return {"ok": False, "code": "stale_identity", "reason": "size_changed", "path": clean}
            if expected["mtime_ns"] is not None and info.st_mtime_ns != expected["mtime_ns"]:
                return {"ok": False, "code": "stale_identity", "reason": "mtime_changed", "path": clean}
            blocks = []
            total = 0
            with os.fdopen(fd, "rb", closefd=False) as handle:
                if offset:
                    handle.seek(offset)
                while total < max_bytes:
                    block = handle.read(min(HASH_CHUNK_BYTES, max_bytes - total))
                    if not block:
                        break
                    digest.update(block)
                    blocks.append(block)
                    total += len(block)
                trailing = handle.read(1)
            payload = b"".join(blocks)
            if expected["hash"] is not None and (digest.hexdigest() != expected["hash"] or trailing):
                return {"ok": False, "code": "stale_identity", "reason": "content_hash_changed", "path": clean}
            whole = offset == 0 and not trailing
            return {
                "ok": True,
                "path": clean,
                "data": payload,
                "read_bytes": len(payload),
                "offset": offset,
                "truncated": bool(trailing) or (offset + len(payload) < info.st_size),
                "size": info.st_size,
                "identity": identity_from_stat(info),
                "content_hash": digest.hexdigest(),
                "hash_scope": "whole_file" if whole else "returned_window",
                "protected_content": decision.protected or self._row_marks_protected(clean),
                "mount_id": decision.mount_id,
                "policy": decision.to_dict(),
                "source": "current_file",
            }
        except OSError as exc:
            code = open_failure_code(exc)
            return {"ok": False, "code": code, "path": clean, "errno": exc.errno}
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def verify_sweep(self, *, limit=5000):
        """Mark rows whose current identity no longer agrees (explicit maintenance)."""
        connection = self.db.read()
        rows = connection.execute(
            "SELECT id, path, dev, ino, size, mtime_ns, kind, hash_hex FROM entries WHERE stale = 0 LIMIT ?",
            (int(limit),),
        ).fetchall()
        stale_ids, missing_ids = [], []
        for row in rows:
            state, _ = verify_row_identity(row)
            if state == VALIDATION_MISSING:
                missing_ids.append(row["id"])
            elif state == VALIDATION_STALE:
                stale_ids.append(row["id"])
        writer = self.db.create()
        with self.db.write_lock:
            writer.execute("BEGIN IMMEDIATE")
            for ids, reason in ((stale_ids, "identity_changed"), (missing_ids, "path_missing")):
                for entry_id in ids:
                    writer.execute("UPDATE entries SET stale = 1, error = ? WHERE id = ?", (reason, entry_id))
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    writer.execute(f"DELETE FROM fts WHERE rowid IN ({placeholders})", tuple(ids))
            writer.execute("COMMIT")
        if stale_ids or missing_ids:
            self._bump_progress_epoch()
        return {"stale": len(stale_ids), "missing": len(missing_ids)}

    def count_rows(self, **filters):
        connection = self.db.read()
        where, params = [], []
        for key, value in filters.items():
            if value is None:
                continue
            where.append(f"{key} = ?")
            params.append(value)
        sql = "SELECT COUNT(*) FROM entries"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return int(connection.execute(sql, params).fetchone()[0])

    def close(self):
        self.request_stop()
        self.stop_background(timeout=2.0)
        with self._progress_lock:
            refresher = self._progress_refresher
            self._progress_refresher = None
        if refresher is not None and refresher.is_alive():
            # Bounded: a measurement still in flight is abandoned rather than
            # turning a shutdown into a wait for a full-index count.
            refresher.join(timeout=1.0)
        self.db.close()


# --- query helpers ----------------------------------------------------------


def _looks_textual(head):
    if not head:
        return True
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return False
    printable = sum(1 for byte in head if 32 <= byte < 127 or byte in (9, 10, 13))
    return printable / max(1, len(head)) > 0.7


def _like_pattern(text):
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _glob_pattern(pattern):
    out = []
    for char in pattern:
        if char == "*":
            out.append("%")
        elif char == "?":
            out.append("_")
        elif char in ("\\", "%", "_", "[", "]"):
            out.append("\\" + char)
        else:
            out.append(char)
    return "".join(out)


def build_fts_expression(query, scope=None):
    """Quote every token: user text is data, never FTS5 syntax."""
    tokens = _TOKEN_RE.findall(query)
    if not tokens:
        raise IndexError_("empty_query", "search query has no indexable tokens")
    quoted = [token.replace('"', '""') for token in tokens]
    parts = [f'"{token}"' for token in quoted[:-1]]
    parts.append(f'"{quoted[-1]}"*')
    if scope:
        parts = [f"{scope}: {part}" for part in parts]
    return " ".join(parts)


__all__ = [
    "ALL_KINDS",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_READ_BYTES",
    "EVIDENCE_BUDGET_EXHAUSTED",
    "EVIDENCE_CONTENT_HASH",
    "EVIDENCE_IDENTITY_ONLY",
    "EVIDENCE_METADATA_ONLY",
    "EVIDENCE_NOT_CHECKED",
    "IndexDatabase",
    "IndexError_",
    "MAX_FILES",
    "MAX_HASH_BYTES",
    "MAX_READ_BYTES",
    "MAX_SEARCH_LIMIT",
    "MAX_TEXT_BYTES",
    "MAX_VERIFY_BYTES",
    "NON_DOCUMENT_KINDS",
    "PROGRESS_CACHE_TTL_SECONDS",
    "PROGRESS_CONCLUSION_FIELDS",
    "PROGRESS_MEASURED_FIELDS",
    "PROGRESS_REFRESH_MIN_INTERVAL_SECONDS",
    "RefusedOpen",
    "SQLITE_CACHE_SIZE_KIB",
    "SQLITE_MMAP_SIZE",
    "SQLITE_PAGE_SIZE",
    "STATE_BINARY",
    "STATE_DENIED",
    "STATE_DIRECTORY",
    "STATE_HASH_SKIPPED",
    "STATE_INDEXED",
    "STATE_PROTECTED",
    "STATE_PROTECTED_CONTENT",
    "STATE_SPECIAL",
    "STATE_SYMLINK",
    "STATE_TOO_LARGE",
    "SystemFileIndex",
    "VALIDATION_CONTENT_STALE",
    "VALIDATION_MISSING",
    "VALIDATION_STALE",
    "VALIDATION_UNREADABLE",
    "VALIDATION_UNVERIFIED",
    "VALIDATION_VERIFIED",
    "VERIFY_CONTENT",
    "VERIFY_DEFAULT",
    "VERIFY_HASH",
    "VERIFY_IDENTITY",
    "VERIFY_MODES",
    "VERIFY_NONE",
    "apply_nice",
    "build_fts_expression",
    "current_identity",
    "hash_open_document",
    "identity_from_stat",
    "inspect_file",
    "kind_of_mode",
    "open_child_document",
    "open_directory_fd",
    "open_document",
    "open_failure_code",
    "open_root_fd",
    "safe_lstat",
    "set_iopriority_idle",
    "stream_hash",
    "verify_row_evidence",
    "verify_row_identity",
]
