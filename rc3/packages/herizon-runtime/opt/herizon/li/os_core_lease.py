"""Private process-shared authorization lock for typed native OS effects.

Closing a held descriptor never calls LOCK_UN: an SCM_RIGHTS/dup recipient may
still be committing a journaled effect. Linux releases flock only when the last
reference to that open file description closes, including after a core crash.
No request-supplied bool, pathname grant or lock-file deletion substitutes for
the actual held descriptor.
"""
from __future__ import annotations

import fcntl
import math
import os
import stat
import time


class LeaseError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f'{code}: {message}')


def _uid(expected_uid):
    return os.geteuid() if expected_uid is None else expected_uid


def _check_file(fd, path, expected_uid):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != expected_uid or info.st_nlink != 1):
        raise LeaseError('lock_file_unsafe', 'lock must be private0600, single-link and owned by the service')
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    if flags & os.O_ACCMODE != os.O_RDWR or flags & getattr(os, 'O_PATH', 0):
        raise LeaseError('lock_file_unsafe', 'lock descriptor must be an ordinary read/write file')
    try:
        current = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise LeaseError('lock_identity_changed', 'lock path is absent or inaccessible') from exc
    if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
        raise LeaseError('lock_identity_changed', 'lock path no longer identifies the held file')
    return info


def _open_parent(path, expected_uid, *, create=False):
    if not isinstance(path, str) or not os.path.isabs(path) or '\x00' in path:
        raise LeaseError('invalid_lock_path', 'lock path must be absolute text')
    parent, name = os.path.split(path)
    if not name or name in ('.', '..'):
        raise LeaseError('invalid_lock_path', 'lock needs a regular file name')
    # Walk from a real root directory with O_NOFOLLOW at every component. Merely
    # checking the final component would still traverse an ancestor symlink.
    directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        components = [part for part in parent.split('/') if part]
        for index, component in enumerate(components):
            if component in ('.', '..'):
                raise LeaseError('invalid_lock_path', 'relative path components are forbidden')
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            try:
                child = os.open(component, flags, dir_fd=directory)
            except FileNotFoundError:
                if not create or index != len(components)-1:
                    raise
                try:
                    os.mkdir(component, 0o700, dir_fd=directory)
                except FileExistsError:
                    pass
                child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        info = os.fstat(directory)
        if info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) != 0o700:
            raise LeaseError('lock_directory_unsafe', 'lock directory must be private0700 and service-owned')
        return directory, name
    except BaseException:
        os.close(directory)
        raise


class HeldFileLease:
    """One owned reference to the actual locked open file description."""
    def __init__(self, fd, path, expected_uid):
        self._fd = fd
        self.path = path
        self.expected_uid = expected_uid

    @classmethod
    def from_fd(cls, fd: int, path: str, *, expected_uid=None):
        """Consume a received descriptor. Failure closes it, never leaks it."""
        try:
            directory, name = _open_parent(path, _uid(expected_uid))
            os.close(directory)
            _check_file(fd, path, _uid(expected_uid))
            # Same-description locking is idempotent. An unrelated unheld FD is
            # allowed only if it can genuinely acquire this lock right now.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.set_inheritable(fd, False)
            return cls(fd, path, _uid(expected_uid))
        except BaseException:
            os.close(fd)
            raise

    def fileno(self):
        if self._fd is None:
            raise LeaseError('lease_closed', 'authorization descriptor has been closed')
        return self._fd

    def duplicate_fd(self):
        if not self.held():
            raise LeaseError('lease_not_held', 'authorization file identity changed or lease closed')
        return os.dup(self.fileno())

    def held(self):
        if self._fd is None:
            return False
        try:
            directory, name = _open_parent(self.path, self.expected_uid)
            os.close(directory)
            _check_file(self._fd, self.path, self.expected_uid)
            return True
        except (OSError, LeaseError):
            return False

    def close(self):
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)

    def __enter__(self):
        if not self.held():
            raise LeaseError('lease_not_held', 'authorization descriptor is not valid')
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


class FileLease:
    def __init__(self, path: str, *, timeout=2.0, expected_uid=None, create_parent=False):
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 <= timeout <= 30):
            raise LeaseError('invalid_lock_timeout', 'lock wait must be a finite number between0 and30 seconds')
        self.path = path
        self.timeout = float(timeout)
        self.expected_uid = _uid(expected_uid)
        self.create_parent = create_parent

    def acquire(self):
        fd = None
        try:
            directory, name = _open_parent(self.path, self.expected_uid, create=self.create_parent)
            try:
                fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=directory)
            finally:
                os.close(directory)
            _check_file(fd, self.path, self.expected_uid)
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    _check_file(fd, self.path, self.expected_uid)
                    result = HeldFileLease(fd, self.path, self.expected_uid)
                    fd = None
                    return result
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise LeaseError('authorization_busy', 'another process still holds the authorization lease')
                    time.sleep(min(0.01, remaining))
        except OSError as exc:
            raise LeaseError('lock_unavailable', 'authorization file cannot be opened or locked safely') from exc
        finally:
            if fd is not None:
                os.close(fd)
