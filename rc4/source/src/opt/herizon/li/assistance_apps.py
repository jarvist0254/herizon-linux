"""Fixed, identity-checked launchers for the supported Linux desktop apps."""
from __future__ import annotations

import ctypes
import ctypes.util
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import threading
import time
from typing import Callable, Sequence

from li.os_assistance_protocol import Receipt, TargetIdentity


_APP_REGISTRY = {
    "terminal": ("Terminal", "xfce4-terminal"),
    "file-manager": ("File Manager", "thunar"),
    "editor": ("Text Editor", "mousepad"),
    "packs": ("App Packs", "herizon-app_pack_ui"),
}
# Narrow fixed route for the Packs window. The package-owned launcher sets
# ``PYTHONPATH=/opt/herizon:/opt/herizon/python``, unsets PYTHONHOME /
# PYTHONUSERBASE / PYTHONSTARTUP / PYTHONINSPECT, changes to /opt/herizon,
# and execs only ``/usr/bin/python3 -P -s -m li.app_pack_ui`` with no
# caller-supplied module, path, or arguments. No generic python/shell route
# is registered; callers cannot choose a module or pass arguments.
# Window binding pins the canonical root-owned interpreter identity (resolved
# path plus stat identity), the exact hardened argv, the fixed owned working
# directory, the installed root-owned module file, the fixed PYTHONPATH, and
# the absence of redirection variables — never argv basename text.
_PACKS_MODULE_MARKER = b"li.app_pack_ui"
_PACKS_INTERPRETER_PARTS = ("usr", "bin", "python3")
_PACKS_FIXED_PYTHONPATH = "/opt/herizon:/opt/herizon/python"
_PACKS_ARGV_TAIL = ("-P", "-s", "-m", "li.app_pack_ui")
_PACKS_CWD_PARTS = ("opt", "herizon")
_PACKS_MODULE_PARTS = ("opt", "herizon", "li", "app_pack_ui.py")
# Loader and Python import-origin variables that must never reach a launched
# child. Each one redirects which code the dynamic loader or interpreter runs
# (LD_AUDIT, LD_PRELOAD, LD_LIBRARY_PATH, LD_ORIGIN_PATH), changes loader
# behaviour (LD_DEBUG, LD_DEBUG_OUTPUT), or swaps the interpreter's import
# origin (PYTHONHOME, PYTHONUSERBASE, PYTHONSTARTUP, PYTHONINSPECT,
# PYTHONPYCACHEPREFIX, _PYTHON_SYSCONFIGDATA_NAME). A wrapper script that
# unsets them later is not sufficient: the loader of the wrapper's own shell
# already honoured LD_* before the first script line ran. The launch boundary
# in ``_launch`` therefore scrubs them before systemd-run starts, and
# ``_process_matches_packs`` additionally refuses any candidate whose live
# environment still carries one. The fixed PYTHONPATH is required, not
# scrubbed; every other graphical/session variable (DISPLAY, WAYLAND_DISPLAY,
# XDG_RUNTIME_DIR, DBUS_SESSION_BUS_ADDRESS, ...) is preserved.
_PACKS_BANNED_ENV = (
    b"LD_AUDIT",
    b"LD_DEBUG",
    b"LD_DEBUG_OUTPUT",
    b"LD_LIBRARY_PATH",
    b"LD_ORIGIN_PATH",
    b"LD_PRELOAD",
    b"PYTHONHOME",
    b"PYTHONINSPECT",
    b"PYTHONPYCACHEPREFIX",
    b"PYTHONSTARTUP",
    b"PYTHONUSERBASE",
    b"_PYTHON_SYSCONFIGDATA_NAME",
)
_PACKS_BANNED_ENV_NAMES = frozenset(name.decode("ascii") for name in _PACKS_BANNED_ENV)
_MAX_EXECUTABLE_BYTES = 256 * 1024 * 1024
_MAX_WINDOWS = 128
_OBSERVATION_SECONDS = 3.0
_POLL_SECONDS = 0.1
_X11_ERROR_LOCK = threading.RLock()


class _XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


_XErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(_XErrorEvent))


def _make_x_error_handler(display_id: int, errors: list[tuple[int, int, int]], previous_handler_ref: list):
    @_XErrorHandler
    def handle(error_display, event_pointer):
        event = event_pointer.contents
        if error_display == display_id:
            errors.append((event.error_code, event.request_code, event.minor_code))
            return 0
        if previous_handler_ref[0]:
            return previous_handler_ref[0](error_display, event_pointer)
        return 0
    return handle


class AppUnavailable(PermissionError):
    """A requested fixed application is unknown or its installed image is unsafe."""


@dataclass(frozen=True)
class WindowObservation:
    window_id: str
    pid: int
    active: bool
    target_identity: TargetIdentity | None = None


