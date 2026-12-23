"""Fail-closed typed storage actions backed by UDisks2.

The broker integration point is deliberately narrow: a root-registered broker
must implement ``dispatch_storage(proposal, effect)`` and invoke ``effect`` only
after its own typed confirmation and authorization checks. There is no default
allow path, shell, sudo, or model-supplied block path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from typing import Callable, Mapping, Protocol

from li.os_assistance_protocol import DeviceView, Proposal, Receipt, TargetIdentity


_BLOCK_IFACE = "org.freedesktop.UDisks2.Block"
_FS_IFACE = "org.freedesktop.UDisks2.Filesystem"
_DRIVE_IFACE = "org.freedesktop.UDisks2.Drive"
_OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
_UDisks_ROOT = "/org/freedesktop/UDisks2"
_DEVICE_ID_RE = re.compile(r"^udisks-[0-9a-f]{32}$")
_SUPPORTED_FILESYSTEMS = frozenset({"ext4", "vfat", "exfat", "ntfs", "iso9660"})
# Mount locations that must never be unmounted by an assisted action, even if a
# backend reports the owning device as neither system nor boot.
_PROTECTED_MOUNTS = frozenset({"/", "/boot", "/boot/efi"})
_PROPOSAL_TTL = 60.0
_BUSCTL_PATH = "/usr/bin/busctl"
_OBJECT_MANAGER_JSON_SIGNATURE = "a{oa{sa{sv}}}"
_MAX_BUSCTL_OUTPUT_BYTES = 4 * 1024 * 1024
_MAX_BUSCTL_STDERR_BYTES = 64 * 1024
_BUSCTL_READ_CHUNK_BYTES = 16 * 1024
_BUSCTL_KILL_WAIT_SECONDS = 0.5
_BUSCTL_READER_JOIN_SECONDS = 0.25
_MAX_BUSCTL_OBJECTS = 4096
_MAX_BUSCTL_INTERFACES_PER_OBJECT = 64
_MAX_BUSCTL_PROPERTIES_PER_INTERFACE = 512
_MAX_BUSCTL_TEXT_BYTES = 4096

_BUSCTL_RELEVANT_PROPERTIES = {
    _BLOCK_IFACE: {
        "Device": "ay", "DeviceNumber": "t", "Drive": "o",
        "IdType": "s", "IdUUID": "s", "IdLabel": "s", "CryptoBackingDevice": "o",
    },
    _FS_IFACE: {"MountPoints": "aay"},
    _DRIVE_IFACE: {
        "Serial": "s", "Model": "s", "Vendor": "s", "ConnectionBus": "s",
        "Media": "s", "Ejectable": "b", "MediaAvailable": "b", "Removable": "b",
    },
}


class StorageError(RuntimeError):
    """A sanitized storage-action failure."""


class StorageBroker(Protocol):
    def dispatch_storage(self, proposal: Proposal, effect: Callable[[], Receipt]) -> Receipt | None:
        """Authorize a registered storage capability, then optionally run effect."""


class StorageProtection:
    """Identify devices containing current root, boot, or swap mounts."""

    def protected_devices(self) -> set[str]:
        protected: set[str] = set()
        mount_sources: set[str] = set()
        mount_rows: list[tuple[str, str]] = []
        try:
            with open("/proc/self/mountinfo", "r", encoding="utf-8") as stream:
                for line in stream:
                    fields = line.split()
                    separator = fields.index("-")
                    if separator + 2 < len(fields) and len(fields) > 4:
                        source = fields[separator + 2]
                        mountpoint = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
                        mount_rows.append((mountpoint, source))
                        if mountpoint in {"/", "/boot", "/boot/efi"}:
                            mount_sources.add(source)
        except (OSError, ValueError) as exc:
            raise StorageError("Cannot verify protected system mounts") from exc
        swap_paths: list[str] = []
        try:
            with open("/proc/swaps", "r", encoding="utf-8") as stream:
                next(stream, None)
                for line in stream:
                    fields = line.split()
                    if fields:
                        swap_path = fields[0]
                        if swap_path.startswith("/dev/"):
                            mount_sources.add(swap_path)
                        else:
                            swap_paths.append(swap_path)
        except OSError as exc:
            raise StorageError("Cannot verify swap devices") from exc
        for swap_path in swap_paths:
            ancestors = [row for row in mount_rows if swap_path == row[0] or swap_path.startswith(row[0].rstrip("/") + "/")]
            if not ancestors:
                raise StorageError("Cannot map a swap file to its backing device")
            mount_sources.add(max(ancestors, key=lambda row: len(row[0]))[1])
        for source in mount_sources:
            if not source.startswith("/dev/"):
                continue
            try:
                st = os.stat(source)
                dev = f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"
                protected.add(dev)
                current = f"/sys/dev/block/{dev}"
                while os.path.exists(current):
                    protected.add(os.path.basename(os.path.realpath(current)))
                    sysfs_dev = os.path.join(os.path.realpath(current), "dev")
                    try:
                        with open(sysfs_dev, "r", encoding="ascii") as device_file:
                            protected.add(device_file.read().strip())
                    except OSError:
                        pass
                    parent = os.path.dirname(os.path.realpath(current))
                    if parent == "/sys/devices" or not parent.startswith("/sys/"):
                        break
                    current = parent
            except OSError as exc:
                raise StorageError("Cannot resolve a protected system device") from exc
        return protected

    def protected_mounts(self) -> set[str]:
        mounts = {"/", "/boot", "/boot/efi"}
        try:
            with open("/proc/self/mountinfo", "r", encoding="utf-8") as stream:
                for line in stream:
                    fields = line.split()
                    if len(fields) > 4 and fields[4] in mounts:
                        mounts.add(fields[4])
        except OSError as exc:
            raise StorageError("Cannot verify protected mount locations") from exc
        return mounts


def _variant(value: object) -> object:
    """Unwrap common PySide/QDBus variant wrappers without guessing structures."""
    current = value
    for _ in range(32):
        try:
            from PySide6.QtDBus import QDBusArgument, QDBusVariant
            if isinstance(current, QDBusVariant):
                current = current.variant()
                continue
            if isinstance(current, QDBusArgument):
                current = current.asVariant()
                continue
        except ImportError:
            pass
        if hasattr(current, "variant") and callable(current.variant):
            current = current.variant()
            continue
        if hasattr(current, "value") and callable(current.value):
            try:
                current = current.value()
                continue
            except TypeError:
                pass
        break
    return current


def _text(value: object) -> str:
    value = _variant(value)
    if callable(getattr(value, "path", None)):
        try:
            value = value.path()
        except Exception:
            return ""
    if value.__class__.__name__ == "QByteArray":
        try:
            value = bytes(value)
        except Exception:
            return ""
    if isinstance(value, bytes):
        return value.split(b"\x00", 1)[0].decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return ""


def _text_array(value: object) -> tuple[str, ...]:
    value = _variant(value)
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(item for raw in value if (item := _text(raw)))


def _safe_display(value: str | None, fallback: str) -> str:
    if not value:
        return fallback
    cleaned = " ".join(char for char in value if ord(char) >= 32 and ord(char) != 127)
    cleaned = " ".join(cleaned.split())[:96]
    return cleaned or fallback


def _canonical_digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _json_object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _busctl_bytes(value: object) -> bytes:
    if not isinstance(value, list) or len(value) > _MAX_BUSCTL_TEXT_BYTES:
        raise ValueError("invalid byte array")
    if any(type(item) is not int or not 0 <= item <= 255 for item in value):
        raise ValueError("invalid byte array element")
    return bytes(value)


def _busctl_variant(variant: object, expected_type: str) -> object:
    if not isinstance(variant, dict) or set(variant) != {"type", "data"}:
        raise ValueError("invalid D-Bus variant envelope")
    if variant["type"] != expected_type:
        raise ValueError("unexpected D-Bus property type")
    value = variant["data"]
    if expected_type in {"s", "o"}:
        if not isinstance(value, str) or len(value.encode("utf-8")) > _MAX_BUSCTL_TEXT_BYTES:
            raise ValueError("invalid D-Bus text property")
        if expected_type == "o" and value != "/" and not value.startswith(_UDisks_ROOT + "/"):
            raise ValueError("invalid D-Bus object path")
        return value
    if expected_type == "b":
        if type(value) is not bool:
            raise ValueError("invalid D-Bus boolean property")
        return value
    if expected_type in {"u", "t"}:
        upper_bound = 0xFFFFFFFF if expected_type == "u" else 0xFFFFFFFFFFFFFFFF
        if type(value) is not int or not 0 <= value <= upper_bound:
            raise ValueError("invalid D-Bus unsigned integer property")
        return value
    if expected_type == "ay":
        return _busctl_bytes(value)
    if expected_type == "aay":
        if not isinstance(value, list) or len(value) > 256:
            raise ValueError("invalid D-Bus byte-array list")
        return tuple(_busctl_bytes(item) for item in value)
    raise ValueError("unsupported D-Bus property type")


def _query_busctl_managed_objects(timeout_seconds: float) -> Mapping[str, Mapping[str, Mapping[str, object]]]:
    argv = [
        _BUSCTL_PATH, "--system", "--json=short", "call",
        "org.freedesktop.UDisks2", _UDisks_ROOT, _OBJECT_MANAGER,
        "GetManagedObjects",
    ]
    try:
        stdout, stderr, returncode = _run_bounded_subprocess(
            argv, timeout_seconds=timeout_seconds,
            stdout_limit=_MAX_BUSCTL_OUTPUT_BYTES,
            stderr_limit=_MAX_BUSCTL_STDERR_BYTES,
        )
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        raise StorageError("UDisks inventory query failed") from exc
    if returncode != 0 or stderr:
        raise StorageError("UDisks inventory query failed")
    try:
        return _decode_busctl_managed_objects(stdout)
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise StorageError("UDisks returned an invalid object inventory") from exc


def _run_bounded_subprocess(
    argv: list[str], *, timeout_seconds: float, stdout_limit: int, stderr_limit: int,
    env: Mapping[str, str] | None = None,
) -> tuple[bytes, bytes, int]:
    """Run fixed argv with bounded retained bytes, time, and cleanup."""
    if (not isinstance(argv, list) or not argv or any(not isinstance(arg, str) for arg in argv)
            or not 0 < timeout_seconds <= 15 or stdout_limit <= 0 or stderr_limit <= 0):
        raise ValueError("invalid bounded subprocess request")

    process = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        shell=False, close_fds=True, bufsize=0,
        env=dict(env) if env is not None else {"LC_ALL": "C", "LANG": "C"},
        start_new_session=(os.name == "posix"),
    )
    streams = (process.stdout, process.stderr)
    buffers: tuple[bytearray, bytearray] = (bytearray(), bytearray())
    overflow: list[str | None] = [None, None]
    read_errors: list[str | None] = [None, None]
    limits = (stdout_limit, stderr_limit)
    readers: list[threading.Thread] = []
    started_readers: list[threading.Thread] = []
    cleanup_errors: list[str] = []

    def drain(index: int) -> None:
        stream = streams[index]
        if stream is None:
            read_errors[index] = "stdout" if index == 0 else "stderr"
            return
        limit = limits[index]
        try:
            while True:
                chunk = stream.read(_BUSCTL_READ_CHUNK_BYTES)
                if not chunk:
                    return
                remaining = limit - len(buffers[index])
                if len(chunk) > remaining:
                    if remaining > 0:
                        buffers[index].extend(chunk[:remaining])
                    overflow[index] = "stdout" if index == 0 else "stderr"
                    return
                buffers[index].extend(chunk)
        except (OSError, ValueError):
            read_errors[index] = "stdout" if index == 0 else "stderr"

    try:
        if process.stdout is None or process.stderr is None:
            raise RuntimeError("subprocess pipes were not created")
        readers = [
            threading.Thread(target=drain, args=(index,), daemon=True,
                             name=f"herizon-busctl-{name}-reader")
            for index, name in enumerate(("stdout", "stderr"))
        ]
        for reader in readers:
            try:
                reader.start()
            except (RuntimeError, OSError) as exc:
                raise RuntimeError("subprocess pipe reader could not start") from exc
            started_readers.append(reader)

        deadline = time.monotonic() + timeout_seconds
        while True:
            if read_errors[0] or read_errors[1]:
                name = read_errors[0] or read_errors[1]
                raise RuntimeError(f"{name} pipe read failed")
            if overflow[0] or overflow[1]:
                name = overflow[0] or overflow[1]
                raise RuntimeError(f"{name} exceeded its bound")
            returncode = process.poll()
            if returncode is not None and not any(reader.is_alive() for reader in started_readers):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout_seconds)
            time.sleep(min(0.01, remaining))

        try:
            returncode = process.wait(timeout=_BUSCTL_KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("subprocess could not be reaped within the cleanup bound") from exc
        return bytes(buffers[0]), bytes(buffers[1]), returncode
    finally:
        primary_error = sys.exc_info()[1]
        try:
            try:
                if process.poll() is None:
                    process.kill()
            except OSError:
                cleanup_errors.append("subprocess kill failed")
            try:
                process.wait(timeout=_BUSCTL_KILL_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    process.wait(timeout=_BUSCTL_KILL_WAIT_SECONDS)
                except (OSError, subprocess.TimeoutExpired):
                    cleanup_errors.append("subprocess reap exceeded the cleanup bound")
            except OSError:
                cleanup_errors.append("subprocess wait failed")

            for reader in started_readers:
                try:
                    reader.join(timeout=_BUSCTL_READER_JOIN_SECONDS)
                except RuntimeError:
                    cleanup_errors.append("subprocess pipe reader join failed")

            for stream in streams:
                if stream is not None:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        cleanup_errors.append("subprocess pipe close failed")

            if any(reader.is_alive() for reader in started_readers):
                cleanup_errors.append("subprocess pipe reader did not stop within cleanup bound")
        except BaseException as exc:
            cleanup_errors.append("unexpected subprocess cleanup failure")
            if primary_error is None:
                raise RuntimeError("bounded subprocess cleanup failed") from exc
        if cleanup_errors:
            cleanup_error = RuntimeError("; ".join(dict.fromkeys(cleanup_errors)))
            if primary_error is not None:
                raise cleanup_error from primary_error
            raise cleanup_error

def _linux_major_minor(device_number: int) -> tuple[int, int]:
    """Split Linux dev_t using the kernel/glibc extended major/minor layout."""
    if type(device_number) is not int or not 0 <= device_number <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("invalid UDisks DeviceNumber")
    major_reader = getattr(os, "major", None)
    minor_reader = getattr(os, "minor", None)
    if callable(major_reader) and callable(minor_reader):
        return major_reader(device_number), minor_reader(device_number)
    # Keep the pure decoder testable on non-Linux hosts; production runs in the
    # Linux desktop and takes the standard os.major/os.minor branch above.
    major = ((device_number & 0x00000000000FFF00) >> 8) | ((device_number & 0xFFFFF00000000000) >> 32)
    minor = (device_number & 0x00000000000000FF) | ((device_number & 0x00000FFFFFF00000) >> 12)
    return major, minor


def _decode_busctl_managed_objects(payload: bytes) -> Mapping[str, Mapping[str, Mapping[str, object]]]:
    """Decode systemd busctl JSON for UDisks' pinned ObjectManager signature."""
    if not isinstance(payload, bytes) or not payload or len(payload) > _MAX_BUSCTL_OUTPUT_BYTES:
        raise ValueError("invalid or oversized busctl response")
    decoded = json.loads(payload.decode("utf-8", "strict"), object_pairs_hook=_json_object_without_duplicates)
    if not isinstance(decoded, dict) or set(decoded) != {"type", "data"}:
        raise ValueError("invalid busctl response envelope")
    if decoded["type"] != _OBJECT_MANAGER_JSON_SIGNATURE:
        raise ValueError("unexpected UDisks ObjectManager signature")
    arguments = decoded["data"]
    if not isinstance(arguments, list) or len(arguments) != 1:
        raise ValueError("invalid UDisks ObjectManager arguments")
    raw_objects = arguments[0]
    if not isinstance(raw_objects, dict) or len(raw_objects) > _MAX_BUSCTL_OBJECTS:
        raise ValueError("invalid UDisks object map")

    objects: dict[str, Mapping[str, Mapping[str, object]]] = {}
    for path, raw_interfaces in raw_objects.items():
        if not isinstance(path, str) or len(path) > _MAX_BUSCTL_TEXT_BYTES:
            raise ValueError("invalid UDisks object path")
        if not path.startswith(_UDisks_ROOT + "/"):
            continue
        if not isinstance(raw_interfaces, dict) or len(raw_interfaces) > _MAX_BUSCTL_INTERFACES_PER_OBJECT:
            raise ValueError("invalid UDisks interface map")
        interfaces: dict[str, Mapping[str, object]] = {}
        for interface, raw_properties in raw_interfaces.items():
            if not isinstance(interface, str) or len(interface) > 255:
                raise ValueError("invalid UDisks interface name")
            if not isinstance(raw_properties, dict) or len(raw_properties) > _MAX_BUSCTL_PROPERTIES_PER_INTERFACE:
                raise ValueError("invalid UDisks property map")
            expected_properties = _BUSCTL_RELEVANT_PROPERTIES.get(interface)
            if expected_properties is None:
                continue
            properties: dict[str, object] = {}
            for name, variant in raw_properties.items():
                if not isinstance(name, str) or len(name) > 255:
                    raise ValueError("invalid UDisks property name")
                if not isinstance(variant, dict) or set(variant) != {"type", "data"} or not isinstance(variant["type"], str):
                    raise ValueError("invalid D-Bus variant envelope")
                expected_type = expected_properties.get(name)
                if expected_type is not None:
                    properties[name] = _busctl_variant(variant, expected_type)
            if interface == _BLOCK_IFACE:
                if "DeviceNumber" not in properties:
                    raise ValueError("UDisks Block lacks DeviceNumber")
                properties["Major"], properties["Minor"] = _linux_major_minor(properties["DeviceNumber"])
            interfaces[interface] = properties
        objects[path] = interfaces
    return objects


