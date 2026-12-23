"""Inert handoffs confined to held state/project directory capabilities.

The caller must retain the prepared digest in its authorized task store and
provide it as expected_handoff_digest on import. A provider checksum alone is
not authority. This adapter never promotes a contribution to completed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

from li.task_contracts import AdapterResult, NOT_CHECKED, RouteDecision

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes
else:
    import fcntl

_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_ROUTES = {"qwen", "gemini", "local", "factory"}
_STEPS = {
    "qwen": (
        "Open the Qwen interactive client yourself.",
        "Confirm the personal subscription session yourself.",
        "Review artifacts before importing a contribution.",
    ),
    "gemini": (
        "Open the Gemini interactive client yourself.",
        "Confirm the personal OAuth session yourself.",
        "Review artifacts before importing a contribution.",
    ),
    "local": (),
    "factory": (),
}
_SCHEMA_KEYS = {
    "schema_version",
    "task_id",
    "task_digest",
    "route",
    "access_mode",
    "expected_artifacts",
    "operator_steps",
    "project_identity_digest",
    "handoff_digest",
}
_CLAIM_SECONDS = 5
_MAX_HANDOFF_BYTES = 1024 * 1024


def _absolute_root(value: str | Path) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError("root is invalid")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("root must be absolute without traversal")
    if os.name == "nt" and (len(path.drive) != 2 or path.drive[1] != ":"):
        raise ValueError("root must be a local drive path")
    return path


def _canonical_bytes(payload: Mapping[str, object]) -> bytes:
    return (
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode("utf-8")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("handoff schema contains duplicate keys")
        result[key] = value
    return result


def _read_fd(fd: int, limit: int) -> bytes:
    result = bytearray()
    while True:
        chunk = os.read(fd, min(65536, limit + 1 - len(result)))
        if not chunk:
            return bytes(result)
        result.extend(chunk)
        if len(result) > limit:
            raise ValueError("handoff exceeds size limit")


if os.name == "nt":

    class _FileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation", wintypes.FILETIME),
            ("access", wintypes.FILETIME),
            ("write", wintypes.FILETIME),
            ("volume", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.DWORD),
            ("descriptor", wintypes.LPVOID),
            ("inherit", wintypes.BOOL),
        ]

    class _RenameInformation(ctypes.Structure):
        _fields_ = [
            ("replace", wintypes.BOOL),
            ("root", wintypes.HANDLE),
            ("length", wintypes.DWORD),
            ("name", wintypes.WCHAR * 1),
        ]

    class _IOStatus(ctypes.Structure):
        _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.USHORT),
            ("maximum", wintypes.USHORT),
            ("buffer", wintypes.LPWSTR),
        ]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.ULONG),
            ("root", wintypes.HANDLE),
            ("name", ctypes.POINTER(_UnicodeString)),
            ("attributes", wintypes.ULONG),
            ("security", wintypes.LPVOID),
            ("quality", wintypes.LPVOID),
        ]

    class _WindowsAPI:
        """Fixed, auditable kernel/file/mutex exports; no arbitrary DLL loading."""

        def __init__(self):
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            security = ctypes.WinDLL("advapi32", use_last_error=True)
            native = ctypes.WinDLL("ntdll", use_last_error=True)
            self.create_file = kernel.CreateFileW
            self.create_file.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            ]
            self.create_file.restype = wintypes.HANDLE
            self.close = kernel.CloseHandle
            self.close.argtypes = [wintypes.HANDLE]
            self.close.restype = wintypes.BOOL
            self.information = kernel.GetFileInformationByHandle
            self.information.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_FileInformation),
            ]
            self.information.restype = wintypes.BOOL
            self.final_path = kernel.GetFinalPathNameByHandleW
            self.final_path.argtypes = [
                wintypes.HANDLE,
                wintypes.LPWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
            ]
            self.final_path.restype = wintypes.DWORD
            self.set_information = kernel.SetFileInformationByHandle
            self.set_information.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            self.set_information.restype = wintypes.BOOL
            self.nt_set_information = native.NtSetInformationFile
            self.nt_set_information.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_IOStatus),
                wintypes.LPVOID,
                wintypes.DWORD,
                ctypes.c_int,
            ]
            self.nt_set_information.restype = wintypes.LONG
            self.dos_error = native.RtlNtStatusToDosError
            self.dos_error.argtypes = [wintypes.LONG]
            self.dos_error.restype = wintypes.DWORD
            self.nt_create_file = native.NtCreateFile
            self.nt_create_file.argtypes = [
                ctypes.POINTER(wintypes.HANDLE),
                wintypes.DWORD,
                ctypes.POINTER(_ObjectAttributes),
                ctypes.POINTER(_IOStatus),
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            self.nt_create_file.restype = wintypes.LONG
            self.create_mutex = kernel.CreateMutexW
            self.create_mutex.argtypes = [
                ctypes.POINTER(_SecurityAttributes),
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            self.create_mutex.restype = wintypes.HANDLE
            self.wait = kernel.WaitForSingleObject
            self.wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            self.wait.restype = wintypes.DWORD
            self.release = kernel.ReleaseMutex
            self.release.argtypes = [wintypes.HANDLE]
            self.release.restype = wintypes.BOOL
            self.security_descriptor = (
                security.ConvertStringSecurityDescriptorToSecurityDescriptorW
            )
            self.security_descriptor.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.LPVOID),
                wintypes.LPVOID,
            ]
            self.security_descriptor.restype = wintypes.BOOL
            self.local_free = kernel.LocalFree
            self.local_free.argtypes = [wintypes.HLOCAL]
            self.local_free.restype = wintypes.HLOCAL

        def open(self, path: Path, *, directory=False, create=False, parent=None):
            # No SHARE_DELETE pins the chain. Child opens and installation are
            # relative to the held root, including if a reparse tag changes.
            # A metadata-only FILE_READ_ATTRIBUTES handle does not establish
            # the required sharing exclusion on all filesystems.
            access = (0x40000000 | 0x10000) if create else 0x80000000
            # FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS.
            flags = 0x00200000 | (0x02000000 if directory else 0)
            share = 0 if create else (3 if directory else 1)
            if parent is not None:
                text = str(path)
                buffer = ctypes.create_unicode_buffer(text)
                length = len(text.encode("utf-16-le"))
                name = _UnicodeString(
                    length, length + 2, ctypes.cast(buffer, wintypes.LPWSTR)
                )
                attributes = _ObjectAttributes(
                    ctypes.sizeof(_ObjectAttributes),
                    parent,
                    ctypes.pointer(name),
                    0x1040,  # OBJ_DONT_REPARSE | OBJ_CASE_INSENSITIVE.
                    None,
                    None,
                )
                status = _IOStatus()
                handle = wintypes.HANDLE()
                result = self.nt_create_file(
                    ctypes.byref(handle),
                    access | 0x100000,
                    ctypes.byref(attributes),
                    ctypes.byref(status),
                    None,
                    0x80,
                    share,
                    2 if create else 1,
                    # FILE_OPEN_REPARSE_POINT | FILE_OPEN_FOR_BACKUP_INTENT |
                    # FILE_SYNCHRONOUS_IO_NONALERT | DIRECTORY/NON_DIRECTORY.
                    0x204020 | (1 if directory else 0x40),
                    None,
                    0,
                )
                if result < 0:
                    raise ctypes.WinError(self.dos_error(result))
                return handle.value
            handle = self.create_file(
                str(path), access, share, None, 1 if create else 3, flags, None
            )
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            return handle

        def rename(self, handle, parent, name):
            encoded = name.encode("utf-16-le")
            buffer = ctypes.create_string_buffer(
                _RenameInformation.name.offset + len(encoded)
            )
            info = _RenameInformation.from_buffer(buffer)
            info.replace = False
            info.root = parent
            info.length = len(encoded)
            ctypes.memmove(
                ctypes.addressof(buffer) + _RenameInformation.name.offset,
                encoded,
                len(encoded),
            )
            status = _IOStatus()
            result = self.nt_set_information(
                handle,
                ctypes.byref(status),
                buffer,
                len(buffer),
                10,  # FileRenameInformation.
            )
            if result < 0:
                raise ctypes.WinError(self.dos_error(result))

        def delete(self, handle):
            delete = wintypes.BOOL(True)
            if not self.set_information(
                handle, 4, ctypes.byref(delete), ctypes.sizeof(delete)
            ):
                raise ctypes.WinError(ctypes.get_last_error())

        def inspect(self, handle, path: Path, *, directory=False):
            info = _FileInformation()
            if not self.information(handle, ctypes.byref(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            if info.attributes & 0x400:
                raise ValueError("root/handoff is a link or reparse point")
            if bool(info.attributes & 0x10) != directory:
                raise ValueError("root/handoff has invalid file type")
            if not directory and info.links != 1:
                raise ValueError("handoff is a hard link")
            buffer = ctypes.create_unicode_buffer(32768)
            length = self.final_path(handle, buffer, len(buffer), 0)
            if not length or length >= len(buffer):
                raise ValueError("cannot verify root/handoff final path")
            expected = "\\\\?\\" + str(path)
            if os.path.normcase(buffer.value.rstrip("\\")) != os.path.normcase(
                expected.rstrip("\\")
            ):
                raise ValueError("root/handoff final path mismatch")
            return (
                f"windows-file-id-v1:{info.volume}:{info.index_high}:{info.index_low}"
            )


class _Directory:
    """Owned only by _held_directory; all child operations use this capability."""

    def __init__(self, path: Path, fd: int | None, identity: str, api=None):
        self.path = path
        self.fd = fd
        self.identity_digest = hashlib.sha256(identity.encode("ascii")).hexdigest()
        self.api = api

    @contextmanager
    def claim(self, name: str):
        if self.api is not None:
            descriptor = wintypes.LPVOID()
            # Protected DACL: only object owner and SYSTEM. Other principals
            # cannot acquire a permissive handle through this API.
            if not self.api.security_descriptor(
                "D:P(A;;GA;;;SY)(A;;GA;;;OW)", 1, ctypes.byref(descriptor), None
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                attributes = _SecurityAttributes(
                    ctypes.sizeof(_SecurityAttributes), descriptor, False
                )
                key = hashlib.sha256(
                    (self.identity_digest + ":" + name).encode("ascii")
                ).hexdigest()
                mutex = self.api.create_mutex(
                    ctypes.byref(attributes), False, "Global\\JarvisHandoff-" + key
                )
            finally:
                self.api.local_free(descriptor)
            if not mutex:
                raise ctypes.WinError(ctypes.get_last_error())
            owned = False
            try:
                outcome = self.api.wait(mutex, _CLAIM_SECONDS * 1000)
                if outcome not in (0, 0x80):
                    raise ValueError("handoff claim unavailable or timed out")
                owned = True
                yield
            finally:
                if owned:
                    self.api.release(mutex)
                self.api.close(mutex)
            return

        deadline = time.monotonic() + _CLAIM_SECONDS
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError("handoff claim timed out")
                time.sleep(0.01)
        try:
            yield
        finally:
            fcntl.flock(self.fd, fcntl.LOCK_UN)

    def read(self, name: str) -> bytes | None:
        try:
            if self.api is not None:
                path = self.path / name
                handle = self.api.open(Path(name), parent=self.fd)
                try:
                    self.api.inspect(handle, path)
                    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
                except BaseException:
                    self.api.close(handle)
                    raise
            else:
                fd = os.open(
                    name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd
                )
        except FileNotFoundError:
            return None
        except OSError as error:
            raise ValueError(
                "handoff cannot be opened (link/reparse or inaccessible)"
            ) from error
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ValueError("handoff is not a regular non-link file")
            content = _read_fd(fd, _MAX_HANDOFF_BYTES)
            after = os.fstat(fd)
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise ValueError("handoff changed while reading")
            return content
        finally:
            os.close(fd)

    def install(self, name: str, content: bytes):
        existing = self.read(name)
        if existing is not None:
            if existing != content:
                raise ValueError("handoff conflict")
            return
        temporary = ".handoff-" + os.urandom(16).hex()
        if self.api is not None:
            handle = self.api.open(Path(temporary), create=True, parent=self.fd)
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
            except BaseException:
                try:
                    self.api.delete(handle)
                finally:
                    self.api.close(handle)
                raise
        else:
            fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=self.fd,
            )
        try:
            remaining = memoryview(content)
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise OSError("short handoff write")
                remaining = remaining[written:]
            os.fsync(fd)
            try:
                if self.api is not None:
                    self.api.rename(handle, self.fd, name)
                    temporary = None
                else:
                    os.link(
                        temporary,
                        name,
                        src_dir_fd=self.fd,
                        dst_dir_fd=self.fd,
                        follow_symlinks=False,
                    )
            except FileExistsError:
                if self.read(name) != content:
                    raise ValueError("handoff conflict")
        finally:
            try:
                if self.api is not None:
                    if temporary is not None:
                        self.api.delete(handle)
                else:
                    os.unlink(temporary, dir_fd=self.fd)
            except FileNotFoundError:
                pass
            finally:
                os.close(fd)
        if self.api is None:
            os.fsync(self.fd)
        if self.read(name) != content:
            raise ValueError("handoff conflict after install")

    def hash_artifact(self, name: str, identities: set) -> str:
        """POSIX only: open each component relative to the held root FD."""
        descriptors = []
        parent = self.fd
        try:
            parts = PurePosixPath(name).parts
            for part in parts[:-1]:
                parent = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
                )
                descriptors.append(parent)
            fd = os.open(
                parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
            )
            descriptors.append(fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ValueError("artifact must be a regular non-link file")
            identity = (before.st_dev, before.st_ino)
            if identity in identities:
                raise ValueError("artifact file identity is an alias")
            identities.add(identity)
            digest = hashlib.sha256()
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                digest.update(chunk)
            after = os.fstat(fd)
            if (
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
                before.st_nlink,
            ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_nlink):
                raise ValueError("artifact changed while hashing")
            return digest.hexdigest()
        finally:
            for fd in reversed(descriptors):
                os.close(fd)


class InteractiveCliAdapter:
    def __init__(self, state_root: str | Path):
        self._state_root = _absolute_root(state_root)

    @staticmethod
    def _task_digest(task_id: str) -> str:
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task id must be an authorized identifier")
        return hashlib.sha256(task_id.encode("utf-8")).hexdigest()

    def handoff_name(self, task_id: str, provider: str = "qwen") -> str:
        if provider not in _ROUTES:
            raise ValueError("provider is invalid")
        return f"handoff-{self._task_digest(task_id)[:16]}-{provider}.json"

    @staticmethod
    def _artifacts(values: Iterable[str]) -> tuple[str, ...]:
        if isinstance(values, (str, bytes, Mapping)):
            raise ValueError("artifact declarations are invalid")
        try:
            raw = tuple(values)
        except TypeError as error:
            raise ValueError("artifact declarations are invalid") from error
        normalized = []
        seen = set()
        for value in raw:
            if (
                not isinstance(value, str)
                or not value
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
            ):
                raise ValueError("artifact declaration is invalid")
            windows = PureWindowsPath(value)
            posix = PurePosixPath(value.replace("\\", "/"))
            if (
                windows.drive
                or windows.root
                or posix.is_absolute()
                or ".." in posix.parts
            ):
                raise ValueError("artifact declaration must be relative")
            name = "/".join(posix.parts)
            # One portable namespace: no Win32 streams, devices or trim aliases.
            if any(
                ":" in part
                or part.endswith((".", " "))
                or PureWindowsPath(part).is_reserved()
                for part in posix.parts
            ):
                raise ValueError("artifact declaration is a platform alias")
            if not name or name.casefold() in seen:
                raise ValueError("artifact declaration is an alias")
            seen.add(name.casefold())
            normalized.append(name)
        return tuple(sorted(normalized))

    @staticmethod
    def _digest_json(payload: Mapping[str, object]) -> str:
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @contextmanager
    def _held_directory(self, root: Path):
        path = _absolute_root(root)
        handles = []
        api = _WindowsAPI() if os.name == "nt" else None
        try:
            if api is not None:
                current = Path(path.anchor)
                for part in (None, *path.parts[1:]):
                    if part is not None:
                        current = current / part
                        handle = api.open(Path(part), directory=True, parent=handles[-1])
                    else:
                        handle = api.open(current, directory=True)
                    handles.append(handle)
                    identity = api.inspect(handle, current, directory=True)
                directory = _Directory(path, handle, identity, api)
            else:
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                fd = os.open(path.anchor, flags)
                handles.append(fd)
                for part in path.parts[1:]:
                    fd = os.open(part, flags, dir_fd=fd)
                    handles.append(fd)
                info = os.fstat(fd)
                directory = _Directory(
                    path, fd, f"posix-file-id-v1:{info.st_dev}:{info.st_ino}"
                )
        except (OSError, ValueError) as error:
            for handle in reversed(handles):
                api.close(handle) if api is not None else os.close(handle)
            raise ValueError(
                "root must pre-exist with a safe non-link/reparse handle chain"
            ) from error
        try:
            yield directory
        finally:
            for handle in reversed(handles):
                api.close(handle) if api is not None else os.close(handle)

    @staticmethod
    def _validate_decision(decision: RouteDecision):
        if not isinstance(decision, RouteDecision) or decision.route not in _ROUTES:
            raise ValueError("route contract is invalid")
        if decision.access_mode not in {
            "autonomous",
            "operator_required",
            "unavailable",
        }:
            raise ValueError("access contract is invalid")
        if (
            decision.route in {"qwen", "gemini"}
            and decision.access_mode != "operator_required"
        ):
            raise ValueError("subscription access must be operator_required")

    def prepare(
        self,
        *,
        task_id: str,
        decision: RouteDecision,
        objective: str,
        root: str | Path,
        expected_artifacts: Iterable[str],
    ) -> AdapterResult:
        if not isinstance(objective, str) or not objective.strip():
            raise ValueError("sanitized-summary-required")
        self._validate_decision(decision)
        artifacts = self._artifacts(expected_artifacts)
        task_digest = self._task_digest(task_id)
        name = self.handoff_name(task_id, decision.route)
        with self._held_directory(_absolute_root(root)) as project:
            base = {
                "schema_version": 5,
                "task_id": task_id,
                "task_digest": task_digest,
                "route": decision.route,
                "access_mode": decision.access_mode,
                "expected_artifacts": list(artifacts),
                "operator_steps": list(_STEPS[decision.route]),
                "project_identity_digest": project.identity_digest,
            }
            digest = self._digest_json(base)
            content = _canonical_bytes({**base, "handoff_digest": digest})
            if len(content) > _MAX_HANDOFF_BYTES:
                raise ValueError("handoff exceeds size limit")
            with self._held_directory(self._state_root) as state:
                with state.claim(name):
                    state.install(name, content)
        return AdapterResult(
            status="operator_required"
            if decision.access_mode == "operator_required"
            else "prepared",
            provider=decision.route,
            route=decision.route,
            reason=decision.reason,
            access_mode=decision.access_mode,
            provider_model=decision.provider_model,
            usage=decision.usage,
            quota=NOT_CHECKED,
            operator_steps=_STEPS[decision.route],
            handoff_path=self._state_root / name,
            handoff_digest=digest,
        )

    def _validate_handoff(self, content, *, task_id, decision, artifacts, digest):
        if content is None:
            raise ValueError("prepared handoff is missing")
        try:
            payload = json.loads(content, object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError, RecursionError) as error:
            raise ValueError("handoff JSON is malformed") from error
        if not isinstance(payload, dict) or set(payload) != _SCHEMA_KEYS:
            raise ValueError("handoff schema is invalid")
        if type(payload["schema_version"]) is not int or payload["schema_version"] != 5:
            raise ValueError("handoff schema version is invalid")
        if content != _canonical_bytes(payload):
            raise ValueError("handoff encoding is not canonical")
        if payload["task_id"] != task_id or payload["task_digest"] != self._task_digest(
            task_id
        ):
            raise ValueError("handoff task binding mismatch")
        if (
            payload["route"] != decision.route
            or payload["access_mode"] != decision.access_mode
        ):
            raise ValueError("handoff route/access binding mismatch")
        if payload["expected_artifacts"] != list(artifacts):
            raise ValueError("handoff artifact binding mismatch")
        if payload["operator_steps"] != list(_STEPS[decision.route]):
            raise ValueError("handoff operator steps mismatch")
        identity = payload["project_identity_digest"]
        if not isinstance(identity, str) or not _DIGEST.fullmatch(identity):
            raise ValueError("handoff project identity digest is invalid")
        if payload["handoff_digest"] != digest:
            raise ValueError("handoff digest mismatch")
        base = {key: value for key, value in payload.items() if key != "handoff_digest"}
        if self._digest_json(base) != digest:
            raise ValueError("handoff digest integrity mismatch")
        return identity

    def import_result(
        self,
        *,
        task_id: str,
        decision: RouteDecision,
        root: str | Path,
        declared_artifacts: Iterable[str],
        reported_artifacts: Mapping[str, str],
        handoff_digest: object = None,
        expected_handoff_digest: object = None,
        independent_checks: object = None,
    ) -> AdapterResult:
        concerns = [
            "provider contribution requires TaskVerifier certification before completion"
        ]
        hashes = {}
        safe_digest = None
        try:
            self._validate_decision(decision)
            self._task_digest(task_id)
            artifacts = self._artifacts(declared_artifacts)
            if not isinstance(reported_artifacts, Mapping):
                raise ValueError("reported artifacts must be a mapping")
            reported = dict(reported_artifacts)
            if any(
                not isinstance(value, str) or not _DIGEST.fullmatch(value)
                for value in reported.values()
            ):
                raise ValueError("reported artifact digest is invalid")
            if set(reported) != set(artifacts):
                raise ValueError("reported artifact set mismatch")
            for value in (handoff_digest, expected_handoff_digest):
                if not isinstance(value, str) or not _DIGEST.fullmatch(value):
                    raise ValueError("handoff/expected digest is invalid")
            if handoff_digest != expected_handoff_digest:
                raise ValueError(
                    "handoff digest differs from authorized expected digest"
                )
            name = self.handoff_name(task_id, decision.route)
            with self._held_directory(self._state_root) as state:
                with state.claim(name):
                    identity = self._validate_handoff(
                        state.read(name),
                        task_id=task_id,
                        decision=decision,
                        artifacts=artifacts,
                        digest=expected_handoff_digest,
                    )
            with self._held_directory(_absolute_root(root)) as project:
                if project.identity_digest != identity:
                    raise ValueError("project root identity mismatch")
                if os.name == "nt":
                    concerns.append(
                        "NOT_CHECKED: native Windows artifact hashing deferred to TaskVerifier"
                    )
                else:
                    identities = set()
                    for name in artifacts:
                        actual = project.hash_artifact(name, identities)
                        if actual != reported[name]:
                            raise ValueError(
                                "reported artifact digest does not match bytes"
                            )
                        hashes[name] = actual
            safe_digest = expected_handoff_digest
        except (OSError, ValueError, TypeError) as error:
            hashes = {}
            detail = (
                str(error)
                if isinstance(error, ValueError)
                else "artifact/root I/O or schema failure"
            )
            concerns.append("contribution rejected: " + detail)
        if not isinstance(decision, RouteDecision):
            decision = RouteDecision(
                "unknown", "route contract is invalid", "unavailable"
            )
        return AdapterResult(
            status="PARTIAL",
            provider=decision.route,
            route=decision.route,
            reason=decision.reason,
            access_mode=decision.access_mode,
            provider_model=decision.provider_model,
            usage=decision.usage,
            quota=NOT_CHECKED,
            operator_steps=_STEPS.get(decision.route, ()),
            handoff_digest=safe_digest,
            artifact_hashes=hashes,
            concerns=tuple(concerns),
        )