@dataclass(frozen=True)
class _Executable:
    identity: TargetIdentity
    path: Path
    device: int
    inode: int
    size: int
    uid: int
    mtime_ns: int
    ctime_ns: int
    mode: int
    digest: str


@dataclass(frozen=True)
class _LaunchHandle:
    process: object
    scope_unit: str


@dataclass(frozen=True)
class _Interpreter:
    path: Path
    device: int
    inode: int
    size: int
    uid: int
    mtime_ns: int
    ctime_ns: int
    mode: int


class RegisteredApps:
    """Launch only fixed root-installed applications and receipt observed X11 windows.

    ``system_root`` and injected operations are test seams. A non-default system
    root is never executed by the default launcher; tests use an injected inert
    launcher so fixture executables cannot run.
    """

    def __init__(self, *, system_root: Path | None = None,
                 launcher: Callable[..., object] | None = None,
                 window_enumerator: Callable[[], Sequence[WindowObservation]] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 proc_root: Path | None = None):
        self._test_root = system_root is not None
        self._system_root = Path(system_root).resolve(strict=True) if system_root is not None else Path("/")
        if not self._system_root.is_absolute() or not self._system_root.is_dir():
            raise ValueError("System root must be an absolute directory")
        self._launcher = launcher
        self._window_enumerator = window_enumerator
        self._clock = clock
        self._sleep = sleep
        self._proc_root = Path(proc_root) if proc_root is not None else Path("/proc")

    def snapshot(self, app_id: str) -> TargetIdentity:
        return self._inspect(app_id).identity

    def open(self, app_id: str, expected: TargetIdentity, *, document_fd: int | None = None) -> Receipt:
        display_name, _binary = self._app(app_id)
        if not isinstance(expected, TargetIdentity) or expected.kind != "application" or expected.stable_id != app_id:
            raise AppUnavailable("Expected application identity is invalid")
        before: dict[str, object] = {"identity_digest": expected.identity_digest, "window_ids": []}

        try:
            executable = self._inspect(app_id)
        except AppUnavailable:
            return self._receipt(expected, before, {"launch": "unavailable"}, "failed", "registered_application_unavailable")
        if executable.identity != expected:
            return self._receipt(expected, before, {"identity_digest": executable.identity.identity_digest},
                                 "failed", "registered_application_changed")
        if document_fd is not None:
            if app_id != "editor":
                return self._receipt(expected, before, {"launch": "not_started"}, "failed", "document_descriptor_not_supported")
            if not self._valid_document_fd(document_fd):
                return self._receipt(expected, before, {"launch": "not_started"}, "failed", "document_descriptor_unreadable")

        try:
            initial_windows = self._enumerate(app_id, executable)
        except Exception:
            return self._receipt(expected, before, {"launch": "not_started"}, "uncertain", "window_observer_unavailable")
        if len(initial_windows) > _MAX_WINDOWS:
            return self._receipt(expected, before, {"launch": "not_started"}, "uncertain", "window_limit")
        before_ids = {window.window_id for window in initial_windows}
        before_by_id = {window.window_id: window for window in initial_windows}
        before_active = next((window.window_id for window in initial_windows if window.active), None)
        before = {
            "identity_digest": expected.identity_digest,
            "window_ids": sorted(before_ids),
            "active_window_id": before_active or "",
        }

        if self._test_root and self._launcher is None:
            return self._receipt(expected, before, {"launch": "test_root_not_executable"}, "failed", "test_root_launch_refused")
        try:
            launch_identity = self._inspect(app_id)
        except AppUnavailable:
            return self._receipt(expected, before, {"launch": "not_started"}, "failed",
                                 "registered_application_changed_before_launch")
        if launch_identity.identity != expected:
            return self._receipt(expected, before, {"launch": "not_started"}, "failed",
                                 "registered_application_changed_before_launch")
        argv = [str(executable.path)]
        pass_fds: tuple[int, ...] = ()
        if document_fd is not None:
            # The trusted Mousepad instance must inherit the sealed snapshot.
            # An existing D-Bus server cannot resolve this caller's self/fd.
            argv.append("--disable-server")
            argv.append(f"/proc/self/fd/{document_fd}")
            pass_fds = (document_fd,)
        try:
            process = self._launch(app_id, argv, pass_fds)
        except OSError:
            return self._receipt(expected, before, {"launch": "failed"}, "failed", "process_start_failed")

        deadline = self._clock() + _OBSERVATION_SECONDS
        while True:
            try:
                current_windows = self._enumerate(app_id, executable)
            except Exception:
                return self._receipt(expected, before,
                                     {"launch": "started", "scope_unit": process.scope_unit},
                                     "uncertain", "window_observer_unavailable")
            if len(current_windows) > _MAX_WINDOWS:
                return self._receipt(expected, before,
                                     {"launch": "started", "scope_unit": process.scope_unit},
                                     "uncertain", "window_limit")
            matching = [window for window in current_windows if window.target_identity == expected]
            new_matching = [window for window in matching if window.window_id not in before_ids]
            activated_prior = [
                window for window in matching
                if window.window_id in before_by_id
                and not before_by_id[window.window_id].active
                and window.active
                and window.window_id != before_active
            ]
            candidates = new_matching if new_matching else activated_prior
            if len(candidates) > 1:
                return self._receipt(expected, before,
                                     {"launch": "started", "scope_unit": process.scope_unit},
                                     "uncertain", "ambiguous_matching_windows")
            if len(candidates) == 1:
                chosen = candidates[0]
                try:
                    current_executable = self._inspect(app_id)
                except AppUnavailable:
                    return self._receipt(expected, before,
                                         {"launch": "started", "scope_unit": process.scope_unit}, "uncertain",
                                         "registered_application_changed_during_launch")
                process_unverified = self._window_process_unverified(chosen.pid, executable)
                if current_executable.identity != expected or process_unverified:
                    return self._receipt(expected, before,
                                         {"launch": "started", "scope_unit": process.scope_unit}, "uncertain",
                                         "window_executable_identity_unverified")
                after = {
                    "identity_digest": expected.identity_digest,
                    "window_id": chosen.window_id,
                    "pid": chosen.pid,
                    "executable_identity": expected.identity_digest,
                    "activation": "new_window" if chosen.window_id not in before_ids else "existing_window_became_active",
                    "scope_unit": process.scope_unit,
                }
                return self._receipt(expected, before, after, "observed", None)
            returncode = self._returncode(process)
            if returncode is not None and returncode != 0:
                return self._receipt(expected, before,
                                     {"launch": "exited", "returncode": returncode,
                                      "scope_unit": process.scope_unit},
                                     "failed", "process_exited_before_window")
            now = self._clock()
            if now >= deadline:
                return self._receipt(expected, before,
                                     {"launch": "started", "scope_unit": process.scope_unit},
                                     "uncertain", "window_not_observed")
            self._sleep(min(_POLL_SECONDS, deadline - now))

    def _app(self, app_id: str) -> tuple[str, str]:
        if type(app_id) is not str or app_id not in _APP_REGISTRY:
            raise AppUnavailable("Application is not registered")
        return _APP_REGISTRY[app_id]

    def _inspect(self, app_id: str) -> _Executable:
        display_name, binary = self._app(app_id)
        if os.name != "posix":
            raise AppUnavailable("Registered Linux applications are unavailable on this platform")
        expected_uid = os.geteuid() if self._test_root else 0
        root = self._system_root
        if app_id == "packs":
            binary_dir = (root / "usr" / "local" / "bin").resolve(strict=True)
        else:
            binary_dir = (root / "usr" / "bin").resolve(strict=True)
        try:
            binary_dir.relative_to(root)
            if app_id == "packs":
                candidate = root / "usr" / "local" / "bin" / binary
            else:
                candidate = root / "usr" / "bin" / binary
            candidate_lstat = candidate.lstat()
            path = candidate.resolve(strict=True)
            path.relative_to(binary_dir)
        except (OSError, ValueError):
            raise AppUnavailable("Registered executable is missing or outside the system bin directory") from None
        self._verify_directory_chain(binary_dir, root, expected_uid)
        if stat.S_ISLNK(candidate_lstat.st_mode):
            if candidate_lstat.st_uid != expected_uid:
                raise AppUnavailable("Registered executable link ownership is unsafe")
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            raise AppUnavailable("Registered executable cannot be opened safely") from None
        try:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != expected_uid
                    or before.st_mode & 0o022 or not before.st_mode & 0o111
                    or before.st_size <= 0 or before.st_size > _MAX_EXECUTABLE_BYTES):
                raise AppUnavailable("Registered executable type, owner, mode or size is unsafe")
            digest_builder = hashlib.sha256()
            remaining = before.st_size
            packs_marker_seen = app_id != "packs"
            while remaining:
                block = os.read(fd, min(1024 * 1024, remaining))
                if not block:
                    raise AppUnavailable("Registered executable changed while being measured")
                digest_builder.update(block)
                if not packs_marker_seen and _PACKS_MODULE_MARKER in block:
                    packs_marker_seen = True
                remaining -= len(block)
            if not packs_marker_seen:
                raise AppUnavailable("Registered Packs launcher does not expose the fixed app-pack window")
            after = os.fstat(fd)
            if _stat_identity(before) != _stat_identity(after):
                raise AppUnavailable("Registered executable changed while being measured")
        finally:
            os.close(fd)
        digest = digest_builder.hexdigest()
        identity_bytes = json.dumps({
            "app_id": app_id,
            "path": str(path),
            "device": before.st_dev,
            "inode": before.st_ino,
            "size": before.st_size,
            "mtime_ns": before.st_mtime_ns,
            "mode": stat.S_IMODE(before.st_mode),
            "uid": before.st_uid,
            "sha256": digest,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        identity = TargetIdentity("application", app_id, display_name, hashlib.sha256(identity_bytes).hexdigest())
        return _Executable(identity, path, before.st_dev, before.st_ino, before.st_size,
                           before.st_uid, before.st_mtime_ns, before.st_ctime_ns,
                           stat.S_IMODE(before.st_mode), digest)

    def _packs_interpreter(self) -> _Interpreter:
        """Resolve the canonical root-owned interpreter for the Packs module.

        Follows the fixed ``usr/bin/python3`` link beneath the system root
        (production: the alternatives target such as ``python3.13``) and pins
        its stat identity, so a live process is compared against the real
        interpreter file rather than argv basename text.
        """
        if os.name != "posix":
            raise AppUnavailable("Registered Linux applications are unavailable on this platform")
        expected_uid = os.geteuid() if self._test_root else 0
        root = self._system_root
        binary_dir = (root / "usr" / "bin").resolve(strict=True)
        try:
            binary_dir.relative_to(root)
            candidate = root.joinpath(*_PACKS_INTERPRETER_PARTS)
            candidate_lstat = candidate.lstat()
            path = candidate.resolve(strict=True)
            path.relative_to(binary_dir)
        except (OSError, ValueError):
            raise AppUnavailable("Registered interpreter is missing or outside the system bin directory") from None
        self._verify_directory_chain(binary_dir, root, expected_uid)
        if stat.S_ISLNK(candidate_lstat.st_mode) and candidate_lstat.st_uid != expected_uid:
            raise AppUnavailable("Registered interpreter link ownership is unsafe")
        try:
            info = path.stat()
        except OSError:
            raise AppUnavailable("Registered interpreter cannot be inspected safely") from None
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid
                or stat.S_IMODE(info.st_mode) & 0o022 or not stat.S_IMODE(info.st_mode) & 0o111
                or info.st_size <= 0):
            raise AppUnavailable("Registered interpreter type, owner, mode or size is unsafe")
        return _Interpreter(path, info.st_dev, info.st_ino, info.st_size, info.st_uid,
                            info.st_mtime_ns, info.st_ctime_ns, stat.S_IMODE(info.st_mode))

    @staticmethod
    def _verify_directory_chain(binary_dir: Path, root: Path, expected_uid: int) -> None:
        cursor = binary_dir
        directories = []
        while True:
            directories.append(cursor)
            if cursor == root:
                break
            if root not in cursor.parents:
                raise AppUnavailable("Registered executable directory escaped the system root")
            cursor = cursor.parent
        for directory in directories:
            info = directory.stat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid
                    or stat.S_IMODE(info.st_mode) & 0o022):
                raise AppUnavailable("Registered executable directory ownership or mode is unsafe")

    def _enumerate(self, app_id: str, executable: _Executable) -> list[WindowObservation]:
        if self._window_enumerator is not None:
            windows = list(self._window_enumerator())
            if any(not isinstance(window, WindowObservation) or type(window.pid) is not int
                   or type(window.window_id) is not str or type(window.active) is not bool for window in windows):
                raise OSError("X11 window observer returned invalid data")
            return windows
        raw = _enumerate_x11_windows()
        interpreter = None
        if executable.identity.stable_id == "packs":
            try:
                interpreter = self._packs_interpreter()
            except AppUnavailable:
                interpreter = None
        process_cache: dict[int, bool] = {}
        return [self._bind_window(window, executable, process_cache, interpreter) for window in raw]

    def _window_process_unverified(self, pid: int, executable: _Executable) -> bool:
        """Re-verify the chosen window's process through the same matcher.

        The Packs launcher execs the interpreter, so its final check must use
        the interpreter-identity matcher rather than the generic executable
        matcher; otherwise a real Packs window could never verify.
        """
        if self._window_enumerator is not None:
            return False
        if executable.identity.stable_id == "packs":
            try:
                interpreter = self._packs_interpreter()
            except AppUnavailable:
                return True
            return not _process_matches_packs(pid, interpreter, proc_root=self._proc_root,
                                                      system_root=self._system_root)
        return not _process_matches(pid, executable)

    def _bind_window(self, window: WindowObservation, executable: _Executable,
                     process_cache: dict[int, bool], interpreter: _Interpreter | None = None) -> WindowObservation:
        if window.target_identity is not None:
            return window
        matches = process_cache.get(window.pid)
        if matches is None:
            if executable.identity.stable_id == "packs":
                matches = (interpreter is not None
                           and _process_matches_packs(window.pid, interpreter,
                                                      proc_root=self._proc_root,
                                                      system_root=self._system_root))
            else:
                matches = _process_matches(window.pid, executable)
            process_cache[window.pid] = matches
        if matches:
            return WindowObservation(window.window_id, window.pid, window.active, executable.identity)
        return window

    def _launch(self, app_id: str, argv: list[str], pass_fds: tuple[int, ...]):
        unit_name = f"herizon-app-{secrets.token_hex(16)}.scope"
        scope_argv = ["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect",
                      f"--unit={unit_name}", "--", *argv]
        # Earliest controlled launch boundary: the scope child inherits this
        # exact environment, so strip loader/import-origin variables before
        # systemd-run starts. No shell wrapper between here and the child can
        # undo the effects they had on the loader of already-started code.
        env = _scrubbed_launch_environment(app_id)
        if self._launcher is None and self._test_root:
            raise OSError("Test root cannot run fixture executables")
        home_fd = None
        options = dict(env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, close_fds=True, pass_fds=pass_fds,
                       start_new_session=True)
        try:
            if app_id == "editor":
                home_fd, home = _editor_home_directory()
                # The service may start in /opt/herizon. Set the child's cwd and
                # HOME from the account database, never from that environment.
                options["cwd"] = home
                env["HOME"] = home
            if self._launcher is not None:
                process = self._launcher(scope_argv, **options)
            else:
                _verify_systemd_run()
                process = subprocess.Popen(scope_argv, shell=False, **options)
            return _LaunchHandle(process, unit_name)
        finally:
            if home_fd is not None:
                os.close(home_fd)

    @staticmethod
    def _valid_document_fd(fd: int) -> bool:
        if type(fd) is not int or fd < 0 or os.name != "posix":
            return False
        try:
            info = os.fstat(fd)
            flags = __import__("fcntl").fcntl(fd, __import__("fcntl").F_GETFL)
            if not stat.S_ISREG(info.st_mode) or flags & os.O_ACCMODE == os.O_WRONLY:
                return False
            os.pread(fd, 0, 0)
            return True
        except OSError:
            return False

    @staticmethod
    def _returncode(process: object) -> int | None:
        try:
            value = process.process.poll() if isinstance(process, _LaunchHandle) else process.poll()
        except Exception:
            return None
        return value if type(value) is int else None

    @staticmethod
    def _receipt(expected: TargetIdentity, before: dict[str, object], after: dict[str, object],
                 state: str, reason: str | None) -> Receipt:
        uncertainty = (reason,) if reason else ()
        return Receipt("apps.open", expected, before, after, state, uncertainty, ())


