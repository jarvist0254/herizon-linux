from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import secrets
import stat


MAX_CHECKPOINT_BYTES = 1_048_576
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class FileCheckpointError(ValueError):
    """Raised when private checkpoint bytes cannot be stored or proved exact."""


def _is_reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _canonical_windows_path(value: str | Path) -> str:
    result = str(value)
    if result.startswith("\\\\?\\UNC\\"):
        result = "\\\\" + result[8:]
    elif result.startswith("\\\\?\\"):
        result = result[4:]
    return os.path.normcase(os.path.normpath(os.path.abspath(result)))


def _windows_path_handle(
    path: Path, *, directory: bool, write: bool = False, create_new: bool = False
) -> int:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    flags = 0x00200000  # FILE_FLAG_OPEN_REPARSE_POINT
    if directory:
        flags |= 0x02000000  # FILE_FLAG_BACKUP_SEMANTICS
    else:
        flags |= 0x00000080  # FILE_ATTRIBUTE_NORMAL
    desired_access = (
        0x40000000 if write  # GENERIC_WRITE
        else 0x80000000 if directory  # GENERIC_READ also blocks parent rename
        else 0x80000000  # GENERIC_READ
    )
    handle = create_file(
        str(path),
        desired_access,
        0x00000003 if directory else 0x00000001,
        # Directory traversal may write children, but no handle shares deletion.
        # Leaf handles deny both concurrent write and delete opens.
        None,
        1 if create_new else 3,  # CREATE_NEW | OPEN_EXISTING
        flags,
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle == invalid_handle:
        code = ctypes.get_last_error()
        if create_new and code in {80, 183}:
            raise FileExistsError(code, "Checkpoint path already exists", str(path))
        raise OSError(code, "Checkpoint handle could not be opened", str(path))
    return int(handle)


def _close_windows_handle(handle: int) -> None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    close_handle(handle)


def _windows_handle_attributes(handle: int) -> int:
    import ctypes
    from ctypes import wintypes

    class ByHandleFileInformation(ctypes.Structure):
        _fields_ = (
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_information = kernel32.GetFileInformationByHandle
    get_information.argtypes = (wintypes.HANDLE, ctypes.POINTER(ByHandleFileInformation))
    get_information.restype = wintypes.BOOL
    information = ByHandleFileInformation()
    if not get_information(handle, ctypes.byref(information)):
        raise OSError(ctypes.get_last_error(), "Checkpoint handle attributes are unavailable")
    return int(information.dwFileAttributes)


def _windows_handle_path(handle: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_final_path = kernel32.GetFinalPathNameByHandleW
    get_final_path.argtypes = (
        wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
    )
    get_final_path.restype = wintypes.DWORD
    size = get_final_path(handle, None, 0, 0)
    if size == 0:
        raise OSError(ctypes.get_last_error(), "Checkpoint handle path is unavailable")
    buffer = ctypes.create_unicode_buffer(size + 1)
    written = get_final_path(handle, buffer, len(buffer), 0)
    if written == 0 or written >= len(buffer):
        raise OSError(ctypes.get_last_error(), "Checkpoint handle path is unavailable")
    return _canonical_windows_path(buffer.value)


def _validate_windows_handle(handle: int, expected: Path, *, directory: bool) -> None:
    attributes = _windows_handle_attributes(handle)
    if attributes & 0x00000400:  # FILE_ATTRIBUTE_REPARSE_POINT
        raise FileCheckpointError("Checkpoint path contains a reparse point")
    if bool(attributes & 0x00000010) is not directory:  # FILE_ATTRIBUTE_DIRECTORY
        raise FileCheckpointError("Checkpoint path has an unexpected object type")
    if _windows_handle_path(handle) != _canonical_windows_path(expected):
        raise FileCheckpointError("Checkpoint handle escaped its private vault")


@contextmanager
def _locked_windows_directory_chain(directory: Path):
    handles: list[int] = []
    try:
        current = Path(directory.anchor)
        components = [current]
        for part in directory.parts[1:]:
            components.append(components[-1] / part)
        for current in components:
            handle = _windows_path_handle(current, directory=True)
            try:
                _validate_windows_handle(handle, current, directory=True)
            except Exception:
                _close_windows_handle(handle)
                raise
            handles.append(handle)
        yield handles[-1]
    finally:
        for handle in reversed(handles):
            _close_windows_handle(handle)


def _open_write_descriptor(path: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    if os.name != "nt":
        flags |= getattr(os, "O_NOFOLLOW", 0)
        return os.open(path, flags, 0o600)

    import msvcrt

    handle = _windows_path_handle(path, directory=False, write=True, create_new=True)
    try:
        _validate_windows_handle(handle, path, directory=False)
        return msvcrt.open_osfhandle(
            handle, os.O_WRONLY | getattr(os, "O_BINARY", 0)
        )
    except Exception:
        _close_windows_handle(handle)
        raise


def _open_read_descriptor(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if os.name != "nt":
        flags |= getattr(os, "O_NOFOLLOW", 0)
        return os.open(path, flags)

    # os.open follows Windows reparse points. Open the reparse point itself so
    # the subsequent fstat is tied to the object whose handle we retain.
    import msvcrt

    handle = _windows_path_handle(path, directory=False)
    try:
        _validate_windows_handle(handle, path, directory=False)
        return msvcrt.open_osfhandle(
            int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0)
        )
    except Exception:
        _close_windows_handle(handle)
        raise


class FileCheckpointVault:
    """Own opaque checkpoint locations and verify bytes on every read or replay."""

    def __init__(self, root: Path):
        path = Path(root)
        if not path.is_absolute():
            raise FileCheckpointError("Checkpoint vault root must be absolute")
        path.mkdir(parents=True, exist_ok=True)
        resolved = path.resolve(strict=True)
        if (
            not resolved.is_dir()
            or _is_reparse(resolved)
            or (
                _canonical_windows_path(path.absolute())
                != _canonical_windows_path(resolved)
                if os.name == "nt"
                else path.absolute() != resolved
            )
        ):
            raise FileCheckpointError(
                "Checkpoint vault root must be a real private directory"
            )
        if os.name == "nt":
            try:
                with _locked_windows_directory_chain(resolved):
                    pass
            except (FileCheckpointError, OSError) as exc:
                raise FileCheckpointError(
                    "Checkpoint vault root must be a real private directory"
                ) from exc
        self.root = resolved

    @staticmethod
    def _validate_identity(value: str, label: str) -> str:
        if not isinstance(value, str) or _ID.fullmatch(value) is None:
            raise FileCheckpointError(f"{label} is invalid")
        return value

    @staticmethod
    def _validate_digest(value: str, label: str) -> str:
        if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
            raise FileCheckpointError(f"{label} must be a lowercase SHA-256")
        return value

    def storage_ref(self, transaction_id: str, checkpoint_id: str) -> str:
        transaction = self._validate_identity(transaction_id, "Transaction ID")
        checkpoint = self._validate_identity(checkpoint_id, "Checkpoint ID")
        transaction_part = hashlib.sha256(transaction.encode("utf-8")).hexdigest()[:32]
        checkpoint_part = hashlib.sha256(checkpoint.encode("utf-8")).hexdigest()
        return f"{transaction_part}/{checkpoint_part}.bin"

    def store(
        self,
        *,
        transaction_id: str,
        checkpoint_id: str,
        content: bytes,
        expected_sha256: str,
        expected_bytes: int,
    ) -> tuple[str, str]:
        if not isinstance(content, bytes):
            raise FileCheckpointError("Checkpoint content must be bytes")
        if (
            isinstance(expected_bytes, bool)
            or not isinstance(expected_bytes, int)
            or not 0 <= expected_bytes <= MAX_CHECKPOINT_BYTES
            or len(content) != expected_bytes
        ):
            raise FileCheckpointError("Checkpoint byte count does not match")
        expected = self._validate_digest(expected_sha256, "Checkpoint digest")
        actual = _sha256_bytes(content)
        if actual != expected:
            raise FileCheckpointError("Checkpoint content digest does not match")
        storage_ref = self.storage_ref(transaction_id, checkpoint_id)
        target = self._resolve_storage_ref(storage_ref)
        try:
            if os.name == "nt":
                with _locked_windows_directory_chain(self.root):
                    target.parent.mkdir(mode=0o700, parents=False, exist_ok=True)
                    with _locked_windows_directory_chain(target.parent):
                        self._store_locked(target, content, storage_ref, expected, expected_bytes)
            else:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if _is_reparse(target.parent):
                    raise FileCheckpointError("Checkpoint storage parent is a reparse point")
                self._store_locked(target, content, storage_ref, expected, expected_bytes)
        except FileCheckpointError:
            raise
        except OSError as exc:
            raise FileCheckpointError("Checkpoint bytes could not be stored privately") from exc
        self.read_verified(
            storage_ref, expected_sha256=expected, expected_bytes=expected_bytes
        )
        return storage_ref, actual

    def _store_locked(
        self,
        target: Path,
        content: bytes,
        storage_ref: str,
        expected: str,
        expected_bytes: int,
    ) -> None:
        if target.exists():
            self.read_verified(
                storage_ref, expected_sha256=expected, expected_bytes=expected_bytes
            )
            return
        temporary = target.parent / f".{target.name}.{secrets.token_hex(12)}.tmp"
        descriptor = None
        try:
            descriptor = _open_write_descriptor(temporary)
            view = memoryview(content)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise FileCheckpointError("Checkpoint write did not advance")
                view = view[written:]
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = None
            try:
                os.link(temporary, target, follow_symlinks=False)
            except FileExistsError:
                pass
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def read_verified(
        self, storage_ref: str, *, expected_sha256: str, expected_bytes: int
    ) -> bytes:
        expected = self._validate_digest(expected_sha256, "Checkpoint digest")
        if (
            isinstance(expected_bytes, bool)
            or not isinstance(expected_bytes, int)
            or not 0 <= expected_bytes <= MAX_CHECKPOINT_BYTES
        ):
            raise FileCheckpointError("Checkpoint byte count is invalid")
        path = self._resolve_storage_ref(storage_ref)
        descriptor = None
        try:
            if os.name == "nt":
                with _locked_windows_directory_chain(path.parent):
                    descriptor, before, after, content = self._read_locked(
                        path, expected_bytes
                    )
                    os.close(descriptor)
                    descriptor = None
            else:
                if _is_reparse(path.parent) or _is_reparse(path):
                    raise FileCheckpointError("Checkpoint is a reparse point")
                descriptor, before, after, content = self._read_locked(
                    path, expected_bytes
                )
                os.close(descriptor)
                descriptor = None
        except FileCheckpointError:
            raise
        except OSError as exc:
            raise FileCheckpointError("Checkpoint bytes are unavailable") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
        if (
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        ):
            raise FileCheckpointError("Checkpoint changed while it was read")
        result = bytes(content)
        if len(result) != expected_bytes or _sha256_bytes(result) != expected:
            raise FileCheckpointError("Checkpoint bytes failed verification")
        return result

    @staticmethod
    def _read_locked(path: Path, expected_bytes: int):
        descriptor = _open_read_descriptor(path)
        try:
            before = os.fstat(descriptor)
            attributes = getattr(before, "st_file_attributes", 0)
            if (
                attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                or not stat.S_ISREG(before.st_mode)
            ):
                raise FileCheckpointError("Checkpoint is not a regular private file")
            if before.st_nlink != 1:
                raise FileCheckpointError("Checkpoint has an unexpected hard link")
            if before.st_size != expected_bytes:
                raise FileCheckpointError("Checkpoint bytes failed verification")
            content = bytearray()
            while len(content) <= expected_bytes:
                block = os.read(
                    descriptor,
                    min(65_536, expected_bytes + 1 - len(content)),
                )
                if not block:
                    break
                content.extend(block)
            after = os.fstat(descriptor)
            if after.st_nlink != 1:
                raise FileCheckpointError("Checkpoint has an unexpected hard link")
            return descriptor, before, after, content
        except Exception:
            os.close(descriptor)
            raise

    def _resolve_storage_ref(self, storage_ref: str) -> Path:
        if not isinstance(storage_ref, str) or not storage_ref or "\\" in storage_ref:
            raise FileCheckpointError("Checkpoint storage reference is invalid")
        pure = PurePosixPath(storage_ref)
        if (
            pure.is_absolute()
            or len(pure.parts) != 2
            or any(part in {"", ".", ".."} for part in pure.parts)
            or re.fullmatch(r"[0-9a-f]{32}", pure.parts[0]) is None
            or re.fullmatch(r"[0-9a-f]{64}\.bin", pure.parts[1]) is None
        ):
            raise FileCheckpointError("Checkpoint storage reference is invalid")
        path = self.root.joinpath(*pure.parts)
        try:
            path.relative_to(self.root)
        except ValueError as exc:
            raise FileCheckpointError("Checkpoint escaped its private vault") from exc
        return path


__all__ = [
    "FileCheckpointError",
    "FileCheckpointVault",
    "MAX_CHECKPOINT_BYTES",
]