class UDisksBackend:
    """QtDBus UDisks2 adapter; importing this module opens no bus or device."""

    def __init__(self, *, transport: object | None = None, protection: object | None = None,
                 timeout_ms: int = 5000) -> None:
        self._transport = transport
        self._protection = protection or StorageProtection()
        self._timeout_ms = max(100, min(int(timeout_ms), 15000))
        self._last_objects: Mapping[str, object] = {}
        self._id_to_path: dict[str, str] = {}
        self._drive_by_id: dict[str, str] = {}

    def _get_transport(self):
        if self._transport is not None:
            return self._transport
        if not __import__("sys").platform.startswith("linux"):
            raise StorageError("UDisks is available only in the Linux desktop session")
        from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, QThread
        from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage

        app = QCoreApplication.instance()
        if app is None or QThread.currentThread() != app.thread():
            raise StorageError("UDisks requests require the desktop Qt event thread")

        class QtTransport:
            def __init__(inner, timeout):
                inner.bus = QDBusConnection.systemBus()
                inner.timeout = timeout

            def invoke(inner, path, interface, method, *args):
                proxy = QDBusInterface("org.freedesktop.UDisks2", path, interface, inner.bus)
                if not proxy.isValid():
                    raise StorageError("UDisks service is unavailable")
                pending = proxy.asyncCall(method, *args)
                watcher = __import__("PySide6.QtDBus", fromlist=["QDBusPendingCallWatcher"]).QDBusPendingCallWatcher(pending)
                loop = QEventLoop()
                timer = QTimer()
                timer.setSingleShot(True)
                watcher.finished.connect(loop.quit)
                timer.timeout.connect(loop.quit)
                timer.start(inner.timeout)
                loop.exec()
                if timer.isActive():
                    timer.stop()
                else:
                    raise StorageError("UDisks request timed out")
                reply = watcher.reply()
                if reply.type() == QDBusMessage.MessageType.ErrorMessage:
                    raise StorageError("UDisks rejected the requested operation")
                values = reply.arguments()
                return values[0] if values else None

            def get_managed_objects(inner):
                return _query_busctl_managed_objects(inner.timeout / 1000)

            def call(inner, path, interface, method, options):
                return inner.invoke(path, interface, method, options)

        self._transport = QtTransport(self._timeout_ms)
        return self._transport

    def _objects(self) -> Mapping[str, Mapping[str, Mapping[str, object]]]:
        raw = self._get_transport().get_managed_objects()
        raw = _variant(raw)
        if not isinstance(raw, Mapping):
            raise StorageError("UDisks returned an invalid object inventory")
        clean: dict[str, Mapping[str, Mapping[str, object]]] = {}
        for path, interfaces in raw.items():
            path_text = _text(path)
            if not path_text.startswith(_UDisks_ROOT + "/") or not isinstance(interfaces, Mapping):
                continue
            normalized = {}
            for name, properties in interfaces.items():
                if isinstance(name, str) and isinstance(properties, Mapping):
                    normalized[name] = {str(k): _variant(v) for k, v in properties.items()}
            clean[path_text] = normalized
        self._last_objects = clean
        return clean

    def _views(self, objects) -> list[DeviceView]:
        protected = set(self._protection.protected_devices())
        protected_mounts = set(self._protection.protected_mounts())
        drives: dict[str, Mapping[str, object]] = {}
        for path, interfaces in objects.items():
            if _DRIVE_IFACE in interfaces:
                drives[path] = interfaces[_DRIVE_IFACE]
        protected_drives = {
            _text(interfaces.get(_BLOCK_IFACE, {}).get("Drive"))
            for path, interfaces in objects.items()
            if _BLOCK_IFACE in interfaces and (
                path.rsplit("/", 1)[-1] in protected or
                f"{_variant(interfaces[_BLOCK_IFACE].get('Major', -1))}:{_variant(interfaces[_BLOCK_IFACE].get('Minor', -1))}" in protected
            )
        }
        views = []
        id_map = {}
        for path, interfaces in objects.items():
            block = interfaces.get(_BLOCK_IFACE)
            fs = interfaces.get(_FS_IFACE)
            block_type = _text(block.get("IdType")) if block else ""
            if not block or (not fs and not block_type.startswith("crypto_")):
                continue
            device = _text(block.get("Device"))
            major = int(_variant(block.get("Major", -1)))
            minor = int(_variant(block.get("Minor", -1)))
            fs_type = _text(block.get("IdType")) or None
            uuid_text = _text(block.get("IdUUID")) or None
            raw_label = _text(block.get("IdLabel")) or None
            label = _safe_display(raw_label, "Storage volume") if raw_label else None
            mounts = _text_array(fs.get("MountPoints", ())) if fs else ()
            drive_path = _text(block.get("Drive"))
            drive = drives.get(drive_path, {})
            serial = _text(drive.get("Serial"))
            model = _text(drive.get("Model"))
            vendor = _text(drive.get("Vendor"))
            connection_bus = _text(drive.get("ConnectionBus"))
            media = _text(drive.get("Media"))
            ejectable = bool(_variant(drive.get("Ejectable", False)))
            media_available = bool(_variant(drive.get("MediaAvailable", False)))
            removable = bool(_variant(drive.get("Removable", False)))
            # This digest identifies the physical/filesystem target. Mount
            # points remain bound separately in DeviceView snapshots so their
            # state changes still invalidate a pending operation.
            stable_binding = {
                "object_path": path, "device": device, "major": major, "minor": minor,
                "uuid": uuid_text, "filesystem": fs_type, "label": raw_label,
                "drive_path": drive_path, "drive_serial": serial, "drive_model": model,
                "drive_vendor": vendor, "drive_bus": connection_bus, "drive_media": media,
                "drive_ejectable": ejectable, "drive_media_available": media_available,
                "removable": removable,
                "crypto_backing": _text(block.get("CryptoBackingDevice")),
                "protected_device": path.rsplit("/", 1)[-1] in protected,
            }
            digest = _canonical_digest(stable_binding)
            device_id = "udisks-" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:32]
            id_map[device_id] = path
            drive_name = _safe_display(" ".join(part for part in (vendor, model) if part), "Storage device")
            display = f"{label} · {drive_name}" if label else drive_name
            is_protected = (path.rsplit("/", 1)[-1] in protected or f"{major}:{minor}" in protected or
                            drive_path in protected_drives or
                            any(m in protected_mounts for m in mounts) or
                            _text(block.get("CryptoBackingDevice")) not in {"", "/"})
            identity = TargetIdentity("block", path, display, digest)
            views.append(DeviceView(device_id, identity, label, fs_type, uuid_text, removable, mounts, is_protected))
            self._drive_by_id[device_id] = drive_path
        self._id_to_path = id_map
        return views

    def list_devices(self) -> list[DeviceView]:
        return self._views(self._objects())

    def resolve(self, device_id: str) -> DeviceView:
        view = next((item for item in self.list_devices() if item.device_id == device_id), None)
        if view is None:
            raise LookupError("device is unavailable")
        return view

    def related_devices(self, device_id: str) -> list[DeviceView]:
        views = self.list_devices()
        path = self._id_to_path.get(device_id)
        if path is not None:
            block = self._last_objects[path][_BLOCK_IFACE]
            drive = _text(block.get("Drive"))
        else:
            drive = self._drive_by_id.get(device_id, "")
            if not drive:
                raise LookupError("device is unavailable")
        if not drive or drive == "/":
            return [view for view in views if view.device_id == device_id]
        siblings = []
        for view in views:
            candidate_path = self._id_to_path[view.device_id]
            candidate = self._last_objects[candidate_path][_BLOCK_IFACE]
            if _text(candidate.get("Drive")) == drive:
                siblings.append(view)
        return siblings

    def eject_postcondition(self, device_id: str) -> bool:
        drive = self._drive_by_id.get(device_id)
        if not drive or drive == "/":
            try:
                self.resolve(device_id)
                return False
            except LookupError:
                return True
        objects = self._objects()
        drive_properties = objects.get(drive, {}).get(_DRIVE_IFACE)
        if drive_properties is None:
            return True
        if not bool(_variant(drive_properties.get("MediaAvailable", True))):
            return True
        # Some drives report the medium unavailable; others remove their
        # filesystem/block objects. Require one observable UDisks postcondition.
        return not any(
            _BLOCK_IFACE in interfaces and _text(interfaces[_BLOCK_IFACE].get("Drive")) == drive and
            (_FS_IFACE in interfaces or _text(interfaces[_BLOCK_IFACE].get("IdType")).startswith("crypto_"))
            for interfaces in objects.values()
        )

    def can_eject(self, device_id: str) -> bool:
        path = self._path(device_id)
        block = self._last_objects[path][_BLOCK_IFACE]
        drive = _text(block.get("Drive"))
        properties = self._last_objects.get(drive, {}).get(_DRIVE_IFACE, {})
        return bool(_variant(properties.get("Ejectable", False)))

    def mount(self, device_id: str) -> object:
        path = self._path(device_id)
        return self._get_transport().call(path, _FS_IFACE, "Mount", {})

    def unmount(self, device_id: str) -> object:
        path = self._path(device_id)
        return self._get_transport().call(path, _FS_IFACE, "Unmount", {})

    def eject(self, device_id: str) -> object:
        path = self._path(device_id)
        objects = self._last_objects or self._objects()
        block = objects[path][_BLOCK_IFACE]
        drive = _text(block.get("Drive"))
        drive_props = objects.get(drive, {}).get(_DRIVE_IFACE, {})
        if not drive or not bool(_variant(drive_props.get("Ejectable", False))):
            raise StorageError("Selected drive does not support safe eject")
        return self._get_transport().call(drive, _DRIVE_IFACE, "Eject", {})

    def _path(self, device_id: str) -> str:
        if not isinstance(device_id, str) or _DEVICE_ID_RE.fullmatch(device_id) is None:
            raise LookupError("device is unavailable")
        self.list_devices()
        path = self._id_to_path.get(device_id)
        if path is None:
            raise LookupError("device is unavailable")
        return path