def _stat_identity(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_uid, stat.S_IMODE(info.st_mode))


def _editor_home_directory() -> tuple[int, str]:
    """Open the current account's safe home without trusting HOME or symlinks.

    Root-owned, non-writable ancestors prevent the unprivileged user from
    replacing the checked path before the child enters it. Keep the final
    directory descriptor open until the launcher has consumed ``cwd``.
    """
    fd = None
    try:
        if os.name != "posix" or not all(hasattr(os, name) for name in
                                          ("O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC")):
            raise OSError("Account home verification unavailable")
        uid = os.getuid()
        if uid <= 0 or os.geteuid() != uid:
            raise OSError("A signed-in user is required")
        import pwd
        account = pwd.getpwuid(uid)
        home = account.pw_dir
        if (account.pw_uid != uid or not isinstance(home, str) or not home.startswith("/")
                or home.startswith("//") or "\x00" in home):
            raise OSError("Invalid account home")
        parts = home.split("/")[1:]
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise OSError("Invalid account home")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open("/", flags)
        root = os.fstat(fd)
        if not stat.S_ISDIR(root.st_mode) or root.st_uid != 0 or root.st_mode & 0o022:
            raise OSError("Unsafe account home ancestor")
        for index, part in enumerate(parts):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            final = index == len(parts) - 1
            expected_uid = uid if final else 0
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid or info.st_mode & 0o022
                    or (final and info.st_mode & 0o700 != 0o700)):
                raise OSError("Unsafe account home")
        if not os.access(".", os.R_OK | os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True):
            raise OSError("Account home is unavailable")
        return fd, home
    except (OSError, ValueError, TypeError, KeyError, ImportError, NotImplementedError):
        if fd is not None:
            os.close(fd)
        raise OSError("Account home is unavailable") from None


