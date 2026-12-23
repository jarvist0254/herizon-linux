"""Trusted Windows root, document-selection, and application bindings.

Discovery evidence never becomes launch authority by itself. Callers register
an exact root and signed executable, then select a root-relative file whose
identity and content are rechecked immediately before an execution grant.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Callable, Mapping

from li.capabilities.action_contracts import (
    ACTION_SCHEMA_VERSION,
    ActionRequest,
    parse_action_request,
)
from li.capabilities.file_transaction_contracts import (
    FileTransactionRequest,
    FileTransactionReceipt,
    FileUndoRequest,
    parse_file_transaction_request,
)
from li.capabilities.file_recovery_contracts import file_recovery_record_digest


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_STATE = frozenset(("OBSERVED", "NOT_CHECKED", "UNAVAILABLE"))
_RESERVED = frozenset(
    ("CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10)))
)
_INVALID_FILENAME = frozenset('<>:"|?*')
SignatureVerifier = Callable[[Path], Mapping[str, str]]
_MAX_TEXT_BYTES = 1_000_000


class BindingError(ValueError):
    """Raised when a registered identity or current filesystem fact disagrees."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _utc_now()).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _stable_id(value: str, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise BindingError(f"{label} must be a stable ID")
    return value


def _state(value: str, label: str) -> str:
    if value not in _STATE:
        raise BindingError(f"{label} must be OBSERVED, NOT_CHECKED, or UNAVAILABLE")
    return value


def _canonical_digest(value: Mapping[str, object]) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _is_reparse(path: Path) -> bool:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & reparse_flag)


def _assert_no_reparse(path: Path, *, stop: Path | None = None) -> None:
    current = path
    stop_resolved = stop.resolve(strict=True) if stop is not None else None
    while True:
        if current.exists() and _is_reparse(current):
            raise BindingError(f"Path contains a link or reparse point: {current.name}")
        if stop_resolved is not None and current.resolve(strict=False) == stop_resolved:
            return
        parent = current.parent
        if parent == current:
            return
        current = parent


