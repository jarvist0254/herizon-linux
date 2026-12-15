#!/usr/bin/python3 -I
"""Refresh the passive installed-command inventory after dpkg transactions."""
from __future__ import annotations

try:
    import fcntl
except ImportError:  # Keep the source-test module importable on non-Linux hosts.
    fcntl = None
import os
from pathlib import Path
import re
import stat
import sys

# Isolated mode deliberately ignores PYTHONPATH and Python environment options.
sys.path.insert(0, "/opt/herizon")

from li.command_knowledge import CommandKnowledge


_INVENTORY_DIR = Path("/usr/share/herizon/command-knowledge")
_LOCK_PATH = Path("/run/herizon-command-knowledge.lock")
_INVENTORY_NAME = "command-inventory.json"
_TEMP_NAME = _INVENTORY_NAME + ".tmp"
_GENERATION_RE = re.compile(r"^[0-9a-f]{64}$")


class RefreshRefused(PermissionError):
    """The fixed refresh path or lock is unsafe, or another refresh is running."""


def _refuse(message: str) -> None:
    raise RefreshRefused(message)


def _safe_absolute(path: Path) -> Path:
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        _refuse("refresh paths must be normalized absolute paths")
    return path


def _check_directory(path: Path, owner_uid: int, *, ancestor: bool = False) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError:
        _refuse("refresh directory is unavailable")
    allowed_owners = {owner_uid, 0} if ancestor else {owner_uid}
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in allowed_owners
            or stat.S_IMODE(info.st_mode) & 0o022):
        _refuse("refresh directory ownership or mode is unsafe")
    return info


def _ensure_directory(path: Path, owner_uid: int, *, create: bool) -> None:
    path = _safe_absolute(path)
    cursor = Path(path.anchor)
    _check_directory(cursor, owner_uid, ancestor=True)
    for part in path.parts[1:]:
        cursor = cursor / part
        try:
            cursor.lstat()
        except FileNotFoundError:
            if not create:
                _refuse("refresh directory is missing")
            try:
                cursor.mkdir(mode=0o755)
                os.chmod(cursor, 0o755, follow_symlinks=False)
            except OSError:
                _refuse("refresh directory could not be created safely")
        except OSError:
            _refuse("refresh directory could not be inspected")
        _check_directory(cursor, owner_uid, ancestor=cursor != path)


def _validate_leaf(path: Path, owner_uid: int, *, mode_mask: int = 0o022) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        _refuse("refresh inventory file could not be inspected")
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & mode_mask):
        _refuse("refresh inventory file ownership, type or mode is unsafe")
    return info


def _prepare_temp_file(path: Path, owner_uid: int) -> None:
    info = _validate_leaf(path, owner_uid, mode_mask=0o077)
    if info is not None:
        if stat.S_IMODE(info.st_mode) != 0o600:
            _refuse("refresh temporary inventory mode is unsafe")
        return
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        _refuse("refresh temporary inventory could not be created safely")
    try:
        opened = os.fstat(fd)
        named = path.lstat()
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != owner_uid or opened.st_nlink != 1
                or stat.S_IMODE(opened.st_mode) != 0o600
                or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)):
            _refuse("refresh temporary inventory identity is unsafe")
    finally:
        os.close(fd)


def _acquire_lock(path: Path, owner_uid: int) -> int:
    if fcntl is None:
        _refuse("exclusive refresh locking is unavailable")
    path = _safe_absolute(path)
    _ensure_directory(path.parent, owner_uid, create=False)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        _refuse("command inventory refresh lock is unsafe or unavailable")
    try:
        info = os.fstat(fd)
        named = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
            _refuse("command inventory refresh lock ownership or mode is unsafe")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _refuse("command inventory refresh is already running")
        return fd
    except Exception:
        os.close(fd)
        raise


def _fsync_inventory(path: Path, inventory_dir: Path, owner_uid: int) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        info = os.fstat(fd)
        named = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o644
                or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
            _refuse("refreshed inventory identity or mode is unsafe")
        os.fsync(fd)
    finally:
        os.close(fd)
    dir_fd = os.open(inventory_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _refresh_inventory(*, system_root: Path, inventory_dir: Path, lock_path: Path,
                       owner_uid: int, builder_factory=CommandKnowledge) -> str:
    """Refresh a fixed inventory; parameters are internal test seams, not CLI inputs."""
    if os.name != "posix":
        _refuse("command inventory refresh requires Linux")
    root = Path(system_root).resolve(strict=True)
    if not root.is_dir():
        _refuse("inventory source root is unavailable")
    inventory_dir = _safe_absolute(inventory_dir)
    lock_fd = _acquire_lock(Path(lock_path), owner_uid)
    try:
        _ensure_directory(inventory_dir, owner_uid, create=True)
        inventory_path = inventory_dir / _INVENTORY_NAME
        temp_path = inventory_dir / _TEMP_NAME
        _validate_leaf(inventory_path, owner_uid)
        _prepare_temp_file(temp_path, owner_uid)
        try:
            builder = builder_factory(inventory_dir)
            generation = builder.build_inventory(system_root=root)
        except Exception:
            _refuse("passive command inventory build failed")
        if not isinstance(generation, str) or not _GENERATION_RE.fullmatch(generation):
            _refuse("passive command inventory returned an invalid generation")
        _ensure_directory(inventory_dir, owner_uid, create=False)
        _validate_leaf(inventory_path, owner_uid)
        if temp_path.exists() or temp_path.is_symlink():
            _refuse("passive command inventory left an unexpected temporary file")
        os.chmod(inventory_path, 0o644, follow_symlinks=False)
        os.chmod(inventory_dir, 0o755, follow_symlinks=False)
        _fsync_inventory(inventory_path, inventory_dir, owner_uid)
        return generation
    finally:
        os.close(lock_fd)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if os.geteuid() != 0:
        print("Herizon command knowledge refresh requires root.", file=sys.stderr)
        return 1
    if arguments:
        print("Herizon command knowledge refresh accepts no arguments.", file=sys.stderr)
        return 2
    try:
        generation = _refresh_inventory(
            system_root=Path("/"),
            inventory_dir=_INVENTORY_DIR,
            lock_path=_LOCK_PATH,
            owner_uid=0,
        )
    except Exception:
        print(
            "Herizon command knowledge refresh failed; command assistance may be unavailable until a later refresh.",
            file=sys.stderr,
        )
        return 1
    print(f"Herizon command knowledge refreshed ({generation}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