def _packs_origin_paths(system_root: Path) -> tuple[Path, Path]:
    """Fixed working directory and module file for the Packs window."""
    root = Path(system_root)
    return root.joinpath(*_PACKS_CWD_PARTS), root.joinpath(*_PACKS_MODULE_PARTS)


def _packs_environment_is_fixed(environ_raw: bytes, *,
                                banned: Sequence[bytes] | None = None) -> bool:
    """Pure environment rule for the fixed Packs route over raw ``environ`` bytes.

    Takes the NUL-delimited bytes exactly as ``/proc/<pid>/environ`` yields
    them and performs no filesystem, ``/proc``, or ``os.name`` dependent work,
    so ``_process_matches_packs`` and a host-side qualification harness decide
    from one authority instead of two. The candidate is accepted only when the
    fixed ``PYTHONPATH`` is present with the exact installed value and no
    loader/import-origin name appears anywhere in the block; a missing
    ``PYTHONPATH`` is refused because the fixed import cannot have happened.

    ``banned`` lets a harness replay a historical name set against this same
    live logic. It defaults to the module-level ``_PACKS_BANNED_ENV`` looked up
    per call, so the production path is unchanged.
    """
    if not isinstance(environ_raw, bytes):
        return False
    if banned is None:
        banned = _PACKS_BANNED_ENV
    seen_pythonpath = False
    for item in environ_raw.split(b"\0"):
        name, separator, value = item.partition(b"=")
        if not separator:
            continue
        if name in banned:
            return False
        if name == b"PYTHONPATH":
            seen_pythonpath = True
            if value != _PACKS_FIXED_PYTHONPATH.encode("ascii"):
                return False
    return seen_pythonpath