def _clean_document_ref(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 500:
        raise BindingError("Document reference must contain 1-500 characters")
    if any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise BindingError("Document reference contains invalid characters")
    result = value.replace("\\", "/")
    parts = result.split("/")
    invalid = any(
        part in {"", ".", ".."}
        or part != part.rstrip(" .")
        or any(char in _INVALID_FILENAME for char in part)
        or part.rstrip(" .").split(".", 1)[0].rstrip(" .").upper() in _RESERVED
        for part in parts
    )
    if result.startswith("/") or re.match(r"^[A-Za-z]:", result) or invalid:
        raise BindingError("Document reference must be a clean registered-root-relative path")
    return result


def _file_identity(info: os.stat_result) -> str:
    return f"fs:{int(info.st_dev):x}:{int(info.st_ino):x}"


def _stable_file(path: Path) -> tuple[str, int, str, str]:
    before = path.stat()
    digest = _sha256(path)
    after = path.stat()
    before_identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    after_identity = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
    if before_identity != after_identity:
        raise BindingError("File changed while its identity was being measured")
    return digest, after.st_size, str(after.st_mtime_ns), _file_identity(after)


def _read_exact_posix(
    root: Path, reference: str, *, missing_ok: bool = False,
    maximum_bytes: int = _MAX_TEXT_BYTES,
) -> tuple[bytes, int, str, str] | None:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    handles: list[int] = []
    try:
        current = os.open(root, os.O_RDONLY | directory | nofollow)
        handles.append(current)
        parts = reference.split("/")
        for part in parts[:-1]:
            current = os.open(
                part, os.O_RDONLY | directory | nofollow, dir_fd=current
            )
            handles.append(current)
            info = os.fstat(current)
            if not stat.S_ISDIR(info.st_mode):
                raise BindingError("Text source parent is not a directory")
        try:
            # A FIFO can wait for a writer in open(), before fstat can reject it.
            # Nonblocking open leaves regular-file reads unchanged and lets the
            # held-handle type check refuse special files without waiting.
            current = os.open(
                parts[-1], os.O_RDONLY | nofollow | os.O_NONBLOCK, dir_fd=current
            )
        except FileNotFoundError:
            if missing_ok:
                return None
            raise
        handles.append(current)
        before = os.fstat(current)
        if not stat.S_ISREG(before.st_mode):
            raise BindingError("Text source is not a regular file")
        if before.st_nlink != 1:
            raise BindingError("Text source has an unexpected hard link")
        content = bytearray()
        while len(content) <= maximum_bytes:
            block = os.read(current, min(65536, maximum_bytes + 1 - len(content)))
            if not block:
                break
            content.extend(block)
        if len(content) > maximum_bytes:
            raise BindingError(f"Held file exceeds {maximum_bytes} bytes")
        after = os.fstat(current)
        if (
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            or len(content) != after.st_size
        ):
            raise BindingError("Text source changed during its held-handle read")
        return bytes(content), after.st_size, str(after.st_mtime_ns), _file_identity(after)
    except BindingError:
        raise
    except OSError as exc:
        raise BindingError("Text source is unavailable through its registered root") from exc
    finally:
        for handle in reversed(handles):
            try:
                os.close(handle)
            except OSError:
                pass


def _read_exact_windows(
    root: Path, root_identity: str, reference: str, *, missing_ok: bool = False,
    maximum_bytes: int = _MAX_TEXT_BYTES,
) -> tuple[bytes, int, str, str] | None:
    import ctypes
    from ctypes import wintypes

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    class OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(UNICODE_STRING)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        ]

    class IO_STATUS_BLOCK(ctypes.Structure):
        _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]

    class FILETIME(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation_time", FILETIME),
            ("last_access_time", FILETIME),
            ("last_write_time", FILETIME),
            ("volume_serial", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(BY_HANDLE_FILE_INFORMATION)
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD
    ]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    ntdll.NtCreateFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
        ctypes.POINTER(OBJECT_ATTRIBUTES), ctypes.POINTER(IO_STATUS_BLOCK),
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
    ]
    ntdll.NtCreateFile.restype = ctypes.c_long
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_long]
    ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG

    generic_read = 0x80000000
    synchronize = 0x00100000
    list_directory = 0x00000001
    read_attributes = 0x00000080
    share_read = 0x00000001
    share_write = 0x00000002
    open_existing = 3
    backup_semantics = 0x02000000
    open_reparse = 0x00200000
    file_open = 1
    directory_file = 0x00000001
    non_directory_file = 0x00000040
    sync_nonalert = 0x00000020
    open_for_backup = 0x00004000
    object_case_insensitive = 0x00000040
    attribute_directory = 0x00000010
    attribute_reparse = 0x00000400
    invalid_handle = ctypes.c_void_p(-1).value
    windows_to_unix_100ns = 116444736000000000
    handles: list[int] = []

    def information(handle: int) -> BY_HANDLE_FILE_INFORMATION:
        value = BY_HANDLE_FILE_INFORMATION()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    def identity(value: BY_HANDLE_FILE_INFORMATION) -> str:
        index = (int(value.index_high) << 32) | int(value.index_low)
        return f"fs:{int(value.volume_serial):x}:{index:x}"

    def size(value: BY_HANDLE_FILE_INFORMATION) -> int:
        return (int(value.size_high) << 32) | int(value.size_low)

    def mtime_ns(value: BY_HANDLE_FILE_INFORMATION) -> str:
        stamp = (int(value.last_write_time.high) << 32) | int(value.last_write_time.low)
        return str((stamp - windows_to_unix_100ns) * 100)

    def final_path(handle: int) -> Path:
        buffer = ctypes.create_unicode_buffer(32768)
        length = kernel32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        if length == 0 or length >= len(buffer):
            raise ctypes.WinError(ctypes.get_last_error())
        value = buffer.value
        if value.startswith("\\\\?\\"):
            value = value[4:]
        return Path(value)

    def exact_path(handle: int, expected: Path) -> None:
        if os.path.normcase(os.path.normpath(str(final_path(handle)))) != os.path.normcase(
            os.path.normpath(str(expected))
        ):
            raise BindingError("Held text component resolved outside its registered path")

    def open_relative(parent: int, leaf: str, *, is_directory: bool) -> int:
        name_buffer = ctypes.create_unicode_buffer(leaf)
        encoded_length = len(leaf.encode("utf-16-le"))
        name = UNICODE_STRING(
            encoded_length, encoded_length + 2, ctypes.cast(name_buffer, ctypes.c_void_p)
        )
        attributes = OBJECT_ATTRIBUTES(
            ctypes.sizeof(OBJECT_ATTRIBUTES), parent, ctypes.pointer(name),
            object_case_insensitive, None, None,
        )
        io_status = IO_STATUS_BLOCK()
        opened = wintypes.HANDLE()
        access = synchronize | read_attributes | (
            list_directory if is_directory else generic_read
        )
        options = sync_nonalert | open_reparse | open_for_backup | (
            directory_file if is_directory else non_directory_file
        )
        share = share_read | (share_write if is_directory else 0)
        status_value = ntdll.NtCreateFile(
            ctypes.byref(opened), access, ctypes.byref(attributes),
            ctypes.byref(io_status), None, 0, share, file_open, options, None, 0,
        )
        if status_value < 0:
            code = int(ntdll.RtlNtStatusToDosError(status_value))
            raise OSError(code, "NtCreateFile failed")
        return int(opened.value)

    try:
        root_handle = kernel32.CreateFileW(
            str(root), generic_read, share_read | share_write, None,
            open_existing, backup_semantics | open_reparse, None,
        )
        if root_handle == invalid_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        current = int(root_handle)
        handles.append(current)
        root_info = information(current)
        if root_info.attributes & attribute_reparse or identity(root_info) != root_identity:
            raise BindingError("Registered root identity changed before text read")
        exact_path(current, root)
        expected = root
        parts = reference.split("/")
        for index, part in enumerate(parts):
            is_directory = index < len(parts) - 1
            try:
                current = open_relative(current, part, is_directory=is_directory)
            except OSError as exc:
                if missing_ok and not is_directory and exc.errno in {2, 3}:
                    return None
                raise
            handles.append(current)
            expected = expected / part
            info = information(current)
            if info.attributes & attribute_reparse:
                raise BindingError("Text source contains a link or reparse point")
            if bool(info.attributes & attribute_directory) != is_directory:
                raise BindingError("Text source component kind changed")
            exact_path(current, expected)
        before = information(current)
        if before.links != 1:
            raise BindingError("Text source has an unexpected hard link")
        if size(before) > maximum_bytes:
            raise BindingError(f"Held file exceeds {maximum_bytes} bytes")
        content = bytearray()
        while len(content) <= maximum_bytes:
            count = min(65536, maximum_bytes + 1 - len(content))
            buffer = ctypes.create_string_buffer(count)
            read = wintypes.DWORD()
            if not kernel32.ReadFile(current, buffer, count, ctypes.byref(read), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if read.value == 0:
                break
            content.extend(buffer.raw[:read.value])
        if len(content) > maximum_bytes:
            raise BindingError(f"Held file exceeds {maximum_bytes} bytes")
        after = information(current)
        if (
            identity(before) != identity(after)
            or size(before) != size(after)
            or mtime_ns(before) != mtime_ns(after)
            or len(content) != size(after)
        ):
            raise BindingError("Text source changed during its held-handle read")
        return bytes(content), size(after), mtime_ns(after), identity(after)
    except BindingError:
        raise
    except (OSError, ValueError) as exc:
        raise BindingError("Text source is unavailable through its registered root") from exc
    finally:
        for handle in reversed(handles):
            kernel32.CloseHandle(handle)


def _read_exact_registered(
    root: Path, root_identity: str, reference: str, *, missing_ok: bool = False,
    maximum_bytes: int = _MAX_TEXT_BYTES,
) -> tuple[bytes, int, str, str] | None:
    if os.name == "nt":
        return _read_exact_windows(
            root, root_identity, reference, missing_ok=missing_ok,
            maximum_bytes=maximum_bytes,
        )
    return _read_exact_posix(
        root, reference, missing_ok=missing_ok, maximum_bytes=maximum_bytes
    )


def _component_bindings(
    root: Path, document_ref: str, *, include_leaf: bool
) -> list[dict[str, str]]:
    parts = document_ref.split("/")
    limit = len(parts) if include_leaf else len(parts) - 1
    current = root
    bindings: list[dict[str, str]] = []
    for index, part in enumerate(parts[:limit]):
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise BindingError("File transaction component is unavailable") from exc
        if _is_reparse(current):
            raise BindingError("File transaction component is a link or reparse point")
        expected_file = include_leaf and index == len(parts) - 1
        if expected_file and not stat.S_ISREG(info.st_mode):
            raise BindingError("File transaction source component is not a regular file")
        if not expected_file and not stat.S_ISDIR(info.st_mode):
            raise BindingError("File transaction parent component is not a directory")
        bindings.append({
            "document_ref": "/".join(parts[:index + 1]),
            "kind": "file" if expected_file else "directory",
            "file_identity": _file_identity(info),
        })
    return bindings


@dataclass(frozen=True)
class RootBinding:
    root_id: str
    name: str
    native_path: Path
    file_identity: str
    binding_digest: str
    connected: str
    observed_at: str

    def to_public_dict(self) -> dict[str, object]:
        return {
            "root_id": self.root_id,
            "name": self.name,
            "binding_digest": self.binding_digest,
            "connected": self.connected,
            "observed_at": self.observed_at,
        }


def _root_move_mode(source: RootBinding, destination: RootBinding) -> str:
    volumes = []
    for root in (source, destination):
        match = re.fullmatch(r"fs:([0-9a-f]+):[0-9a-f]+", root.file_identity)
        if match is None:
            raise BindingError("File transaction root volume identity is invalid")
        volumes.append(match.group(1))
    return "atomic" if volumes[0] == volumes[1] else "saga"


@dataclass(frozen=True)
class ApplicationBinding:
    app_id: str
    name: str
    executable_path: Path
    executable_sha256: str
    executable_bytes: int
    executable_mtime_ns: str
    executable_file_identity: str
    supported_extensions: tuple[str, ...]
    expected_process_names: tuple[str, ...]
    signer: str
    signature_source: str
    binding_digest: str
    installed: str
    connected: str
    callable: str
    tested: str
    provenance: str
    observed_at: str

    @property
    def executable_precondition(self) -> dict[str, object]:
        return {
            "sha256": self.executable_sha256,
            "bytes": self.executable_bytes,
            "mtime_ns": self.executable_mtime_ns,
            "file_identity": self.executable_file_identity,
        }

    def to_public_dict(self) -> dict[str, object]:
        return {
            "app_id": self.app_id,
            "name": self.name,
            "executable_sha256": self.executable_sha256,
            "supported_extensions": list(self.supported_extensions),
            "expected_process_names": list(self.expected_process_names),
            "signer": self.signer,
            "binding_digest": self.binding_digest,
            "installed": self.installed,
            "connected": self.connected,
            "callable": self.callable,
            "tested": self.tested,
            "provenance": self.provenance,
            "observed_at": self.observed_at,
        }


@dataclass(frozen=True)
class FileSelection:
    selection_id: str
    root_id: str
    root_binding_digest: str
    document_ref: str
    native_path: Path
    sha256: str
    bytes: int
    mtime_ns: str
    file_identity: str
    selected_at: str

    @property
    def precondition(self) -> dict[str, object]:
        return {
            "sha256": self.sha256,
            "bytes": self.bytes,
            "mtime_ns": self.mtime_ns,
            "file_identity": self.file_identity,
        }

    def to_public_dict(self) -> dict[str, object]:
        return {
            "selection_id": self.selection_id,
            "root_id": self.root_id,
            "root_binding_digest": self.root_binding_digest,
            "document_ref": self.document_ref,
            "precondition": self.precondition,
            "selected_at": self.selected_at,
        }


class WindowsBindingRegistry:
    """In-memory authority over explicit paths; safe to reconstruct from durable config."""

    def __init__(self, *, signature_verifier: SignatureVerifier | None = None):
        self._signature_verifier = signature_verifier
        self._roots: dict[str, RootBinding] = {}
        self._applications: dict[str, ApplicationBinding] = {}
        self._selections: dict[str, FileSelection] = {}

    def register_root(self, *, root_id: str, name: str, native_path: Path) -> RootBinding:
        root_id = _stable_id(root_id, "Root ID")
        if not isinstance(name, str) or not name.strip() or len(name) > 160:
            raise BindingError("Root name must contain 1-160 characters")
        path = Path(native_path).resolve(strict=True)
        if not path.is_dir():
            raise BindingError("Registered root must be an existing directory")
        _assert_no_reparse(path)
        info = path.stat()
        identity = _file_identity(info)
        observed_at = _stamp()
        digest = _canonical_digest({
            "root_id": root_id,
            "native_path": os.path.normcase(str(path)),
            "file_identity": identity,
        })
        binding = RootBinding(
            root_id=root_id,
            name=name.strip(),
            native_path=path,
            file_identity=identity,
            binding_digest=digest,
            connected="OBSERVED",
            observed_at=observed_at,
        )
        existing = self._roots.get(root_id)
        if existing is not None and existing != binding:
            raise BindingError("Root ID is already bound to a different directory")
        self._roots[root_id] = binding
        return binding

    def register_application(
        self,
        *,
        app_id: str,
        name: str,
        executable_path: Path,
        supported_extensions: tuple[str, ...],
        expected_process_names: tuple[str, ...],
        installed: str,
        callable: str,
        tested: str,
        provenance: str,
    ) -> ApplicationBinding:
        app_id = _stable_id(app_id, "Application ID")
        if not isinstance(name, str) or not name.strip() or len(name) > 160:
            raise BindingError("Application name must contain 1-160 characters")
        path = Path(executable_path).resolve(strict=True)
        if not path.is_file() or path.suffix.lower() != ".exe":
            raise BindingError("Registered application must be an existing .exe file")
        _assert_no_reparse(path)
        if self._signature_verifier is None:
            raise BindingError("Application signature verification is unavailable")
        signature = self._signature_verifier(path)
        if (
            not isinstance(signature, Mapping)
            or signature.get("status") != "valid"
            or not isinstance(signature.get("signer"), str)
            or not signature["signer"].strip()
        ):
            raise BindingError("Application signature is not valid")
        extensions = tuple(sorted(set(supported_extensions)))
        if not extensions or any(
            not isinstance(item, str)
            or re.fullmatch(r"\.[A-Za-z0-9]{1,12}", item) is None
            or item != item.lower()
            for item in extensions
        ):
            raise BindingError("Supported extensions must be lowercase dotted extensions")
        processes = tuple(sorted(set(expected_process_names), key=str.casefold))
        if not processes or any(
            not isinstance(item, str)
            or Path(item).name != item
            or not item.lower().endswith(".exe")
            for item in processes
        ):
            raise BindingError("Expected process names must be .exe basenames")
        for label, value in (
            ("installed", installed), ("callable", callable), ("tested", tested)
        ):
            _state(value, label)
        if not isinstance(provenance, str) or not provenance.strip():
            raise BindingError("Application provenance is required")
        executable_sha256, executable_bytes, executable_mtime_ns, executable_identity = _stable_file(path)
        observed_at = _stamp()
        binding_digest = _canonical_digest({
            "app_id": app_id,
            "executable_path": os.path.normcase(str(path)),
            "executable_sha256": executable_sha256,
            "executable_identity": executable_identity,
            "extensions": extensions,
            "processes": tuple(item.casefold() for item in processes),
            "signer": signature["signer"].strip(),
            "signature_source": str(signature.get("source") or "NOT_CHECKED"),
        })
        binding = ApplicationBinding(
            app_id=app_id,
            name=name.strip(),
            executable_path=path,
            executable_sha256=executable_sha256,
            executable_bytes=executable_bytes,
            executable_mtime_ns=executable_mtime_ns,
            executable_file_identity=executable_identity,
            supported_extensions=extensions,
            expected_process_names=processes,
            signer=signature["signer"].strip(),
            signature_source=str(signature.get("source") or "NOT_CHECKED"),
            binding_digest=binding_digest,
            installed=installed,
            connected="OBSERVED",
            callable=callable,
            tested=tested,
            provenance=provenance.strip(),
            observed_at=observed_at,
        )
        existing = self._applications.get(app_id)
        if existing is not None and existing != binding:
            raise BindingError("Application ID is already bound to a different executable")
        self._applications[app_id] = binding
        return binding

    def select_file(self, *, root_id: str, document_ref: str) -> FileSelection:
        try:
            root = self._roots[root_id]
        except KeyError as exc:
            raise BindingError("Unknown registered root") from exc
        reference = _clean_document_ref(document_ref)
        raw_path = root.native_path.joinpath(*reference.split("/"))
        _assert_no_reparse(raw_path, stop=root.native_path)
        try:
            path = raw_path.resolve(strict=True)
        except OSError as exc:
            raise BindingError("Selected document is not readable") from exc
        try:
            path.relative_to(root.native_path)
        except ValueError as exc:
            raise BindingError("Selected document escaped the registered root") from exc
        if not path.is_file():
            raise BindingError("Selected document must be a regular file")
        digest, bytes_count, mtime_ns, identity = _stable_file(path)
        selection_key = _canonical_digest({
            "root_binding_digest": root.binding_digest,
            "document_ref": reference,
            "sha256": digest,
            "bytes": bytes_count,
            "mtime_ns": mtime_ns,
            "file_identity": identity,
        })
        selection = FileSelection(
            selection_id=f"selection:{selection_key[:32]}",
            root_id=root.root_id,
            root_binding_digest=root.binding_digest,
            document_ref=reference,
            native_path=path,
            sha256=digest,
            bytes=bytes_count,
            mtime_ns=mtime_ns,
            file_identity=identity,
            selected_at=_stamp(),
        )
        existing = self._selections.get(selection.selection_id)
        if existing is not None:
            if (
                existing.root_id != selection.root_id
                or existing.root_binding_digest != selection.root_binding_digest
                or existing.document_ref != selection.document_ref
                or existing.precondition != selection.precondition
                or existing.native_path != selection.native_path
            ):
                raise BindingError("Selection ID collided with different file facts")
            return existing
        self._selections[selection.selection_id] = selection
        return selection

    def read_text(self, *, root_id: str, document_ref: str) -> dict[str, object]:
        try:
            root = self._roots[root_id]
        except KeyError as exc:
            raise BindingError("Unknown registered root") from exc
        reference = _clean_document_ref(document_ref)
        measured = _read_exact_registered(
            root.native_path, root.file_identity, reference
        )
        if measured is None:
            raise BindingError("Text source is unavailable through its registered root")
        content, bytes_count, mtime_ns, identity = measured
        try:
            text = content.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise BindingError("Text source is not valid UTF-8") from exc
        digest = hashlib.sha256(content).hexdigest()
        selection_key = _canonical_digest({
            "root_binding_digest": root.binding_digest,
            "document_ref": reference,
            "sha256": digest,
            "bytes": bytes_count,
            "mtime_ns": mtime_ns,
            "file_identity": identity,
        })
        selection = FileSelection(
            selection_id=f"selection:{selection_key[:32]}",
            root_id=root.root_id,
            root_binding_digest=root.binding_digest,
            document_ref=reference,
            native_path=root.native_path.joinpath(*reference.split("/")),
            sha256=digest,
            bytes=bytes_count,
            mtime_ns=mtime_ns,
            file_identity=identity,
            selected_at=_stamp(),
        )
        existing = self._selections.get(selection.selection_id)
        if existing is not None:
            if (
                existing.root_id != selection.root_id
                or existing.root_binding_digest != selection.root_binding_digest
                or existing.document_ref != selection.document_ref
                or existing.precondition != selection.precondition
                or existing.native_path != selection.native_path
            ):
                raise BindingError("Selection ID collided with different file facts")
            selection = existing
        else:
            self._selections[selection.selection_id] = selection
        return {
            "selection": selection.to_public_dict(),
            "text": text,
            "utf8_bytes": bytes_count,
            "sha256": digest,
        }

    def observe_file_edit_artifacts(
        self,
        request: FileTransactionRequest,
        *,
        stage_ref: str,
        backup_ref: str,
        undo_id: str | None = None,
    ) -> dict[str, object]:
        if (
            not isinstance(request, FileTransactionRequest)
            or request.operation != "edit"
            or request.destination is not None
        ):
            raise BindingError("Edit artifact observation request is invalid")
        try:
            root = self._roots[request.source.root_id]
        except KeyError as exc:
            raise BindingError("Unknown edit artifact root") from exc
        if root.binding_digest != request.source.root_binding_digest:
            raise BindingError("Edit artifact root binding changed")
        lineage_id = request.transaction_id if undo_id is None else _stable_id(
            undo_id, "Undo ID"
        )
        token = hashlib.sha256(lineage_id.encode("utf-8")).hexdigest()[:32]
        parent_ref, _, _ = request.source.document_ref.rpartition("/")
        prefix = f"{parent_ref}/" if parent_ref else ""
        kind = "edit" if undo_id is None else "undo"
        expected_stage = f"{prefix}.herizon-{kind}-stage-{token}.tmp"
        expected_backup = f"{prefix}.herizon-{kind}-backup-{token}.tmp"
        if (
            _clean_document_ref(stage_ref) != expected_stage
            or _clean_document_ref(backup_ref) != expected_backup
        ):
            raise BindingError("Edit artifact references are not deterministic siblings")

        def observe(reference: str) -> dict[str, object] | None:
            measured = _read_exact_registered(
                root.native_path, root.file_identity, reference, missing_ok=True
            )
            if measured is None:
                return None
            content, bytes_count, mtime_ns, identity = measured
            return {
                "sha256": hashlib.sha256(content).hexdigest(),
                "bytes": bytes_count,
                "mtime_ns": mtime_ns,
                "file_identity": identity,
            }

        first = {
            "source": observe(request.source.document_ref),
            "destination": None,
            "staged": observe(expected_stage),
            "backup": observe(expected_backup),
        }
        second = {
            "source": observe(request.source.document_ref),
            "destination": None,
            "staged": observe(expected_stage),
            "backup": observe(expected_backup),
        }
        if first != second:
            raise BindingError("Edit artifacts changed during observation")
        return first

    def build_action(
        self,
        *,
        task_id: str,
        action_id: str,
        request_key: str,
        requester_kind: str,
        requester_id: str,
        authority_reference: str,
        selection_id: str,
        app_id: str,
        timeout_ms: int,
    ) -> ActionRequest:
        try:
            selection = self._selections[selection_id]
        except KeyError as exc:
            raise BindingError("Unknown file selection") from exc
        try:
            app = self._applications[app_id]
        except KeyError as exc:
            raise BindingError("Unknown registered application") from exc
        if Path(selection.document_ref).suffix.lower() not in app.supported_extensions:
            raise BindingError("Selected document extension is not registered for this application")
        return parse_action_request({
            "schema_version": ACTION_SCHEMA_VERSION,
            "action_id": action_id,
            "task_id": task_id,
            "request_key": request_key,
            "capability_id": "files.open",
            "requester": {"kind": requester_kind, "id": requester_id},
            "authority": {
                "reference": authority_reference,
                "root_id": selection.root_id,
                "effect": "read_open",
            },
            "target": {
                "root_id": selection.root_id,
                "root_binding_digest": selection.root_binding_digest,
                "document_ref": selection.document_ref,
                "selection_id": selection.selection_id,
                "app_id": app.app_id,
                "app_binding_digest": app.binding_digest,
                "executable_sha256": app.executable_sha256,
            },
            "precondition": selection.precondition,
            "timeout_ms": timeout_ms,
        })

    def preflight(self, *, selection_id: str, app_id: str) -> dict[str, object]:
        try:
            selection = self._selections[selection_id]
        except KeyError as exc:
            raise BindingError("Unknown file selection") from exc
        try:
            root = self._roots[selection.root_id]
        except KeyError as exc:
            raise BindingError("Unknown registered root for selection") from exc
        try:
            app = self._applications[app_id]
        except KeyError as exc:
            raise BindingError("Unknown registered application") from exc
        if Path(selection.document_ref).suffix.lower() not in app.supported_extensions:
            raise BindingError("Selected document extension is not registered for this application")
        current = self.select_file(root_id=root.root_id, document_ref=selection.document_ref)
        if (
            current.file_identity != selection.file_identity
            or current.sha256 != selection.sha256
            or current.bytes != selection.bytes
            or current.mtime_ns != selection.mtime_ns
        ):
            raise BindingError("Selected document precondition changed before preparation")
        executable_sha256, _, _, _ = _stable_file(app.executable_path)
        if executable_sha256 != app.executable_sha256:
            raise BindingError("Registered executable changed before preparation")
        signature = self._signature_verifier(app.executable_path) if self._signature_verifier else {}
        if signature.get("status") != "valid" or signature.get("signer") != app.signer:
            raise BindingError("Registered executable signature changed before preparation")
        return {
            "root_id": root.root_id,
            "root_path": str(root.native_path),
            "selection_id": selection.selection_id,
            "app_id": app.app_id,
        }

    def authorize_action(self, action: ActionRequest) -> None:
        try:
            root = self._roots[action.target.root_id]
        except KeyError as exc:
            raise BindingError("Unknown registered root") from exc
        if action.authority.root_id != root.root_id:
            raise BindingError("Action authority does not match the registered root")
        current_root_identity = _file_identity(root.native_path.stat())
        if (
            action.target.root_binding_digest != root.binding_digest
            or current_root_identity != root.file_identity
        ):
            raise BindingError("Registered root binding changed")
        try:
            selection = self._selections[action.target.selection_id]
        except KeyError as exc:
            raise BindingError("Unknown file selection") from exc
        if (
            selection.root_id != root.root_id
            or selection.root_binding_digest != root.binding_digest
            or selection.document_ref != action.target.document_ref
        ):
            raise BindingError("Selected document identity changed")
        try:
            app = self._applications[action.target.app_id]
        except KeyError as exc:
            raise BindingError("Unknown registered application") from exc
        if action.target.app_binding_digest != app.binding_digest:
            raise BindingError("Registered application binding changed")
        if action.target.executable_sha256 != app.executable_sha256:
            raise BindingError("Expected executable digest changed")
        if Path(selection.document_ref).suffix.lower() not in app.supported_extensions:
            raise BindingError("Selected document extension is not registered for this application")
        current = self.select_file(root_id=root.root_id, document_ref=selection.document_ref)
        if current.file_identity != action.precondition.file_identity:
            raise BindingError("Selected file identity changed")
        if (
            current.sha256 != action.precondition.sha256
            or current.bytes != action.precondition.bytes
            or current.mtime_ns != action.precondition.mtime_ns
        ):
            raise BindingError("Selected document digest, size, or mtime precondition changed")
        executable_sha256, _, _, _ = _stable_file(app.executable_path)
        if executable_sha256 != action.target.executable_sha256:
            raise BindingError("Registered executable changed")
        signature = self._signature_verifier(app.executable_path) if self._signature_verifier else {}
        if signature.get("status") != "valid" or signature.get("signer") != app.signer:
            raise BindingError("Registered executable signature changed")

    def execution_grant(
        self, action: ActionRequest, *, issued_at: datetime | None = None
    ) -> dict[str, object]:
        self.authorize_action(action)
        selection = self._selections[action.target.selection_id]
        app = self._applications[action.target.app_id]
        issued = issued_at or _utc_now()
        return {
            "schema_version": "herizon.execution-grant/v1",
            "request": action.to_public_dict(),
            "request_digest": action.digest,
            "root_path": str(self._roots[action.target.root_id].native_path),
            "document_path": str(selection.native_path),
            "executable_path": str(app.executable_path),
            "executable_sha256": app.executable_sha256,
            "executable_precondition": app.executable_precondition,
            "root_binding_digest": selection.root_binding_digest,
            "app_binding_digest": app.binding_digest,
            "issued_at": _stamp(issued),
            "expires_at": _stamp(issued + timedelta(milliseconds=action.timeout_ms)),
        }

    def file_transaction_context(
        self,
        *,
        source_selection_id: str,
        destination_root_id: str,
        destination_document_ref: str,
        destination_policy: str = "refuse",
    ) -> dict[str, object]:
        try:
            source = self._selections[source_selection_id]
            source_root = self._roots[source.root_id]
            destination_root = self._roots[destination_root_id]
        except KeyError as exc:
            raise BindingError("Unknown file transaction selection or root") from exc
        self.authorize_file_source(source)
        destination_ref = _clean_document_ref(destination_document_ref)
        destination_parent = destination_root.native_path.joinpath(
            *destination_ref.split("/")[:-1]
        )
        try:
            destination_parent = destination_parent.resolve(strict=True)
            destination_parent.relative_to(destination_root.native_path)
        except (OSError, ValueError) as exc:
            raise BindingError("File transaction destination parent is unavailable") from exc
        if not destination_parent.is_dir():
            raise BindingError("File transaction destination parent is not a directory")
        _assert_no_reparse(destination_parent, stop=destination_root.native_path)
        current_root_identity = _file_identity(destination_root.native_path.stat())
        if current_root_identity != destination_root.file_identity:
            raise BindingError("Destination root binding changed")
        destination_path = destination_parent / destination_ref.split("/")[-1]
        if destination_policy not in {"refuse", "replace"}:
            raise BindingError("File transaction destination policy is invalid")
        try:
            measured_destination = _read_exact_registered(
                destination_root.native_path,
                destination_root.file_identity,
                destination_ref,
                missing_ok=True,
                maximum_bytes=1_048_576,
            )
        except BindingError as exc:
            if "exceeds" in str(exc):
                raise BindingError(
                    "File transaction destination exceeds the 1 MiB checkpoint bound"
                ) from exc
            raise BindingError(
                f"File transaction destination measurement failed: {exc}"
            ) from exc
        if destination_policy == "refuse" and measured_destination is not None:
            raise BindingError("File transaction destination already exists")
        if destination_policy == "replace" and measured_destination is None:
            raise BindingError("File transaction replace destination does not exist")
        destination_precondition = (
            {"kind": "absent"}
            if measured_destination is None
            else {
                "kind": "present",
                "file": {
                    "sha256": hashlib.sha256(measured_destination[0]).hexdigest(),
                    "bytes": measured_destination[1],
                    "mtime_ns": measured_destination[2],
                    "file_identity": measured_destination[3],
                },
            }
        )
        return {
            "source": source,
            "source_root": source_root,
            "destination_root": destination_root,
            "destination_document_ref": destination_ref,
            "source_path": source.native_path,
            "destination_path": destination_path,
            "destination_policy": destination_policy,
            "destination_precondition": destination_precondition,
            "source_components": _component_bindings(
                source_root.native_path, source.document_ref, include_leaf=True
            ),
            "destination_components": _component_bindings(
                destination_root.native_path, destination_ref, include_leaf=False
            ),
        }

    def file_edit_context(self, *, source_selection_id: str) -> dict[str, object]:
        try:
            source = self._selections[source_selection_id]
            source_root = self._roots[source.root_id]
        except KeyError as exc:
            raise BindingError("Unknown file edit selection or root") from exc
        self.authorize_file_source(source)
        return {
            "source": source,
            "source_root": source_root,
            "source_path": source.native_path,
            "source_components": _component_bindings(
                source_root.native_path, source.document_ref, include_leaf=True
            ),
        }

    def remeasure_file_transaction_context(
        self, request: FileTransactionRequest
    ) -> dict[str, object]:
        """Rebuild transient selection state from one durable prepared request."""
        if not isinstance(request, FileTransactionRequest):
            raise BindingError("File transaction request is invalid")
        try:
            source_root = self._roots[request.source.root_id]
        except KeyError as exc:
            raise BindingError("Unknown durable file transaction root") from exc
        if source_root.binding_digest != request.source.root_binding_digest:
            raise BindingError("Durable file transaction root binding changed")
        measured = self.select_file(
            root_id=request.source.root_id,
            document_ref=request.source.document_ref,
        )
        if (
            measured.selection_id != request.source.selection_id
            or measured.precondition != request.source.precondition.to_public_dict()
        ):
            raise BindingError("Durable file transaction source precondition changed")
        if request.operation == "edit":
            return self.file_edit_context(source_selection_id=measured.selection_id)
        try:
            destination_root = self._roots[request.destination.root_id]
        except KeyError as exc:
            raise BindingError("Unknown durable file transaction root") from exc
        if destination_root.binding_digest != request.destination.root_binding_digest:
            raise BindingError("Durable file transaction root binding changed")
        return self.file_transaction_context(
            source_selection_id=measured.selection_id,
            destination_root_id=request.destination.root_id,
            destination_document_ref=request.destination.document_ref,
            destination_policy=request.destination.policy,
        )

    def authorize_file_source(self, selection: FileSelection) -> None:
        try:
            root = self._roots[selection.root_id]
            durable = self._selections[selection.selection_id]
        except KeyError as exc:
            raise BindingError("Unknown file transaction source") from exc
        if durable != selection or selection.root_binding_digest != root.binding_digest:
            raise BindingError("File transaction source binding changed")
        if _file_identity(root.native_path.stat()) != root.file_identity:
            raise BindingError("File transaction source root binding changed")
        current = self.select_file(
            root_id=selection.root_id, document_ref=selection.document_ref
        )
        if current.precondition != selection.precondition:
            raise BindingError("File transaction source precondition changed")

    def build_file_transaction(
        self,
        *,
        task_id: str,
        transaction_id: str,
        request_key: str,
        requester_kind: str,
        requester_id: str,
        authority_reference: str,
        operation: str,
        context: Mapping[str, object],
        timeout_ms: int,
    ) -> FileTransactionRequest:
        source = context["source"]
        source_root = context["source_root"]
        destination_root = context.get("destination_root")
        if not isinstance(source_root, RootBinding) or (
            operation != "edit" and not isinstance(destination_root, RootBinding)
        ):
            raise BindingError("File transaction root context is invalid")
        if not isinstance(source, FileSelection):
            raise BindingError("File transaction source context is invalid")
        root_ids = [source.root_id]
        if destination_root is not None and destination_root.root_id != source.root_id:
            root_ids.append(destination_root.root_id)
        return parse_file_transaction_request({
            "schema_version": "herizon.files.transaction/v1",
            "transaction_id": transaction_id,
            "task_id": task_id,
            "request_key": request_key,
            "capability_id": "files.transaction",
            "requester": {"kind": requester_kind, "id": requester_id},
            "authority": {
                "reference": authority_reference,
                "root_ids": root_ids,
                "effect": "write_files",
            },
            "operation": operation,
            "source": {
                "root_id": source.root_id,
                "root_binding_digest": source.root_binding_digest,
                "document_ref": source.document_ref,
                "selection_id": source.selection_id,
                "precondition": source.precondition,
            },
            "destination": None if operation == "edit" else {
                "root_id": destination_root.root_id,
                "root_binding_digest": destination_root.binding_digest,
                "document_ref": context["destination_document_ref"],
                "policy": context["destination_policy"],
                "precondition": context["destination_precondition"],
            },
            "edit": context.get("edit") if operation == "edit" else None,
            "timeout_ms": timeout_ms,
        })

    def file_transaction_execution_grant(
        self,
        request: FileTransactionRequest,
        context: Mapping[str, object],
        *,
        issued_at: datetime,
    ) -> dict[str, object]:
        roots = []
        root_keys = ("source_root",) if request.operation == "edit" else (
            "source_root", "destination_root",
        )
        for key in root_keys:
            root = context[key]
            if not isinstance(root, RootBinding):
                raise BindingError("File transaction root context is invalid")
            if not any(item["root_id"] == root.root_id for item in roots):
                roots.append({
                    "root_id": root.root_id,
                    "root_path": str(root.native_path),
                    "root_binding_digest": root.binding_digest,
                    "file_identity": root.file_identity,
                })
        move_mode = None
        if request.operation == "move":
            move_mode = _root_move_mode(
                context["source_root"], context["destination_root"]
            )
        return {
            "schema_version": "herizon.files.execution-grant/v1",
            "request": request.to_public_dict(),
            "request_digest": request.digest,
            "roots": roots,
            "source_path": str(context["source_path"]),
            "destination_path": (
                None if request.operation == "edit" else str(context["destination_path"])
            ),
            "source_components": context["source_components"],
            "destination_components": (
                [] if request.operation == "edit" else context["destination_components"]
            ),
            "move_mode": move_mode,
            "issued_at": _stamp(issued_at),
            "expires_at": _stamp(issued_at + timedelta(milliseconds=request.timeout_ms)),
        }

    def file_undo_execution_grant(
        self,
        undo: FileUndoRequest,
        request: FileTransactionRequest,
        applied_receipt: FileTransactionReceipt,
        *,
        issued_at: datetime,
        move_mode: str | None = None,
    ) -> dict[str, object]:
        """Bind undo to current roots and parent components without trusting leaf paths."""
        if not all((
            isinstance(undo, FileUndoRequest),
            isinstance(request, FileTransactionRequest),
            isinstance(applied_receipt, FileTransactionReceipt),
        )):
            raise BindingError("File undo grant lineage is invalid")
        if (
            request.operation not in {"edit", "copy", "move", "rename"}
            or (request.operation != "edit" and request.destination is None)
            or applied_receipt.effect_state != "applied"
            or undo.transaction_id != request.transaction_id
            or undo.task_id != request.task_id
        ):
            raise BindingError(
                "This native undo slice supports applied edit, copy, move, and rename"
            )
        roots = []
        root_bindings = [(request.source.root_id, request.source.root_binding_digest)]
        if request.destination is not None:
            root_bindings.append((
                request.destination.root_id, request.destination.root_binding_digest,
            ))
        for root_id, expected_digest in root_bindings:
            try:
                root = self._roots[root_id]
            except KeyError as exc:
                raise BindingError("Unknown durable file undo root") from exc
            if (
                root.binding_digest != expected_digest
                or _file_identity(root.native_path.stat()) != root.file_identity
            ):
                raise BindingError("Durable file undo root binding changed")
            if not any(item["root_id"] == root.root_id for item in roots):
                roots.append({
                    "root_id": root.root_id,
                    "root_path": str(root.native_path),
                    "root_binding_digest": root.binding_digest,
                    "file_identity": root.file_identity,
                })
        source_root = self._roots[request.source.root_id]
        destination_root = (
            None if request.destination is None else self._roots[request.destination.root_id]
        )
        expected_move_mode = (
            _root_move_mode(source_root, destination_root)
            if request.operation == "move" and destination_root is not None
            else None
        )
        if move_mode != expected_move_mode:
            raise BindingError("File undo move mode does not match registered root volumes")
        source_path = source_root.native_path.joinpath(
            *request.source.document_ref.split("/")
        )
        destination_path = None if request.destination is None else destination_root.native_path.joinpath(
            *request.destination.document_ref.split("/")
        )
        source_parent_components = _component_bindings(
            source_root.native_path, request.source.document_ref, include_leaf=False
        )
        destination_parent_components = [] if request.destination is None else _component_bindings(
            destination_root.native_path, request.destination.document_ref, include_leaf=False,
        )
        if request.destination is not None and request.destination.policy == "replace":
            self.observe_file_replace_artifacts(request, undo_id=undo.undo_id)
        return {
            "schema_version": "herizon.files.undo-execution-grant/v1",
            "undo": undo.to_public_dict(),
            "undo_digest": undo.digest,
            "request": request.to_public_dict(),
            "request_digest": request.digest,
            "applied_receipt": applied_receipt.to_public_dict(),
            "roots": roots,
            "source_path": str(source_path),
            "destination_path": None if destination_path is None else str(destination_path),
            "source_parent_components": source_parent_components,
            "destination_parent_components": destination_parent_components,
            "move_mode": move_mode,
            "issued_at": _stamp(issued_at),
            "expires_at": _stamp(
                issued_at + timedelta(milliseconds=undo.timeout_ms)
            ),
        }

    def observe_file_transaction_state(
        self, request: FileTransactionRequest
    ) -> dict[str, object]:
        """Read current leaf facts for reconciliation without retrying any effect."""
        if not isinstance(request, FileTransactionRequest):
            raise BindingError("File transaction reconciliation request is invalid")

        def root_for(root_id: str, expected_digest: str) -> RootBinding:
            try:
                root = self._roots[root_id]
            except KeyError as exc:
                raise BindingError("Unknown reconciliation root") from exc
            if (
                root.binding_digest != expected_digest
                or _file_identity(root.native_path.stat()) != root.file_identity
            ):
                raise BindingError("Reconciliation root binding changed")
            return root

        def observe(root: RootBinding, document_ref: str) -> dict[str, object] | None:
            _component_bindings(root.native_path, document_ref, include_leaf=False)
            path = root.native_path.joinpath(*document_ref.split("/"))
            try:
                info = path.lstat()
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise BindingError("Reconciliation target is unavailable") from exc
            if _is_reparse(path) or not stat.S_ISREG(info.st_mode):
                raise BindingError("Reconciliation target is not a regular file")
            if info.st_nlink != 1:
                raise BindingError("Reconciliation target has an unexpected hard link")
            sha256, bytes_count, mtime_ns, identity = _stable_file(path)
            return {
                "sha256": sha256,
                "bytes": bytes_count,
                "mtime_ns": mtime_ns,
                "file_identity": identity,
            }

        source_root = root_for(
            request.source.root_id, request.source.root_binding_digest
        )
        source = observe(source_root, request.source.document_ref)
        destination = None
        if request.destination is not None:
            destination_root = root_for(
                request.destination.root_id,
                request.destination.root_binding_digest,
            )
            destination = observe(
                destination_root, request.destination.document_ref
            )
        return {"source": source, "destination": destination}

    def observe_file_replace_artifacts(
        self, request: FileTransactionRequest, *, undo_id: str | None = None
    ) -> dict[str, object]:
        """Observe exact deterministic replace leaves through held, no-follow handles."""
        if (
            not isinstance(request, FileTransactionRequest)
            or request.operation not in {"copy", "move", "rename"}
            or request.destination is None
            or request.destination.policy != "replace"
        ):
            raise BindingError("Replace artifact observation requires a replace request")

        def root_for(root_id: str, digest: str) -> RootBinding:
            try:
                root = self._roots[root_id]
            except KeyError as exc:
                raise BindingError("Unknown replace observation root") from exc
            if (
                root.binding_digest != digest
                or _file_identity(root.native_path.stat()) != root.file_identity
            ):
                raise BindingError("Replace observation root binding changed")
            return root

        def observe(root: RootBinding, document_ref: str) -> dict[str, object] | None:
            measured = _read_exact_registered(
                root.native_path, root.file_identity, document_ref, missing_ok=True,
                maximum_bytes=1_048_576,
            )
            if measured is None:
                return None
            return {
                "sha256": hashlib.sha256(measured[0]).hexdigest(),
                "bytes": measured[1],
                "mtime_ns": measured[2],
                "file_identity": measured[3],
            }

        source_root = root_for(
            request.source.root_id, request.source.root_binding_digest
        )
        destination_root = root_for(
            request.destination.root_id, request.destination.root_binding_digest
        )
        destination_parent, separator, _ = request.destination.document_ref.rpartition("/")
        transaction_token = hashlib.sha256(
            request.transaction_id.encode("utf-8")
        ).hexdigest()[:32]
        stage_leaf = f".herizon-replace-stage-{transaction_token}.tmp"
        backup_leaf = f".herizon-replace-backup-{transaction_token}.tmp"
        stage_ref = f"{destination_parent}/{stage_leaf}" if separator else stage_leaf
        backup_ref = f"{destination_parent}/{backup_leaf}" if separator else backup_leaf
        observation = {
            "source": observe(source_root, request.source.document_ref),
            "destination": observe(destination_root, request.destination.document_ref),
            "staged": observe(destination_root, stage_ref),
            "backup": observe(destination_root, backup_ref),
            "quarantine": None,
        }
        if undo_id is not None:
            undo_token = hashlib.sha256(undo_id.encode("utf-8")).hexdigest()[:32]
            quarantine_leaf = f".herizon-replace-undo-{undo_token}.tmp"
            quarantine_ref = (
                f"{destination_parent}/{quarantine_leaf}" if separator
                else quarantine_leaf
            )
            observation["quarantine"] = observe(destination_root, quarantine_ref)
            if request.operation == "move":
                source_parent, source_separator, _ = request.source.document_ref.rpartition("/")
                undo_stage_leaf = f".herizon-undo-stage-{undo_token}.tmp"
                undo_stage_ref = (
                    f"{source_parent}/{undo_stage_leaf}"
                    if source_separator else undo_stage_leaf
                )
                observation["staged"] = observe(source_root, undo_stage_ref)
        return observation

    def file_recovery_context(
        self,
        request: FileTransactionRequest,
        *,
        recovery_id: str,
        mode: str,
        undo_id: str | None = None,
        expected_state: dict | None = None,
    ) -> dict[str, object]:
        """Bind and observe every exact transaction/recovery role without following links."""
        if not isinstance(request, FileTransactionRequest):
            raise BindingError("File recovery request is invalid")
        if mode not in {"apply", "undo"} or (mode == "undo") != (undo_id is not None):
            raise BindingError("File recovery mode lineage is invalid")
        recovery_id = _stable_id(recovery_id, "Recovery ID")
        expected_state = expected_state if isinstance(expected_state, dict) else {}

        def root_for(root_id: str, binding_digest: str):
            try:
                root = self._roots[root_id]
            except KeyError as exc:
                raise BindingError("Unknown file recovery root") from exc
            if root.binding_digest != binding_digest or _file_identity(root.native_path.stat()) != root.file_identity:
                raise BindingError("File recovery root binding changed")
            return root

        source_root = root_for(request.source.root_id, request.source.root_binding_digest)
        destination_root = None
        if request.destination is not None:
            destination_root = root_for(
                request.destination.root_id, request.destination.root_binding_digest
            )
        source_parent, source_separator, _ = request.source.document_ref.rpartition("/")
        source_prefix = f"{source_parent}/" if source_separator else ""
        destination_parent = ""
        destination_prefix = ""
        if request.destination is not None:
            destination_parent, destination_separator, _ = request.destination.document_ref.rpartition("/")
            destination_prefix = f"{destination_parent}/" if destination_separator else ""
        transaction_token = hashlib.sha256(request.transaction_id.encode("utf-8")).hexdigest()[:32]
        undo_token = None if undo_id is None else hashlib.sha256(
            _stable_id(undo_id, "Undo ID").encode("utf-8")
        ).hexdigest()[:32]
        specs: dict[str, tuple[RootBinding, str] | None] = {
            "source": (source_root, request.source.document_ref),
            "destination": None if request.destination is None else (
                destination_root, request.destination.document_ref
            ),
            "stage": None,
            "backup": None,
            "quarantine": None,
        }
        if request.operation == "edit":
            token = transaction_token if mode == "apply" else undo_token
            kind = "edit" if mode == "apply" else "undo"
            specs["stage"] = (source_root, f"{source_prefix}.herizon-{kind}-stage-{token}.tmp")
            specs["backup"] = (source_root, f"{source_prefix}.herizon-{kind}-backup-{token}.tmp")
        elif request.destination is not None and request.destination.policy == "replace":
            specs["backup"] = (
                destination_root,
                f"{destination_prefix}.herizon-replace-backup-{transaction_token}.tmp",
            )
            if mode == "apply":
                specs["stage"] = (
                    destination_root,
                    f"{destination_prefix}.herizon-replace-stage-{transaction_token}.tmp",
                )
            elif request.operation == "move":
                specs["stage"] = (
                    source_root, f"{source_prefix}.herizon-undo-stage-{undo_token}.tmp"
                )
            if mode == "undo" and expected_state.get("quarantine") is not None:
                specs["quarantine"] = (
                    destination_root,
                    f"{destination_prefix}.herizon-replace-undo-{undo_token}.tmp",
                )
        elif mode == "undo" and request.operation == "move":
            specs["stage"] = (
                source_root, f"{source_prefix}.herizon-undo-stage-{undo_token}.tmp"
            )
        elif (
            mode == "apply" and request.operation in {"copy", "move"}
            and request.destination is not None
        ):
            specs["stage"] = (
                destination_root,
                f"{destination_prefix}.herizon-copy-stage-{transaction_token}.tmp",
            )
        if (
            request.operation == "move" and destination_root is not None
            and _root_move_mode(source_root, destination_root) == "saga"
            and expected_state.get("stage") is None
        ):
            recovery_stage_leaf = (
                f".herizon-recovery-stage-"
                f"{hashlib.sha256(recovery_id.encode('utf-8')).hexdigest()[:32]}.tmp"
            )
            if mode == "apply" and expected_state.get("source") is None:
                specs["stage"] = (source_root, f"{source_prefix}{recovery_stage_leaf}")
            elif mode == "undo" and expected_state.get("destination") is None:
                specs["stage"] = (
                    destination_root, f"{destination_prefix}{recovery_stage_leaf}"
                )

        def observe(spec):
            if spec is None:
                return None
            root, reference = spec
            if reference is None:
                return None
            measured = _read_exact_registered(
                root.native_path, root.file_identity, reference, missing_ok=True,
                maximum_bytes=1_048_576,
            )
            if measured is None:
                return None
            content, count, mtime_ns, identity = measured
            return {
                "sha256": hashlib.sha256(content).hexdigest(),
                "bytes": count,
                "mtime_ns": mtime_ns,
                "file_identity": identity,
            }

        if specs["quarantine"] is None:
            scratch_root = destination_root or source_root
            scratch_prefix = destination_prefix if destination_root is not None else source_prefix
            specs["quarantine"] = (
                scratch_root,
                f"{scratch_prefix}.herizon-recovery-"
                f"{hashlib.sha256(recovery_id.encode('utf-8')).hexdigest()[:32]}.tmp",
            )

        expected_quarantine_ref = specs["quarantine"][1]
        checked_parents = set()
        for root, prefix in ((source_root, source_prefix), (destination_root, destination_prefix)):
            if root is None or (root.root_id, prefix) in checked_parents:
                continue
            checked_parents.add((root.root_id, prefix))
            parent_path = root.native_path.joinpath(*([p for p in prefix.rstrip("/").split("/") if p]))
            try:
                recovery_names = [entry.name for entry in os.scandir(parent_path)
                                  if entry.name.startswith(".herizon-recovery-") and entry.name.endswith(".tmp")]
            except OSError as exc:
                raise BindingError("File recovery artifact directory is unavailable") from exc
            for name in recovery_names:
                reference = f"{prefix}{name}"
                if reference != expected_quarantine_ref:
                    raise BindingError("Foreign file recovery artifact is present")

        def snapshot():
            return {role: observe(spec) for role, spec in specs.items()}

        first = snapshot()
        second = snapshot()
        if first != second:
            raise BindingError("File recovery roles changed during observation")

        def binding(spec):
            if spec is None:
                return None
            root, reference = spec
            parents = _component_bindings(
                root.native_path, reference, include_leaf=False
            )
            return {
                "root_id": root.root_id,
                "document_ref": reference,
                "native_path": str(root.native_path.joinpath(*reference.split("/"))),
                "parent_components": parents,
            }

        return {
            "roots": [{
                "root_id": root.root_id, "root_path": str(root.native_path),
                "root_binding_digest": root.binding_digest, "file_identity": root.file_identity,
            } for root in dict.fromkeys(
                [source_root, *([] if destination_root is None else [destination_root])]
            )],
            "bindings": {role: binding(spec) for role, spec in specs.items()},
            "initial_state": first,
        }

    def file_recovery_execution_grant(
        self, recovery: dict, *, issued_at: datetime | None = None, timeout_ms: int
    ) -> dict[str, object]:
        """Issue a bounded native grant from one immutable durable recovery record."""
        if not isinstance(recovery, dict):
            raise BindingError("File recovery record is invalid")
        issued_at = issued_at or _utc_now()
        digest = file_recovery_record_digest(recovery)
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 1 <= timeout_ms <= 60_000:
            raise BindingError("File recovery timeout is invalid")
        return {
            "schema_version": "herizon.files.recovery-execution-grant/v1",
            **{key: recovery[key] for key in (
                "recovery_id", "task_id", "transaction_id", "request_digest",
                "undo_digest", "mode", "intent", "operation", "destination_policy",
                "move_mode", "anchor_digest",
            )},
            "recovery_digest": digest,
            "roots": recovery["roots"],
            "bindings": recovery["bindings"],
            "initial_state": recovery["initial_state"],
            "target_state": recovery["target_state"],
            "steps": recovery["steps"],
            "issued_at": _stamp(issued_at),
            "expires_at": _stamp(issued_at + timedelta(milliseconds=timeout_ms)),
        }

    def has_root(self, root_id: str) -> bool:
        return isinstance(root_id, str) and root_id in self._roots

    def compatible_applications(self, selection_id: str) -> list[dict[str, object]]:
        try:
            selection = self._selections[selection_id]
        except KeyError as exc:
            raise BindingError("Unknown file selection") from exc
        extension = Path(selection.document_ref).suffix.lower()
        return [
            self._applications[key].to_public_dict()
            for key in sorted(self._applications, key=str.casefold)
            if extension in self._applications[key].supported_extensions
        ]

    def public_inventory(self) -> dict[str, object]:
        return {
            "roots": [
                self._roots[key].to_public_dict()
                for key in sorted(self._roots, key=str.casefold)
            ],
            "applications": [
                self._applications[key].to_public_dict()
                for key in sorted(self._applications, key=str.casefold)
            ],
            "coverage": "explicit_bindings_only",
        }


__all__ = [
    "ApplicationBinding",
    "BindingError",
    "FileSelection",
    "RootBinding",
    "WindowsBindingRegistry",
]
