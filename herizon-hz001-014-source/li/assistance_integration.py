"""Explicit, reversible per-user opt-in for installed Herizon desktop clients."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
from typing import Callable, Literal

from li.os_assistance_preferences import private_directory


IntegrationKind = Literal["bash", "gtk"]
_LIMIT = 1024 * 1024
_STATE_LIMIT = 1_500_000
_RECOVERY_LIMIT = 16
_RECOVERY_BYTES_LIMIT = 16 * 1024 * 1024
_RECOVERY_DIR = ".herizon-integration-recovery"
_RENAME_NOREPLACE = 1
_RENAME_EXCHANGE = 2
_BASH_HOOK = (
    b"\n# Herizon local command assistance (user opted in)\n"
    b"[ ! -r /usr/share/herizon/shell/herizon-assist.bash ] || "
    b". /usr/share/herizon/shell/herizon-assist.bash\n"
)
_PROFILED_BASH_HOOK = b"[ ! -r /etc/profile.d/herizon-assist.sh ] || . /etc/profile.d/herizon-assist.sh\n"
_GTK_IMPORT = b'@import url("file:///usr/share/herizon/gtk/herizon-focus.css");\n'
_KINDS: tuple[IntegrationKind, ...] = ("bash", "gtk")
_STATE_SCHEMA = 2
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _has_profiled_bash_hook(data: bytes) -> bool:
    return any(
        line in (_PROFILED_BASH_HOOK, _PROFILED_BASH_HOOK.removesuffix(b"\n"))
        for line in data.splitlines(keepends=True)
    )


class IntegrationRefused(PermissionError):
    """An integration path, preview, trusted asset, or restore is unsafe/stale."""


def _renameat2(old_dir_fd: int, old_name: str, new_dir_fd: int, new_name: str, flags: int) -> None:
    """Call Linux renameat2; callers fail closed when libc/kernel lacks it."""
    try:
        function = getattr(ctypes.CDLL(None, use_errno=True), "renameat2")
    except (AttributeError, OSError) as exc:
        raise OSError(errno.ENOSYS, "renameat2 is unavailable") from exc
    function.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    function.restype = ctypes.c_int
    result = function(old_dir_fd, os.fsencode(old_name), new_dir_fd, os.fsencode(new_name), flags)
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), old_name, new_name)


@dataclass(frozen=True)
class IntegrationPreview:
    kind: IntegrationKind
    enable: bool
    noop: bool
    current_digest: str | None
    addition: bytes
    proposed_bytes: bytes | None
    proposed_digest: str | None
    target_existed: bool
    target_identity: tuple[int, int, int, int, int] | None
    parent_identity: tuple[tuple[str, tuple[int, int, int, int] | None], ...]
    explanation: str


@dataclass(frozen=True)
class IntegrationResult:
    kind: IntegrationKind
    changed: bool
    installed: bool
    restorable: bool
    digest: str | None


@dataclass(frozen=True)
class IntegrationStatus:
    kind: IntegrationKind
    installed: bool
    restorable: bool
    drift: bool


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode), info.st_nlink


def _directory_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate state key")
        result[key] = value
    return result


class IntegrationManager:
    """Preview and apply only the two fixed per-user integration files.

    Underscored constructor arguments are test seams. Product callers should
    construct this class without arguments; no operation accepts a target path.
    """

    def __init__(
        self,
        *,
        _home: Path | None = None,
        _state_dir: Path | None = None,
        _vendor_root: Path | None = None,
        _vendor_validator: Callable[[IntegrationKind, Path], bool] | None = None,
    ) -> None:
        self._home = Path(_home if _home is not None else Path.home()).absolute()
        if _state_dir is not None:
            self._state_dir = Path(_state_dir).absolute()
        else:
            state_home = os.environ.get("XDG_STATE_HOME")
            if state_home:
                candidate = Path(state_home)
                if not candidate.is_absolute():
                    raise IntegrationRefused("XDG state location must be absolute")
                base = candidate
            else:
                base = self._home / ".local" / "state"
            self._state_dir = base / "herizon" / "integration"
        self._vendor_root = Path(_vendor_root if _vendor_root is not None else "/usr/share/herizon").absolute()
        self._vendor_validator = _vendor_validator
        with _LOCKS_GUARD:
            self._thread_lock = _LOCKS.setdefault(str(self._state_dir), threading.RLock())

    def _validate_kind(self, kind: str) -> IntegrationKind:
        if kind not in _KINDS:
            raise IntegrationRefused("Only the fixed Bash and GTK integrations are supported")
        return kind  # type: ignore[return-value]

    def _target(self, kind: IntegrationKind) -> tuple[tuple[str, ...], str]:
        if kind == "bash":
            return (), ".bashrc"
        return (".config", "gtk-3.0"), "gtk.css"

    def _vendor(self, kind: IntegrationKind) -> Path:
        leaf = "herizon-assist.bash" if kind == "bash" else "herizon-focus.css"
        subdir = "shell" if kind == "bash" else "gtk"
        return self._vendor_root / subdir / leaf

    def _validate_vendor(self, kind: IntegrationKind) -> bytes:
        path = self._vendor(kind)
        try:
            if self._vendor_validator is not None:
                valid = self._vendor_validator(kind, path)
                info = path.lstat()
                valid = valid and stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            else:
                info = path.lstat()
                valid = stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                valid = valid and not (info.st_mode & 0o022)
                current = Path(path.anchor)
                for part in path.parts[1:-1]:
                    current /= part
                    parent = current.lstat()
                    if (not stat.S_ISDIR(parent.st_mode) or stat.S_ISLNK(parent.st_mode)
                            or parent.st_uid != 0 or parent.st_mode & 0o022):
                        valid = False
                        break
            if not valid or info.st_size > _LIMIT:
                raise IntegrationRefused("The installed integration asset is not trusted")
            data = path.read_bytes()
            if len(data) != info.st_size:
                raise IntegrationRefused("The installed integration asset changed during review")
            if kind == "bash" and b"\x00" in data:
                raise IntegrationRefused("The installed Bash asset is invalid")
            if kind == "gtk":
                data.decode("utf-8")
                if b"\x00" in data:
                    raise IntegrationRefused("The installed GTK asset is invalid")
            return data
        except IntegrationRefused:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise IntegrationRefused("The installed integration asset is unavailable") from exc

    @staticmethod
    def _safe_directory(info: os.stat_result, uid: int, *, home: bool = False) -> bool:
        mode = stat.S_IMODE(info.st_mode)
        sticky_root_tmp = info.st_uid == 0 and bool(mode & stat.S_ISVTX)
        return (stat.S_ISDIR(info.st_mode) and info.st_uid in {0, uid}
                and (not mode & 0o022 or sticky_root_tmp)
                and (not home or info.st_uid == uid))

    def _open_home(self) -> int:
        if os.name != "posix":
            raise IntegrationRefused("Secure descriptor-relative integration requires POSIX")
        home = self._home
        if not home.is_absolute():
            raise IntegrationRefused("Home directory must be absolute")
        uid = os.getuid()
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(home.anchor, flags)
        try:
            parts = home.parts[1:]
            for index, part in enumerate(parts):
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                info = os.fstat(fd)
                is_home = index == len(parts) - 1
                if not self._safe_directory(info, uid, home=is_home):
                    raise IntegrationRefused("Home ancestry has unsafe ownership or permissions")
            if not parts:
                raise IntegrationRefused("Root is not a valid user home")
            return fd
        except (OSError, IntegrationRefused) as exc:
            os.close(fd)
            if isinstance(exc, IntegrationRefused):
                raise
            raise IntegrationRefused("Home ancestry contains a symlink or unavailable directory") from exc

    def _open_parent(
        self,
        kind: IntegrationKind,
        *,
        create: bool = False,
        expected: tuple[tuple[str, tuple[int, int, int, int] | None], ...] | None = None,
    ) -> tuple[int | None, tuple[tuple[str, tuple[int, int, int, int] | None], ...]]:
        directories, _leaf = self._target(kind)
        home_fd = self._open_home()
        fd: int | None = home_fd
        records: list[tuple[str, tuple[int, int, int, int] | None]] = []
        uid = os.getuid()
        try:
            for index, component in enumerate(directories):
                try:
                    child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    info = os.fstat(child)
                    if not self._safe_directory(info, uid) or info.st_uid != uid:
                        os.close(child)
                        raise IntegrationRefused("Integration parent directory is unsafe")
                    identity = _directory_identity(info)
                except FileNotFoundError:
                    identity = None
                    if create:
                        if expected is not None and (index >= len(expected) or expected[index] != (component, None)):
                            raise IntegrationRefused("Integration parent changed since preview")
                        os.mkdir(component, 0o700, dir_fd=fd)
                        child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        info = os.fstat(child)
                        if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
                            os.close(child)
                            raise IntegrationRefused("New integration directory is not private")
                        identity = _directory_identity(info)
                    else:
                        records.append((component, None))
                        records.extend((later, None) for later in directories[index + 1:])
                        os.close(fd)
                        return None, tuple(records)
                if expected is not None and (index >= len(expected) or expected[index] != (component, identity)):
                    if create and index < len(expected) and expected[index] == (component, None) and identity is not None:
                        # The directory was created by this operation after confirming absence.
                        pass
                    else:
                        if 'child' in locals():
                            os.close(child)
                        raise IntegrationRefused("Integration parent changed since preview")
                records.append((component, identity))
                os.close(fd)
                fd = child
            return fd, tuple(records)
        except (OSError, IntegrationRefused) as exc:
            if fd is not None:
                os.close(fd)
            if isinstance(exc, IntegrationRefused):
                raise
            raise IntegrationRefused("Integration parent is unavailable or unsafe") from exc

    def _read_leaf(self, parent_fd: int, leaf: str) -> tuple[bytes, tuple[int, int, int, int, int], int] | None:
        try:
            fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise IntegrationRefused("Integration target is a symlink or cannot be read") from exc
        try:
            info = os.fstat(fd)
            uid = os.getuid()
            self._validate_leaf_info(info, uid)
            if info.st_size > _LIMIT:
                raise IntegrationRefused("Integration target exceeds the size limit")
            chunks = bytearray()
            while len(chunks) <= _LIMIT:
                piece = os.read(fd, min(65536, _LIMIT + 1 - len(chunks)))
                if not piece:
                    break
                chunks.extend(piece)
            if len(chunks) > _LIMIT:
                raise IntegrationRefused("Integration target exceeds the size limit")
            return bytes(chunks), _identity(info), stat.S_IMODE(info.st_mode)
        finally:
            os.close(fd)

    @staticmethod
    def _validate_leaf_info(info: os.stat_result, uid: int) -> None:
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1
                or info.st_mode & 0o7022 or info.st_mode & 0o7000):
            raise IntegrationRefused("Integration target ownership, type, or permissions are unsafe")

    @staticmethod
    def _preflight_renameat2(parent_fd: int) -> None:
        """Prove both required flags work before recording or changing user files."""
        first = f".herizon-probe-{secrets.token_hex(12)}"
        second = f".herizon-probe-{secrets.token_hex(12)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        created: dict[str, tuple[int, int]] = {}
        try:
            for name in (first, second):
                fd = os.open(name, flags, 0o600, dir_fd=parent_fd)
                try:
                    info = os.fstat(fd)
                    created[name] = (info.st_dev, info.st_ino)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            try:
                _renameat2(parent_fd, first, parent_fd, second, _RENAME_NOREPLACE)
            except OSError as exc:
                if exc.errno != errno.EEXIST:
                    raise
            else:
                raise OSError(errno.EINVAL, "RENAME_NOREPLACE did not refuse an existing name")
            _renameat2(parent_fd, first, parent_fd, second, _RENAME_EXCHANGE)
            os.fsync(parent_fd)
        except (OSError, IntegrationRefused) as exc:
            raise IntegrationRefused("Required atomic rename support is unavailable") from exc
        finally:
            owned_inodes = set(created.values())
            for name, identity in created.items():
                try:
                    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if (stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) in owned_inodes
                        and info.st_uid == os.getuid() and info.st_nlink == 1 and info.st_size == 0):
                    os.unlink(name, dir_fd=parent_fd)
            os.fsync(parent_fd)

    @staticmethod
    def _open_recovery_dir(parent_fd: int, *, create: bool) -> int:
        try:
            fd = os.open(_RECOVERY_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        except FileNotFoundError:
            if not create:
                raise IntegrationRefused("Integration recovery directory is unavailable")
            try:
                os.mkdir(_RECOVERY_DIR, 0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
            fd = os.open(_RECOVERY_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        except OSError as exc:
            raise IntegrationRefused("Integration recovery directory is unsafe") from exc
        info = os.fstat(fd)
        parent_info = os.fstat(parent_fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700 or info.st_dev != parent_info.st_dev):
            os.close(fd)
            raise IntegrationRefused("Integration recovery directory must be private and on the target filesystem")
        return fd

    @staticmethod
    def _recovery_usage(recovery_fd: int) -> tuple[int, int]:
        count = 0
        total = 0
        try:
            iterator = os.scandir(recovery_fd)
            for entry in iterator:
                count += 1
                if count > _RECOVERY_LIMIT:
                    raise IntegrationRefused("Integration recovery storage is full")
                if not re.fullmatch(r"[0-9a-f]{32}", entry.name):
                    raise IntegrationRefused("Integration recovery directory contains an unknown entry")
                info = entry.stat(follow_symlinks=False)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                        or info.st_size > _LIMIT or info.st_mode & 0o022):
                    raise IntegrationRefused("Integration recovery entry is unsafe")
                total += info.st_size
                if total > _RECOVERY_BYTES_LIMIT:
                    raise IntegrationRefused("Integration recovery storage exceeds its byte limit")
        except OSError as exc:
            raise IntegrationRefused("Integration recovery directory cannot be inspected safely") from exc
        return count, total

    def _reconcile_recovery_tokens(self, recovery_fd: int, state: dict | None) -> list[str]:
        """Keep only journal names that still identify safe, readable recovery files."""
        if state is None:
            self._recovery_usage(recovery_fd)
            return []
        self._recovery_usage(recovery_fd)
        with os.scandir(recovery_fd) as entries:
            present = {entry.name for entry in entries}
        retained: list[str] = []
        for token in state["held_tokens"]:
            if token not in present:
                # A previous completed absent-target create consumed its stage name.
                # Prune only this stale metadata; never remove any recovery file.
                continue
            self._read_recovery_file(recovery_fd, token)
            retained.append(token)
        pending = state["pending_token"]
        if pending is not None and pending in present:
            payload, _identity_value = self._read_recovery_file(recovery_fd, pending)
            if _sha(payload) not in {state["before_digest"], state["after_digest"]}:
                raise IntegrationRefused("Pending integration recovery file does not match its recorded digests")
            retained.append(pending)
        return retained

    @staticmethod
    def _new_recovery_token(recovery_fd: int, content_size: int) -> str:
        count, total = IntegrationManager._recovery_usage(recovery_fd)
        if count >= _RECOVERY_LIMIT or total + content_size > _RECOVERY_BYTES_LIMIT:
            raise IntegrationRefused("Integration recovery storage is full")
        for _ in range(8):
            token = secrets.token_hex(16)
            try:
                os.stat(token, dir_fd=recovery_fd, follow_symlinks=False)
            except FileNotFoundError:
                return token
        raise IntegrationRefused("Could not reserve a unique recovery name")

    @staticmethod
    def _write_recovery_file(recovery_fd: int, token: str, data: bytes, mode: int) -> tuple[int, int, int, int, int]:
        if not re.fullmatch(r"[0-9a-f]{32}", token) or len(data) > _LIMIT:
            raise IntegrationRefused("Integration recovery candidate is invalid")
        count, total = IntegrationManager._recovery_usage(recovery_fd)
        if count >= _RECOVERY_LIMIT or total + len(data) > _RECOVERY_BYTES_LIMIT:
            raise IntegrationRefused("Integration recovery storage is full")
        fd = os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=recovery_fd)
        try:
            os.fchmod(fd, mode)
            offset = 0
            while offset < len(data):
                written = os.write(fd, data[offset:])
                if written <= 0:
                    raise IntegrationRefused("Integration recovery candidate could not be written")
                offset += written
            os.fsync(fd)
            info = os.fstat(fd)
            return _identity(info)
        finally:
            os.close(fd)

    @staticmethod
    def _read_recovery_file(recovery_fd: int, token: str) -> tuple[bytes, tuple[int, int, int, int, int]]:
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise IntegrationRefused("Integration recovery token is invalid")
        try:
            fd = os.open(token, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=recovery_fd)
        except OSError as exc:
            raise IntegrationRefused("Integration recovery file is unavailable") from exc
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_size > _LIMIT or info.st_mode & 0o022):
                raise IntegrationRefused("Integration recovery file is unsafe")
            chunks = bytearray()
            while len(chunks) <= _LIMIT:
                part = os.read(fd, min(65536, _LIMIT + 1 - len(chunks)))
                if not part:
                    break
                chunks.extend(part)
            if len(chunks) > _LIMIT:
                raise IntegrationRefused("Integration recovery file exceeds the size limit")
            return bytes(chunks), _identity(info)
        finally:
            os.close(fd)

    def _snapshot(self, kind: IntegrationKind):
        parent_fd, parent_identity = self._open_parent(kind)
        if parent_fd is None:
            return None, None, 0, parent_identity
        try:
            leaf = self._target(kind)[1]
            found = self._read_leaf(parent_fd, leaf)
            if found is None:
                return None, None, 0, parent_identity
            data, identity, mode = found
            return data, identity, mode, parent_identity
        finally:
            os.close(parent_fd)

    def _state_path(self, kind: IntegrationKind) -> str:
        return f"{kind}.json"

    def _read_state(self, kind: IntegrationKind) -> dict | None:
        if not self._state_dir.exists() and not self._state_dir.is_symlink():
            return None
        try:
            with private_directory(self._state_dir) as directory_fd:
                name = self._state_path(kind)
                if directory_fd is None:
                    path = self._state_dir / name
                    if path.is_symlink():
                        raise IntegrationRefused("Integration state is a symlink")
                    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                else:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
                        raise IntegrationRefused("Integration state file is unsafe")
                    raw = stream.read(_STATE_LIMIT + 1)
                if len(raw) > _STATE_LIMIT:
                    raise IntegrationRefused("Integration state exceeds the size limit")
                value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
                return self._validate_state(kind, value)
        except FileNotFoundError:
            return None
        except IntegrationRefused:
            raise
        except (OSError, ValueError, UnicodeError, TypeError) as exc:
            raise IntegrationRefused("Integration state is unavailable or invalid") from exc

    def _validate_state(self, kind: IntegrationKind, value: object) -> dict:
        keys = {"schema", "kind", "phase", "had_file", "before_b64", "before_digest", "before_mode",
                "after_digest", "held_tokens", "pending_token"}
        if (type(value) is not dict or set(value) != keys or type(value.get("schema")) is not int
                or value.get("schema") != _STATE_SCHEMA
                or value.get("kind") != kind or value.get("phase") not in {"pending", "applied", "restoring", "restored"}
                or type(value.get("had_file")) is not bool or type(value.get("before_b64")) is not str
                or type(value.get("before_digest")) is not str or type(value.get("after_digest")) is not str
                or type(value.get("before_mode")) is not int or not 0 <= value["before_mode"] <= 0o777
                or type(value.get("held_tokens")) is not list or len(value["held_tokens"]) > _RECOVERY_LIMIT
                or value.get("pending_token") is not None and type(value.get("pending_token")) is not str):
            raise IntegrationRefused("Integration recovery record is invalid")
        tokens = value["held_tokens"]
        if (any(type(token) is not str or not re.fullmatch(r"[0-9a-f]{32}", token) for token in tokens)
                or len(tokens) != len(set(tokens))):
            raise IntegrationRefused("Integration recovery token list is invalid")
        pending_token = value["pending_token"]
        if pending_token is not None and (not re.fullmatch(r"[0-9a-f]{32}", pending_token)
                                          or pending_token in tokens):
            raise IntegrationRefused("Pending integration recovery token is invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", value["before_digest"]) or not re.fullmatch(r"[0-9a-f]{64}", value["after_digest"]):
            raise IntegrationRefused("Integration recovery digest is invalid")
        try:
            before = base64.b64decode(value["before_b64"], validate=True)
        except (ValueError, TypeError) as exc:
            raise IntegrationRefused("Integration recovery snapshot is invalid") from exc
        if len(before) > _LIMIT or _sha(before) != value["before_digest"]:
            raise IntegrationRefused("Integration recovery snapshot does not match its digest")
        if (not value["had_file"] and (before or value["before_mode"] != 0)) or (value["had_file"] and value["before_mode"] == 0):
            raise IntegrationRefused("Integration recovery file state is inconsistent")
        return value

    @contextmanager
    def _state_lock(self):
        with self._thread_lock:
            try:
                import fcntl
            except ImportError:
                fcntl = None
            with private_directory(self._state_dir) as directory_fd:
                if directory_fd is None:
                    yield
                    return
                fd = os.open("integration.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600,
                             dir_fd=directory_fd)
                try:
                    info = os.fstat(fd)
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                            or stat.S_IMODE(info.st_mode) != 0o600):
                        raise IntegrationRefused("Integration lock is unsafe")
                    if fcntl is not None:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError as exc:
                            raise IntegrationRefused("Another integration update is active") from exc
                    yield
                finally:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)

    def _write_state(self, kind: IntegrationKind, value: dict) -> None:
        value = self._validate_state(kind, value)
        raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        if len(raw) > _STATE_LIMIT:
            raise IntegrationRefused("Integration recovery snapshot exceeds the state limit")
        name = self._state_path(kind)
        with private_directory(self._state_dir) as directory_fd:
            temp = f".{name}.{secrets.token_hex(12)}.tmp"
            if directory_fd is None:
                target = self._state_dir / name
                if target.is_symlink():
                    raise IntegrationRefused("Integration state is a symlink")
                fd = os.open(self._state_dir / temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    os.write(fd, raw)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(self._state_dir / temp, target)
                return
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
            try:
                os.fchmod(fd, 0o600)
                offset = 0
                while offset < len(raw):
                    written = os.write(fd, raw[offset:])
                    if written <= 0:
                        raise IntegrationRefused("Integration recovery record could not be saved")
                    offset += written
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.replace(temp, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                os.fsync(directory_fd)
            finally:
                try:
                    os.unlink(temp, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass

    def _remove_state(self, kind: IntegrationKind) -> None:
        if not self._state_dir.exists():
            return
        with private_directory(self._state_dir) as directory_fd:
            name = self._state_path(kind)
            if directory_fd is None:
                path = self._state_dir / name
                if path.is_symlink():
                    raise IntegrationRefused("Integration state is a symlink")
                path.unlink(missing_ok=True)
                return
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
            except FileNotFoundError:
                return
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) != 0o600):
                    raise IntegrationRefused("Integration recovery record is unsafe")
            finally:
                os.close(fd)
            os.unlink(name, dir_fd=directory_fd)
            os.fsync(directory_fd)

    @staticmethod
    def _charset_position(data: bytes) -> int:
        offset = 3 if data.startswith(b"\xef\xbb\xbf") else 0
        match = re.match(rb'@charset "([A-Za-z0-9._-]+)";\r?\n', data[offset:])
        if match:
            if match.group(1).lower() not in {b"utf-8", b"utf8"}:
                raise IntegrationRefused("GTK stylesheet uses an unsupported charset")
            return offset + match.end()
        if b"@charset" in data.lower():
            raise IntegrationRefused("GTK stylesheet has a malformed or misplaced charset declaration")
        return offset

    def _enable_bytes(self, kind: IntegrationKind, before: bytes | None) -> tuple[bytes, bytes, str]:
        original = before or b""
        addition = _BASH_HOOK if kind == "bash" else _GTK_IMPORT
        if kind == "bash":
            lines = original.splitlines(keepends=True)
            profiled_hook_present = _has_profiled_bash_hook(original)
            recognized = _BASH_HOOK in original or profiled_hook_present
            remainder = original.replace(_BASH_HOOK, b"")
            remainder = b"".join(
                line for line in remainder.splitlines(keepends=True)
                if line not in (_PROFILED_BASH_HOOK, _PROFILED_BASH_HOOK.removesuffix(b"\n"))
            )
            if (b"/usr/share/herizon/shell/herizon-assist.bash" in remainder
                    or b"/etc/profile.d/herizon-assist.sh" in remainder):
                raise IntegrationRefused("Bash file contains an ambiguous Herizon hook")
            if recognized:
                return original, b"", "The Bash hook is already present; no file was changed."
            proposed = original + addition
            explanation = "The fixed Herizon hook will be added after your current Bash text."
        else:
            try:
                original.decode("utf-8")
            except UnicodeError as exc:
                raise IntegrationRefused("GTK stylesheet is not valid UTF-8") from exc
            position = self._charset_position(original)
            if addition in original:
                if original.find(addition) == position:
                    return original, b"", "The GTK import is already in a valid leading position; no file was changed."
                raise IntegrationRefused("GTK stylesheet contains a misplaced Herizon import")
            if b"/usr/share/herizon/gtk/herizon-focus.css" in original:
                raise IntegrationRefused("GTK stylesheet contains an ambiguous Herizon import")
            proposed = original[:position] + addition + original[position:]
            explanation = "The fixed GTK import will precede your rules; your existing rules remain later and authoritative."
        if len(proposed) > _LIMIT:
            raise IntegrationRefused("Integration would exceed the user-file size limit")
        return proposed, addition, explanation

    def _plan(self, kind: IntegrationKind, enable: bool) -> IntegrationPreview:
        kind = self._validate_kind(kind)
        if type(enable) is not bool:
            raise IntegrationRefused("Integration choice must be explicit")
        before, identity, mode, parents = self._snapshot(kind)
        current_digest = _sha(before) if before is not None else None
        state = self._read_state(kind)
        if enable:
            self._validate_vendor(kind)
            if state is not None:
                if current_digest == state["after_digest"] and state["phase"] in {"pending", "applied"}:
                    return IntegrationPreview(kind, True, True, current_digest, b"", before,
                                              current_digest, before is not None, identity, parents,
                                              "The applied integration is already current; no file was changed.")
                if (self._matches_preimage(state, before)
                        or (state["phase"] == "restoring" and current_digest == state["after_digest"])):
                    pass
                else:
                    raise IntegrationRefused("A previous integration record is stale; inspect or restore it first")
            proposed, added, explanation = self._enable_bytes(kind, before)
            changed = before is None or proposed != before
            return IntegrationPreview(kind, True, not changed, current_digest, added, proposed,
                                      _sha(proposed), before is not None, identity, parents, explanation)

        if state is None:
            return IntegrationPreview(kind, False, True, current_digest, b"", before,
                                      current_digest, before is not None, identity, parents,
                                      "No restorable Herizon integration was applied for this file.")
        if state["phase"] in {"restoring", "restored"} and self._matches_preimage(state, before):
            return IntegrationPreview(kind, False, True, current_digest, b"", before,
                                      current_digest, before is not None, identity, parents,
                                      "The integration is already restored; the private recovery record remains safe.")
        if current_digest != state["after_digest"]:
            raise IntegrationRefused("The file changed after opt-in; restore is refused to preserve your edits")
        original = base64.b64decode(state["before_b64"], validate=True)
        proposed = original if state["had_file"] else None
        proposed_digest = state["before_digest"] if state["had_file"] else None
        return IntegrationPreview(kind, False, False, current_digest, b"", proposed,
                                  proposed_digest, before is not None, identity, parents,
                                  "Only the exact saved pre-opt-in bytes will be restored.")

    @staticmethod
    def _matches_preimage(state: dict, data: bytes | None) -> bool:
        if state["phase"] not in {"pending", "restoring", "restored"}:
            return False
        if state["had_file"]:
            return data is not None and _sha(data) == state["before_digest"]
        return data is None and state["before_digest"] == _sha(b"")

    def preview(self, kind: IntegrationKind, enable: bool = True) -> IntegrationPreview:
        return self._plan(kind, enable)

    def _compare_plan(self, plan: IntegrationPreview) -> None:
        if type(plan) is not IntegrationPreview:
            raise IntegrationRefused("Integration preview is invalid")
        fresh = self._plan(plan.kind, plan.enable)
        if fresh != plan:
            raise IntegrationRefused("Integration preview is stale or was modified")

    def _atomic_target_write(
        self,
        kind: IntegrationKind,
        plan: IntegrationPreview,
        data: bytes | None,
        *,
        mode: int,
        recovery_token: str | None,
    ) -> None:
        parent_fd, actual_parents = self._open_parent(kind, create=True, expected=plan.parent_identity)
        if parent_fd is None:
            raise IntegrationRefused("Integration target parent could not be created")
        leaf = self._target(kind)[1]
        try:
            current = self._read_leaf(parent_fd, leaf)
            if plan.target_existed:
                if current is None or current[1] != plan.target_identity or _sha(current[0]) != plan.current_digest:
                    raise IntegrationRefused("Integration target changed immediately before update")
            elif current is not None:
                raise IntegrationRefused("Integration target appeared after preview")
            if not os.access(".", os.W_OK, dir_fd=parent_fd, effective_ids=True):
                raise IntegrationRefused("Integration target directory is not writable by this user")

            if data is None:
                if current is None or recovery_token is None:
                    raise IntegrationRefused("Integration restore target disappeared")
                recovery_fd = self._open_recovery_dir(parent_fd, create=True)
                try:
                    count, total = self._recovery_usage(recovery_fd)
                    if count >= _RECOVERY_LIMIT or total + len(current[0]) > _RECOVERY_BYTES_LIMIT:
                        raise IntegrationRefused("Integration recovery storage is full")
                    _renameat2(parent_fd, leaf, recovery_fd, recovery_token, _RENAME_NOREPLACE)
                    os.fsync(parent_fd)
                    os.fsync(recovery_fd)
                    try:
                        displaced, displaced_identity = self._read_recovery_file(recovery_fd, recovery_token)
                    except IntegrationRefused as exc:
                        raise IntegrationRefused("Removed config was retained for recovery; outcome is uncertain") from exc
                    if displaced_identity != plan.target_identity or _sha(displaced) != plan.current_digest:
                        try:
                            _renameat2(recovery_fd, recovery_token, parent_fd, leaf, _RENAME_NOREPLACE)
                            os.fsync(parent_fd)
                            os.fsync(recovery_fd)
                        except OSError as rollback_error:
                            raise IntegrationRefused(
                                "Concurrent config was retained in recovery; rollback could not safely restore the path"
                            ) from rollback_error
                        raise IntegrationRefused("Concurrent config was restored and retained; no restore was applied")
                except OSError as exc:
                    raise IntegrationRefused("Config removal was refused by atomic no-replace move") from exc
                finally:
                    os.close(recovery_fd)
                return

            if len(data) > _LIMIT:
                raise IntegrationRefused("Integration file exceeds the size limit")
            if plan.target_existed:
                if recovery_token is None:
                    raise IntegrationRefused("Existing config replacement requires a recovery token")
                recovery_fd = self._open_recovery_dir(parent_fd, create=True)
                try:
                    stage_identity = self._write_recovery_file(recovery_fd, recovery_token, data, mode)
                    os.fsync(recovery_fd)
                    # Re-read after durable staging. RENAME_EXCHANGE captures whichever
                    # inode is actually present, so a later edit can be validated and
                    # rolled back without discarding either version.
                    latest = self._read_leaf(parent_fd, leaf)
                    if (latest is None or latest[1] != plan.target_identity
                            or _sha(latest[0]) != plan.current_digest):
                        raise IntegrationRefused("Integration target changed immediately before atomic exchange")
                    _renameat2(parent_fd, leaf, recovery_fd, recovery_token, _RENAME_EXCHANGE)
                    os.fsync(parent_fd)
                    os.fsync(recovery_fd)
                    try:
                        displaced, displaced_identity = self._read_recovery_file(recovery_fd, recovery_token)
                        installed, installed_identity, _installed_mode = self._read_leaf(parent_fd, leaf)
                        if (displaced_identity == plan.target_identity and _sha(displaced) == plan.current_digest
                                and installed is not None and _sha(installed) == _sha(data)
                                and installed_identity[:2] == stage_identity[:2]):
                            return
                    except IntegrationRefused:
                        pass
                    try:
                        _renameat2(recovery_fd, recovery_token, parent_fd, leaf, _RENAME_EXCHANGE)
                        os.fsync(parent_fd)
                        os.fsync(recovery_fd)
                    except OSError as rollback_error:
                        raise IntegrationRefused(
                            "Atomic update outcome is uncertain; displaced and current files remain recoverable"
                        ) from rollback_error
                    raise IntegrationRefused("A concurrent config change was restored; staged data remains in recovery")
                except OSError as exc:
                    raise IntegrationRefused("Atomic config exchange failed; recovery data was retained") from exc
                finally:
                    os.close(recovery_fd)
                os.fsync(parent_fd)
                return

            if recovery_token is None:
                raise IntegrationRefused("New config creation requires a recovery token")
            recovery_fd = self._open_recovery_dir(parent_fd, create=True)
            try:
                stage_identity = self._write_recovery_file(recovery_fd, recovery_token, data, mode)
                os.fsync(recovery_fd)
                latest = self._read_leaf(parent_fd, leaf)
                if latest is not None:
                    raise IntegrationRefused("Integration target appeared immediately before no-replace create")
                _renameat2(recovery_fd, recovery_token, parent_fd, leaf, _RENAME_NOREPLACE)
                os.fsync(parent_fd)
                os.fsync(recovery_fd)
                installed = self._read_leaf(parent_fd, leaf)
                if (installed is None or installed[1][:2] != stage_identity[:2]
                        or _sha(installed[0]) != _sha(data)):
                    raise IntegrationRefused("New config was created but changed during verification")
            except OSError as exc:
                if exc.errno == errno.EEXIST:
                    raise IntegrationRefused("A concurrent config file appeared; no-replace create refused it") from exc
                raise IntegrationRefused("Atomic config create failed") from exc
            finally:
                os.close(recovery_fd)
        finally:
            os.close(parent_fd)

    def apply(self, plan: IntegrationPreview) -> IntegrationResult:
        self._compare_plan(plan)
        if plan.noop:
            return IntegrationResult(plan.kind, False, plan.enable, False,
                                     plan.current_digest)
        with self._state_lock():
            self._compare_plan(plan)
            kind = plan.kind
            state = self._read_state(kind)
            before, identity, mode, parents = self._snapshot(kind)
            preflight_fd = self._open_home()
            try:
                self._preflight_renameat2(preflight_fd)
            finally:
                os.close(preflight_fd)
            current_for_reserve = (before, identity, mode, parents)
            parent_fd, _actual = self._open_parent(kind, create=True, expected=plan.parent_identity)
            if parent_fd is None:
                raise IntegrationRefused("Integration target parent could not be created")
            try:
                recovery_fd = self._open_recovery_dir(parent_fd, create=True)
                try:
                    held_tokens = self._reconcile_recovery_tokens(recovery_fd, state)
                    content_size = max(len(plan.proposed_bytes or b""),
                                       len(current_for_reserve[0]) if current_for_reserve[0] is not None else 0)
                    token = self._new_recovery_token(recovery_fd, content_size)
                finally:
                    os.close(recovery_fd)
            finally:
                os.close(parent_fd)

            will_retain_token = (not plan.enable) or plan.target_existed
            if len(held_tokens) + int(will_retain_token) > _RECOVERY_LIMIT:
                raise IntegrationRefused("Integration recovery storage is full")
            if plan.enable:
                current_before, _current_identity, mode_now, current_parents = self._snapshot(kind)
                current_digest = _sha(current_before) if current_before is not None else None
                if (state is not None and not (self._matches_preimage(state, current_before)
                        or state["phase"] == "restoring" and current_digest == state["after_digest"])):
                    raise IntegrationRefused("An integration recovery record already exists")
                if ((_sha(before) if before is not None else None) != plan.current_digest
                        or identity != plan.target_identity or parents != plan.parent_identity):
                    raise IntegrationRefused("Integration target changed before update")
                if len(held_tokens) > _RECOVERY_LIMIT:
                    raise IntegrationRefused("Integration recovery storage is full")
                original = before or b""
                state_value = {
                    "schema": _STATE_SCHEMA,
                    "kind": kind,
                    "phase": "pending",
                    "had_file": before is not None,
                    "before_b64": base64.b64encode(original).decode("ascii"),
                    "before_digest": _sha(original),
                    "before_mode": mode if before is not None else 0,
                    "after_digest": plan.proposed_digest,
                    "held_tokens": held_tokens,
                    "pending_token": token,
                }
                self._write_state(kind, state_value)
                try:
                    self._atomic_target_write(kind, plan, plan.proposed_bytes,
                                              mode=mode if before is not None else 0o600,
                                              recovery_token=token)
                    after, _after_identity, _after_mode, _after_parents = self._snapshot(kind)
                    if after is None or _sha(after) != plan.proposed_digest:
                        raise IntegrationRefused("Integration write could not be verified")
                    if plan.target_existed and token is not None:
                        state_value["held_tokens"].append(token)
                    state_value["pending_token"] = None
                    state_value["phase"] = "applied"
                    self._write_state(kind, state_value)
                except Exception:
                    # A pending record is deliberately retained: after a crash or
                    # verification error it is the only safe recovery boundary.
                    raise
                return IntegrationResult(kind, True, True, True, plan.proposed_digest)

            if state is None or plan.proposed_digest is None and state["had_file"]:
                raise IntegrationRefused("No valid recovery record is available")
            before, identity, _mode, parents = self._snapshot(kind)
            if (before is None or identity != plan.target_identity or parents != plan.parent_identity
                    or _sha(before) != state["after_digest"] or plan.current_digest != state["after_digest"]):
                raise IntegrationRefused("Integration target changed before restore")
            restored = base64.b64decode(state["before_b64"], validate=True) if state["had_file"] else None
            state_value = dict(state)
            state_value["held_tokens"] = held_tokens
            state_value["phase"] = "restoring"
            state_value["pending_token"] = token
            self._write_state(kind, state_value)
            self._atomic_target_write(kind, plan, restored, mode=state["before_mode"],
                                      recovery_token=token)
            final, _final_identity, _final_mode, _final_parents = self._snapshot(kind)
            if state["had_file"]:
                if final is None or _sha(final) != state["before_digest"]:
                    raise IntegrationRefused("Restored file could not be verified")
            elif final is not None:
                raise IntegrationRefused("New integration file could not be removed")
            if token is not None:
                state_value["held_tokens"].append(token)
            state_value["pending_token"] = None
            state_value["phase"] = "restored"
            self._write_state(kind, state_value)
            return IntegrationResult(kind, True, False, False,
                                     _sha(final) if final is not None else None)

    def status(self) -> tuple[IntegrationStatus, ...]:
        rows = []
        for kind in _KINDS:
            data, _identity_value, _mode, _parents = self._snapshot(kind)
            state = self._read_state(kind)
            digest = _sha(data) if data is not None else None
            if state is None:
                try:
                    if kind == "bash":
                        installed = data is not None and (
                            _BASH_HOOK in data or _has_profiled_bash_hook(data)
                        )
                    else:
                        position = self._charset_position(data or b"")
                        installed = data is not None and data.find(_GTK_IMPORT) == position
                except IntegrationRefused:
                    installed = False
                rows.append(IntegrationStatus(kind, installed, False, False))
                continue
            if digest == state["after_digest"]:
                rows.append(IntegrationStatus(kind, True, True, False))
            elif self._matches_preimage(state, data):
                # Recovery may have stopped between writing the pending record
                # and replacing the user file. It is unchanged, not installed.
                rows.append(IntegrationStatus(kind, False, False, False))
            else:
                rows.append(IntegrationStatus(kind, False, False, True))
        return tuple(rows)