def _scrubbed_launch_environment(app_id: str, source: dict[str, str] | None = None) -> dict[str, str]:
    """Environment handed to the registered launch, minus loader/import redirects.

    ``source`` defaults to the current process environment. Loader and Python
    import-origin variables (``LD_AUDIT``, ``LD_LIBRARY_PATH``,
    ``LD_PRELOAD``, ``PYTHONHOME``, ...) are removed for every registered app,
    because the scope child launched through systemd-run inherits this exact
    environment and the dynamic linker honours those variables before any
    wrapper script could unset them. The Packs child additionally receives the
    fixed ``PYTHONPATH``, which ``_process_matches_packs`` later enforces on
    the live process. Graphical/session variables such as ``DISPLAY``,
    ``WAYLAND_DISPLAY``, ``XDG_RUNTIME_DIR`` and
    ``DBUS_SESSION_BUS_ADDRESS`` are preserved so the launched window can
    reach the X server.
    """
    env = dict(os.environ if source is None else source)
    for name in _PACKS_BANNED_ENV_NAMES:
        env.pop(name, None)
    if app_id == "packs":
        env["PYTHONPATH"] = _PACKS_FIXED_PYTHONPATH
    return env


def _process_matches_packs(pid: int, interpreter: _Interpreter, *,
                           proc_root: Path = Path("/proc"),
                           expected_uid: int | None = None,
                           system_root: Path = Path("/")) -> bool:
    """Bind a Packs window to the fixed origin running the fixed module.

    The launcher script execs the interpreter, so ``/proc`` exe is Python
    rather than the script. Identity binds the launcher digest at launch time
    plus, here: the canonical root-owned interpreter identity (resolved path
    plus stat identity); the exact hardened argv (``-P -s -m li.app_pack_ui``,
    so neither the working directory nor the user site enters the import
    path); the fixed owned working directory (a user-writable directory
    shadowing ``li/`` can no longer qualify); the installed root-owned module
    file; and the live environment rule in ``_packs_environment_is_fixed`` —
    the exact fixed ``PYTHONPATH`` plus no name from ``_PACKS_BANNED_ENV``.
    Argv text is never used for identity, only the kernel exe plus the exact
    hardened argv.
    """
    if type(pid) is not int or pid <= 0 or os.name != "posix":
        return False
    if not isinstance(interpreter, _Interpreter):
        return False
    uid = os.geteuid() if expected_uid is None else expected_uid
    proc_dir = proc_root / str(pid)
    try:
        process_info = proc_dir.stat()
        if not stat.S_ISDIR(process_info.st_mode) or process_info.st_uid != uid:
            return False
        with (proc_dir / "status").open("rb") as status_file:
            status = status_file.read(8192)
        uid_line = next((line for line in status.splitlines() if line.startswith(b"Uid:")), None)
        if uid_line is None:
            return False
        uid_values = uid_line.split()[1:]
        if len(uid_values) != 4 or any(value != str(uid).encode("ascii") for value in uid_values):
            return False
        with (proc_dir / "cmdline").open("rb") as cmdline_file:
            raw = cmdline_file.read(4096)
        if len(raw) >= 4096 or not raw:
            return False
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return False
        parts = text.split("\0")
        if parts and parts[-1] == "":
            parts.pop()
        if len(parts) != 1 + len(_PACKS_ARGV_TAIL) or not parts[0]:
            return False
        if tuple(parts[1:]) != _PACKS_ARGV_TAIL:
            return False
        with (proc_dir / "environ").open("rb") as environ_file:
            environ_raw = environ_file.read(65536)
        if len(environ_raw) >= 65536:
            return False
        if not _packs_environment_is_fixed(environ_raw):
            return False
        fixed_cwd, module_file = _packs_origin_paths(system_root)
        try:
            cwd_target = Path(os.readlink(proc_dir / "cwd"))
        except OSError:
            return False
        if cwd_target.name.endswith(" (deleted)"):
            return False
        # Installation ownership is intentionally distinct from the desktop
        # process owner: production runs the window as UID 1000 while the
        # installed tree is root-owned. The expected installation owner is
        # carried by the canonical interpreter identity (root in production,
        # the fixture owner under the test seam).
        install_uid = interpreter.uid
        try:
            cwd_path = cwd_target.resolve(strict=True)
            expected_cwd = fixed_cwd.resolve(strict=True)
        except OSError:
            return False
        if cwd_path != expected_cwd:
            return False
        try:
            cwd_info = cwd_path.stat()
        except OSError:
            return False
        if (not stat.S_ISDIR(cwd_info.st_mode) or cwd_info.st_uid != install_uid
                or stat.S_IMODE(cwd_info.st_mode) & 0o022):
            return False
        try:
            module_lstat = module_file.lstat()
        except OSError:
            return False
        if (not stat.S_ISREG(module_lstat.st_mode) or stat.S_ISLNK(module_lstat.st_mode)
                or module_lstat.st_uid != install_uid or stat.S_IMODE(module_lstat.st_mode) & 0o022
                or module_lstat.st_size <= 0):
            return False
        # Every module-parent directory up to the fixed root must itself be
        # safe: a user-writable or foreign-owned ancestor would let the
        # module file be swapped beneath this check. The resolved module must
        # live beneath the fixed root, and each resolved ancestor up to and
        # including that root must be an install-owned directory with no
        # group/other write permission.
        try:
            module_resolved = module_file.resolve(strict=True)
        except OSError:
            return False
        try:
            module_resolved.relative_to(expected_cwd)
        except ValueError:
            return False
        ancestor = module_resolved.parent
        while True:
            try:
                ancestor_info = ancestor.stat()
            except OSError:
                return False
            if (not stat.S_ISDIR(ancestor_info.st_mode)
                    or ancestor_info.st_uid != install_uid
                    or stat.S_IMODE(ancestor_info.st_mode) & 0o022):
                return False
            if ancestor == expected_cwd:
                break
            parent = ancestor.parent
            if parent == ancestor:
                return False
            ancestor = parent
        link = os.readlink(proc_dir / "exe")
        if link.endswith(" (deleted)"):
            return False
        try:
            exe_path = Path(link).resolve(strict=True)
        except OSError:
            return False
        if exe_path != interpreter.path:
            return False
        try:
            info = exe_path.stat()
        except OSError:
            return False
        if (info.st_dev, info.st_ino, info.st_size, info.st_uid,
                info.st_mtime_ns, info.st_ctime_ns, stat.S_IMODE(info.st_mode)) != (
                interpreter.device, interpreter.inode, interpreter.size, interpreter.uid,
                interpreter.mtime_ns, interpreter.ctime_ns, interpreter.mode):
            return False
    except OSError:
        return False
    return True