@dataclass
class _Pending:
    proposal: Proposal
    kind: str
    device_id: str
    device_ids: tuple[str, ...]
    before: dict[str, object]
    created_at: float


class StorageAdapter:
    """Typed storage proposal/effect adapter with TTL and identity revalidation."""

    def __init__(self, backend: object, broker: StorageBroker, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._backend = backend
        self._broker = broker
        self._clock = clock
        self._pending: dict[str, _Pending] = {}

    def list_devices(self) -> list[DeviceView]:
        return list(self._backend.list_devices())

    @staticmethod
    def validate_device(view: DeviceView) -> None:
        if not isinstance(view, DeviceView) or not view.identity.identity_digest or not view.identity.stable_id:
            raise ValueError("Device identity is unresolved")
        if view.system_or_boot or any(path in {"/", "/boot", "/boot/efi"} for path in view.mount_points):
            raise ValueError("System or boot devices require manual administration")
        if view.filesystem not in _SUPPORTED_FILESYSTEMS:
            raise ValueError("Unsupported or encrypted filesystem requires manual help")
        if view.mount_points:
            raise ValueError("Already-mounted devices require manual review")

    def propose_mount(self, device_id: str, mount_point: str | None = None) -> Proposal:
        if mount_point is not None:
            raise ValueError("A custom mount point is not supported")
        view = self._backend.resolve(device_id)
        self.validate_device(view)
        proposal = self._proposal("storage.mount", view, {"filesystem": view.filesystem, "mount_point": None},
                                  "Mount the selected data volume; the desktop chooses its location")
        self._pending[proposal.proposal_id] = _Pending(proposal, "mount", device_id, (device_id,),
                                                       self._snapshot((view,)), self._clock())
        return proposal

    def propose_eject(self, device_id: str) -> Proposal:
        target = self._backend.resolve(device_id)
        can_eject = getattr(self._backend, "can_eject", None)
        if not callable(can_eject) or not can_eject(device_id):
            raise ValueError("The selected drive cannot be safely ejected")
        siblings = self._related(device_id)
        if not siblings:
            raise ValueError("Selected drive has no resolvable filesystem")
        for view in siblings:
            if view.system_or_boot:
                raise ValueError("System or boot devices require manual administration")
            if any(mount in _PROTECTED_MOUNTS for mount in view.mount_points):
                raise ValueError("System or boot devices require manual administration")
            if view.filesystem not in _SUPPORTED_FILESYSTEMS:
                raise ValueError("Unsupported or encrypted filesystem requires manual help")
        proposal = self._proposal("storage.eject", target,
                                  {"filesystem_count": len(siblings), "mounted_count": sum(bool(v.mount_points) for v in siblings)},
                                  "Unmount all volumes on the selected drive, then eject the drive")
        ids = tuple(view.device_id for view in siblings)
        self._pending[proposal.proposal_id] = _Pending(proposal, "eject", device_id, ids,
                                                       self._snapshot(siblings), self._clock())
        return proposal

    def invalidate_proposals(self) -> None:
        self._pending.clear()

    def execute(self, proposal_id: str) -> Receipt:
        pending = self._pending.pop(proposal_id, None)
        if pending is None:
            return self._failure(None, "Proposal is missing, expired, or invalidated", uncertain=True)
        if self._clock() - pending.created_at > _PROPOSAL_TTL:
            return self._failure(pending, "Proposal expired; review the current device state", uncertain=True)
        try:
            current = self._resolve_many(pending.device_ids)
            for view in current:
                self.validate_device(view) if pending.kind == "mount" else self._validate_eject_child(view)
            if self._snapshot(current) != pending.before:
                return self._failure(pending, "Device identity or state changed; review before retrying", uncertain=True)
        except Exception:
            return self._failure(pending, "Device is unavailable or could not be safely revalidated", uncertain=True)

        dispatched = {"value": False}
        effect_receipt: dict[str, Receipt] = {}

        def effect() -> Receipt:
            if dispatched["value"]:
                raise StorageError("Storage effect already dispatched")
            dispatched["value"] = True
            try:
                if pending.kind == "mount":
                    self._backend.mount(pending.device_id)
                    after_views = self._resolve_many((pending.device_id,))
                    if not self._mount_postcondition_matches(pending, after_views):
                        receipt = self._failure(pending, "Mount completion could not be verified", uncertain=True,
                                                after=self._snapshot(after_views))
                    else:
                        receipt = self._observed(pending, self._snapshot(after_views))
                else:
                    receipt = self._perform_eject(pending)
                effect_receipt["receipt"] = receipt
                return receipt
            except Exception:
                receipt = self._failure(pending, "Storage operation failed; inspect the device state before retrying",
                                        uncertain=True)
                effect_receipt["receipt"] = receipt
                return receipt

        dispatch = getattr(self._broker, "dispatch_storage", None)
        if not callable(dispatch):
            return self._failure(pending, "No registered storage action is available", uncertain=True)
        try:
            dispatch(pending.proposal, effect)
        except Exception:
            if dispatched["value"]:
                return effect_receipt.get("receipt", self._failure(pending, "Effect outcome is uncertain", uncertain=True))
            return self._failure(pending, "Storage action was denied or failed closed", uncertain=False)
        if dispatched["value"]:
            return effect_receipt.get("receipt", self._failure(pending, "Effect outcome is uncertain", uncertain=True))
        return self._failure(pending, "Registered action did not dispatch an effect", uncertain=False)

    def _perform_eject(self, pending: _Pending) -> Receipt:
        before = self._snapshot(self._resolve_many(pending.device_ids))
        if before != pending.before:
            return self._failure(pending, "Device identity or state changed before unmount", uncertain=True)
        for device_id in pending.device_ids:
            view = self._backend.resolve(device_id)
            if view.mount_points:
                self._backend.unmount(device_id)
                after = self._backend.resolve(device_id)
                if after.mount_points:
                    return self._failure(pending, "A volume is busy; drive eject was not attempted", uncertain=True,
                                         after=self._snapshot(self._resolve_available(pending.device_ids)))
        remaining = self._resolve_available(pending.device_ids)
        if any(view.mount_points for view in remaining):
            return self._failure(pending, "A volume remains mounted; drive eject was not attempted", uncertain=True,
                                 after=self._snapshot(remaining))
        try:
            # Every proposal-time child must still be independently resolvable
            # immediately before drive eject. A vanished child is not proof that
            # its state is safe or that the user selected the current topology.
            remaining = self._resolve_many(pending.device_ids)
        except Exception:
            return self._failure(pending, "A planned volume is unavailable; drive eject was not attempted",
                                 uncertain=True, after=self._snapshot(self._resolve_available(pending.device_ids)))
        if any(view.mount_points for view in remaining):
            return self._failure(pending, "A volume remains mounted; drive eject was not attempted", uncertain=True,
                                 after=self._snapshot(remaining))
        self._backend.eject(pending.device_id)
        verifier = getattr(self._backend, "eject_postcondition", None)
        if not callable(verifier):
            return self._failure(pending, "Drive eject completion could not be verified", uncertain=True,
                                 after={"verification": "backend lacks drive-level eject evidence"})
        try:
            ejected = bool(verifier(pending.device_id))
            after = self._related(pending.device_id)
        except Exception:
            ejected, after = False, []
        if not ejected or any(view.mount_points for view in after):
            return self._failure(pending, "Drive eject completion could not be verified", uncertain=True,
                                 after=self._snapshot(after))
        return self._observed(pending, {
            "drive_eject_postcondition": "verified",
            "remaining_unmounted_devices": self._snapshot(after)["devices"],
        })

    @staticmethod
    def _mount_postcondition_matches(pending: _Pending, after: list[DeviceView]) -> bool:
        if len(after) != 1:
            return False
        view = after[0]
        if not view.mount_points or view.system_or_boot or view.filesystem not in _SUPPORTED_FILESYSTEMS:
            return False
        if view.device_id != pending.device_id:
            return False
        if view.identity.stable_id != pending.proposal.target.stable_id:
            return False
        if view.identity.identity_digest != pending.proposal.target.identity_digest:
            return False
        expected_filesystem = pending.proposal.arguments.get("filesystem")
        if view.filesystem != expected_filesystem:
            return False
        before_devices = pending.before.get("devices")
        if type(before_devices) is not list or len(before_devices) != 1:
            return False
        return view.uuid == before_devices[0].get("uuid")

    def _validate_eject_child(self, view: DeviceView) -> None:
        if view.system_or_boot:
            raise ValueError("System or boot devices require manual administration")
        if any(mount in _PROTECTED_MOUNTS for mount in view.mount_points):
            raise ValueError("System or boot devices require manual administration")
        if view.filesystem not in _SUPPORTED_FILESYSTEMS:
            raise ValueError("Unsupported or encrypted filesystem requires manual help")

    def _related(self, device_id: str) -> list[DeviceView]:
        method = getattr(self._backend, "related_devices", None)
        return list(method(device_id)) if callable(method) else [self._backend.resolve(device_id)]

    def _resolve_many(self, device_ids: tuple[str, ...]) -> list[DeviceView]:
        return [self._backend.resolve(device_id) for device_id in device_ids]

    def _resolve_available(self, device_ids: tuple[str, ...]) -> list[DeviceView]:
        result = []
        for device_id in device_ids:
            try:
                result.append(self._backend.resolve(device_id))
            except LookupError:
                continue
        return result

    @staticmethod
    def _snapshot(views: list[DeviceView] | tuple[DeviceView, ...]) -> dict[str, object]:
        return {"devices": [{
            "device_id": v.device_id,
            "object_path": v.identity.stable_id,
            "identity_digest": v.identity.identity_digest,
            "label": v.label,
            "filesystem": v.filesystem,
            "uuid": v.uuid,
            "removable": v.removable,
            "mount_points": list(v.mount_points),
            "system_or_boot": v.system_or_boot,
        } for v in sorted(views, key=lambda item: item.device_id)]}

    def _proposal(self, capability: str, view: DeviceView, args: dict[str, object], effect: str) -> Proposal:
        expires = datetime.fromtimestamp(time.time() + _PROPOSAL_TTL, timezone.utc).isoformat().replace("+00:00", "Z")
        return Proposal(str(uuid.uuid4()), capability, view.identity,
                        {key: value for key, value in args.items()}, view.identity.identity_digest,
                        effect, "Desktop authorization may be requested by the system", expires)

    @staticmethod
    def _observed(pending: _Pending, after: dict[str, object]) -> Receipt:
        return Receipt(pending.proposal.capability_id, pending.proposal.target, pending.before, after,
                       "observed", (), ())

    @staticmethod
    def _failure(pending: _Pending | None, reason: str, *, uncertain: bool,
                 after: dict[str, object] | None = None) -> Receipt:
        target = pending.proposal.target if pending else TargetIdentity("block", "unresolved", "Storage device", "")
        capability = pending.proposal.capability_id if pending else "storage.unknown"
        before = pending.before if pending else {"devices": []}
        return Receipt(capability, target, before, after or {"verification": "not established"},
                       "uncertain" if uncertain else "failed", (reason,),
                       ("Re-open storage assistance and inspect the current device state",))