def _process_matches(pid: int, executable: _Executable, *, proc_root: Path = Path("/proc"),
                     expected_uid: int | None = None) -> bool:
    if type(pid) is not int or pid <= 0 or os.name != "posix":
        return False
    uid = os.geteuid() if expected_uid is None else expected_uid
    proc_dir = proc_root / str(pid)
    proc_exe = proc_dir / "exe"
    try:
        process_info = proc_dir.stat()
        if not stat.S_ISDIR(process_info.st_mode) or process_info.st_uid != uid:
            return False
        with (proc_dir / "status").open("rb") as status_file:
            status = status_file.read(8192)
        uid_line = next((line for line in status.splitlines() if line.startswith(b"Uid:")), None)
        if uid_line is None:
            return False
        uid_values = uid_line.split()[1:]
        if len(uid_values) != 4 or any(value != str(uid).encode("ascii") for value in uid_values):
            return False
        link = os.readlink(proc_exe)
        if link.endswith(" (deleted)") or Path(link).resolve(strict=True) != executable.path:
            return False
        info = proc_exe.stat()
        if (info.st_dev, info.st_ino, info.st_size, info.st_uid,
                info.st_mtime_ns, info.st_ctime_ns, stat.S_IMODE(info.st_mode)) != (
                executable.device, executable.inode, executable.size, executable.uid,
                executable.mtime_ns, executable.ctime_ns, executable.mode):
            return False
    except OSError:
        return False
    return True


def _verify_systemd_run() -> None:
    """Fail closed unless the fixed scope launcher is a trusted system binary."""
    candidate = Path("/usr/bin/systemd-run")
    try:
        binary_dir = Path("/usr/bin").resolve(strict=True)
        path_info = candidate.lstat()
        path = candidate.resolve(strict=True)
        path.relative_to(binary_dir)
        RegisteredApps._verify_directory_chain(binary_dir, Path("/"), 0)
        info = path.stat()
    except (OSError, ValueError):
        raise OSError("systemd user-scope launcher is unavailable") from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or not info.st_mode & 0o111 or (stat.S_ISLNK(path_info.st_mode) and path_info.st_uid != 0)):
        raise OSError("systemd user-scope launcher is not trusted")


def _enumerate_x11_windows() -> list[WindowObservation]:
    if os.name != "posix":
        raise OSError("X11 observation is available on Linux only")
    library_name = ctypes.util.find_library("X11")
    if not library_name:
        raise OSError("X11 client library is unavailable")
    x11 = ctypes.CDLL(library_name)
    display_type = ctypes.c_void_p
    atom_type = ctypes.c_ulong
    window_type = ctypes.c_ulong
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = display_type
    x11.XCloseDisplay.argtypes = [display_type]
    x11.XDefaultRootWindow.argtypes = [display_type]
    x11.XDefaultRootWindow.restype = window_type
    x11.XInternAtom.argtypes = [display_type, ctypes.c_char_p, ctypes.c_int]
    x11.XInternAtom.restype = atom_type
    x11.XSetErrorHandler.argtypes = [_XErrorHandler]
    x11.XSetErrorHandler.restype = _XErrorHandler
    x11.XGetWindowProperty.argtypes = [display_type, window_type, atom_type, ctypes.c_long,
                                       ctypes.c_long, ctypes.c_int, atom_type,
                                       ctypes.POINTER(atom_type), ctypes.POINTER(ctypes.c_int),
                                       ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                       ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte))]
    x11.XGetWindowProperty.restype = ctypes.c_int
    x11.XFree.argtypes = [ctypes.c_void_p]
    display_name = os.environ.get("DISPLAY")
    if not display_name:
        raise OSError("X11 display is unavailable")
    display = x11.XOpenDisplay(os.fsencode(display_name))
    if not display:
        raise OSError("X11 display could not be opened")

    error_events: list[tuple[int, int, int]] = []

    def property_values(window_id: int, atom_name: str, *, maximum: int,
                        allow_trailing_none: bool = False) -> list[int]:
        item_limit = maximum + (1 if allow_trailing_none else 0)
        prop_atom = x11.XInternAtom(display, atom_name.encode("ascii"), 0)
        actual_type = atom_type()
        actual_format = ctypes.c_int()
        item_count = ctypes.c_ulong()
        bytes_after = ctypes.c_ulong()
        value = ctypes.POINTER(ctypes.c_ubyte)()
        # Request one sentinel beyond the permitted representation so an
        # oversized property is rejected without an unbounded read.
        status = x11.XGetWindowProperty(display, window_id, prop_atom, 0, item_limit + 1, 0, 0,
                                        ctypes.byref(actual_type), ctypes.byref(actual_format),
                                        ctypes.byref(item_count), ctypes.byref(bytes_after), ctypes.byref(value))
        try:
            if status != 0 or error_events:
                error_events.clear()
                raise OSError("X11 property could not be read")
            if item_count.value > item_limit or bytes_after.value or (item_count.value and actual_format.value != 32):
                raise OSError("X11 property exceeds its bound")
            if not item_count.value:
                return []
            values = ctypes.cast(value, ctypes.POINTER(ctypes.c_ulong * item_count.value)).contents
            result = [int(values[index]) for index in range(item_count.value)]
            if allow_trailing_none and len(result) == 2:
                if result[1] != 0:
                    raise OSError("X11 active window property has invalid None padding")
                return result[:1]
            return result
        finally:
            if value:
                x11.XFree(value)

    with _X11_ERROR_LOCK:
        previous_ref = [None]
        handler = _make_x_error_handler(int(display), error_events, previous_ref)
        previous_handler = x11.XSetErrorHandler(handler)
        previous_ref[0] = previous_handler
        try:
            root = int(x11.XDefaultRootWindow(display))
            clients = property_values(root, "_NET_CLIENT_LIST_STACKING", maximum=_MAX_WINDOWS)
            active_values = property_values(root, "_NET_ACTIVE_WINDOW", maximum=1,
                                            allow_trailing_none=True)
            active_id = active_values[0] if active_values else None
            windows = []
            for window_id in clients:
                pids = property_values(window_id, "_NET_WM_PID", maximum=1)
                if not pids or pids[0] <= 0:
                    continue
                windows.append(WindowObservation(hex(window_id), pids[0], window_id == active_id))
            if len(windows) > _MAX_WINDOWS:
                raise OSError("X11 window list exceeds its bound")
            return windows
        finally:
            x11.XCloseDisplay(display)
            x11.XSetErrorHandler(previous_handler)
