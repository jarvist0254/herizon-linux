import json
import subprocess

import pytest

from li import storage_assistance as storage


def _variant(signature, value):
    return {"type": signature, "data": value}


def _actual_shape_fixture():
    root = "/org/freedesktop/UDisks2"
    drive = root + "/drives/TEST_DRIVE"
    block = root + "/block_devices/test1"
    return {
        "type": "a{oa{sa{sv}}}",
        "data": [{
            drive: {
                "org.freedesktop.UDisks2.Drive": {
                    "Serial": _variant("s", "TEST-SERIAL"),
                    "Model": _variant("s", "QA disk"),
                    "Vendor": _variant("s", "Test Vendor"),
                    "ConnectionBus": _variant("s", "usb"),
                    "Media": _variant("s", "flash"),
                    "Ejectable": _variant("b", True),
                    "MediaAvailable": _variant("b", True),
                    "Removable": _variant("b", True),
                }
            },
            block: {
                "org.freedesktop.UDisks2.Block": {
                    "Device": _variant("ay", list(b"/dev/test1") + [0]),
                    "DeviceNumber": _variant("t", 2065),
                    "Drive": _variant("o", drive),
                    "IdType": _variant("s", "ext4"),
                    "IdUUID": _variant("s", "01234567-89ab-cdef-0123-456789abcdef"),
                    "IdLabel": _variant("s", "QA data"),
                    "CryptoBackingDevice": _variant("o", "/"),
                    "Size": _variant("t", 4096),
                },
                "org.freedesktop.UDisks2.Filesystem": {
                    "MountPoints": _variant("aay", [[47, 114, 117, 110, 47, 109, 101, 100, 105, 97, 47, 113, 97, 0]]),
                },
            },
        }],
    }


def test_busctl_json_actual_signature_and_byte_arrays_decode_to_backend_views():
    payload = json.dumps(_actual_shape_fixture(), separators=(",", ":")).encode()
    objects = storage._decode_busctl_managed_objects(payload)
    block = objects["/org/freedesktop/UDisks2/block_devices/test1"]
    assert block["org.freedesktop.UDisks2.Block"]["Device"] == bytes([47, 100, 101, 118, 47, 116, 101, 115, 116, 49, 0])
    assert block["org.freedesktop.UDisks2.Block"]["Major"] == 8
    assert block["org.freedesktop.UDisks2.Block"]["Minor"] == 17
    assert block["org.freedesktop.UDisks2.Filesystem"]["MountPoints"] == (bytes([47, 114, 117, 110, 47, 109, 101, 100, 105, 97, 47, 113, 97, 0]),)

    class Transport:
        def get_managed_objects(self):
            return objects

    backend = storage.UDisksBackend(transport=Transport(), protection=type("Protection", (), {
        "protected_devices": lambda self: set(), "protected_mounts": lambda self: {"/", "/boot", "/boot/efi"}
    })())
    view = backend.list_devices()[0]
    assert view.filesystem == "ext4"
    assert view.mount_points == ("/run/media/qa",)
    assert storage._text(block["org.freedesktop.UDisks2.Block"]["IdLabel"]) == "QA data"


def test_busctl_json_rejects_duplicate_keys_wrong_signature_and_wrong_variant_type():
    with pytest.raises(ValueError, match="duplicate"):
        storage._decode_busctl_managed_objects(b'{"type":"a{oa{sa{sv}}}","type":"bad","data":[{}]}')

    wrong_signature = _actual_shape_fixture()
    wrong_signature["type"] = "a{ss}"
    with pytest.raises(ValueError, match="signature"):
        storage._decode_busctl_managed_objects(json.dumps(wrong_signature).encode())

    wrong_variant = _actual_shape_fixture()
    wrong_variant["data"][0]["/org/freedesktop/UDisks2/block_devices/test1"]["org.freedesktop.UDisks2.Block"]["Device"] = _variant("s", "/dev/test1")
    with pytest.raises(ValueError, match="property type"):
        storage._decode_busctl_managed_objects(json.dumps(wrong_variant).encode())


def test_busctl_json_rejects_malformed_map_arrays_and_oversized_output():
    malformed = _actual_shape_fixture()
    malformed["data"] = [[], {}]
    with pytest.raises(ValueError, match="arguments"):
        storage._decode_busctl_managed_objects(json.dumps(malformed).encode())

    malformed = _actual_shape_fixture()
    malformed["data"][0]["/org/freedesktop/UDisks2/block_devices/test1"]["org.freedesktop.UDisks2.Block"]["Device"] = _variant("ay", [47, 256])
    with pytest.raises(ValueError, match="byte array element"):
        storage._decode_busctl_managed_objects(json.dumps(malformed).encode())

    with pytest.raises(ValueError, match="oversized"):
        storage._decode_busctl_managed_objects(b" " * (storage._MAX_BUSCTL_OUTPUT_BYTES + 1))


def test_inventory_transport_uses_only_fixed_readonly_busctl_argv(monkeypatch):
    payload = json.dumps(_actual_shape_fixture(), separators=(",", ":")).encode()
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen.update(kwargs)
        return payload, b"", 0

    monkeypatch.setattr(storage, "_run_bounded_subprocess", fake_run)
    decoded = storage._query_busctl_managed_objects(3.21)
    assert "/org/freedesktop/UDisks2/block_devices/test1" in decoded
    assert seen["argv"] == [
        "/usr/bin/busctl", "--system", "--json=short", "call",
        "org.freedesktop.UDisks2", "/org/freedesktop/UDisks2",
        "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
    ]
    assert seen["timeout_seconds"] == 3.21
    assert seen["stdout_limit"] == 4 * 1024 * 1024
    assert seen["stderr_limit"] == 64 * 1024
    assert "--user" not in seen["argv"]


def test_inventory_transport_rejects_process_and_stderr_failures(monkeypatch):
    query = storage._query_busctl_managed_objects

    monkeypatch.setattr(storage, "_run_bounded_subprocess", lambda argv, **kwargs: (b"{}", b"error", 1))
    with pytest.raises(storage.StorageError, match="inventory query failed"):
        query(1.0)

    monkeypatch.setattr(storage, "_run_bounded_subprocess", lambda argv, **kwargs: (b"{}", b"warning", 0))
    with pytest.raises(storage.StorageError, match="inventory query failed"):
        query(1.0)

    def timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout_seconds"])
    monkeypatch.setattr(storage, "_run_bounded_subprocess", timeout)
    with pytest.raises(storage.StorageError, match="inventory query failed"):
        query(1.0)



def test_inventory_transport_rejects_malformed_and_oversized_stdout(monkeypatch):
    query = storage._query_busctl_managed_objects
    monkeypatch.setattr(storage, "_run_bounded_subprocess", lambda argv, **kwargs: (b"not-json", b"", 0))
    with pytest.raises(storage.StorageError, match="invalid object inventory"):
        query(1.0)

    monkeypatch.setattr(storage, "_run_bounded_subprocess", lambda argv, **kwargs: (_ for _ in ()).throw(RuntimeError("stdout exceeded its bound")))
    with pytest.raises(storage.StorageError, match="inventory query failed"):
        query(1.0)



def test_busctl_block_without_devicenumber_fails_closed():
    malformed = _actual_shape_fixture()
    block = malformed["data"][0]["/org/freedesktop/UDisks2/block_devices/test1"]["org.freedesktop.UDisks2.Block"]
    block.pop("DeviceNumber")
    with pytest.raises(ValueError, match="lacks DeviceNumber"):
        storage._decode_busctl_managed_objects(json.dumps(malformed).encode())


def test_linux_dev_t_major_minor_handles_extended_fields():
    # Linux dev_t encodes major/minor above the legacy 8-bit limits as well.
    major, minor = storage._linux_major_minor(((0x12345 & 0xFFF) << 8) | ((0x12345 & 0xFFFFF000) << 32) | (0xABCDE & 0xFF) | ((0xABCDE & 0xFFFFFF00) << 12))
    assert major == 0x12345
    assert minor == 0xABCDE



def test_busctl_object_map_ignores_foreign_paths_and_rejects_nested_duplicate_keys():
    fixture = _actual_shape_fixture()
    fixture["data"][0]["/org/freedesktop/Other/block"] = {}
    decoded = storage._decode_busctl_managed_objects(json.dumps(fixture).encode())
    assert all(path.startswith("/org/freedesktop/UDisks2/") for path in decoded)

    payload = b'{"type":"a{oa{sa{sv}}}","data":[{"/org/freedesktop/UDisks2/block_devices/test1":{"org.freedesktop.UDisks2.Block":{"Device":{"type":"ay","data":[]},"Device":{"type":"ay","data":[]}}}}]}'
    with pytest.raises(ValueError, match="duplicate"):
        storage._decode_busctl_managed_objects(payload)


def test_busctl_rejects_signal_termination_without_exposing_stderr(monkeypatch):
    monkeypatch.setattr(storage, "_run_bounded_subprocess", lambda argv, **kwargs: (b"", b"untrusted diagnostic", -9))
    with pytest.raises(storage.StorageError, match="inventory query failed") as error:
        storage._query_busctl_managed_objects(1.0)
    assert "untrusted diagnostic" not in str(error.value)


def test_dev_t_conversion_uses_linux_os_major_minor_when_available(monkeypatch):
    seen = []
    monkeypatch.setattr(storage.os, "major", lambda number: seen.append(("major", number)) or 8, raising=False)
    monkeypatch.setattr(storage.os, "minor", lambda number: seen.append(("minor", number)) or 17, raising=False)
    assert storage._linux_major_minor(2065) == (8, 17)
    assert seen == [("major", 2065), ("minor", 2065)]

@pytest.mark.parametrize(
    ("fd", "output_limit"),
    [(1, 4 * 1024 * 1024), (2, 64 * 1024)],
)
def test_bounded_runner_kills_real_flooding_child_at_stream_limit(fd, output_limit):
    import os
    import sys
    import time

    writer = "import os; chunk=b'x'*4096; fd=" + str(fd) + "; exec('while True: os.write(fd, chunk)')"
    started = time.monotonic()
    child_env = {"LC_ALL": "C", "LANG": "C", "PYTHONHASHSEED": "0"}
    if os.name == "nt":
        for name in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"):
            if name in os.environ:
                child_env[name] = os.environ[name]
    with pytest.raises(RuntimeError, match="exceeded its bound"):
        storage._run_bounded_subprocess(
            [sys.executable, "-c", writer],
            timeout_seconds=5.0,
            stdout_limit=4 * 1024 * 1024,
            stderr_limit=64 * 1024,
            env=child_env,
        )
    assert time.monotonic() - started < 3.0


def test_bounded_runner_enforces_deadline_and_reaps_real_child():
    import os
    import sys
    import time

    child_env = {"LC_ALL": "C", "LANG": "C", "PYTHONHASHSEED": "0"}
    if os.name == "nt":
        for name in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"):
            if name in os.environ:
                child_env[name] = os.environ[name]
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        storage._run_bounded_subprocess(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout_seconds=0.15, stdout_limit=1024, stderr_limit=1024,
            env=child_env,
        )
    assert time.monotonic() - started < 2.0

class _TrackingStream:
    def __init__(self, chunks=(), error=None):
        self.chunks = list(chunks)
        self.error = error
        self.closed = False

    def read(self, _size):
        if self.error is not None:
            raise self.error
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        self.closed = True


class _TrackingProcess:
    def __init__(self, stdout, stderr, *, wait_error=None, running=False):
        self.stdout = stdout
        self.stderr = stderr
        self.wait_error = wait_error
        self.running = running
        self.killed = False
        self.returncode = 0

    def poll(self):
        if self.running and not self.killed:
            return None
        return self.returncode

    def wait(self, timeout=None):
        if self.wait_error is not None:
            raise self.wait_error
        if self.running and not self.killed:
            raise subprocess.TimeoutExpired(["fixed"], timeout)
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


class _InlineReader:
    instances = []
    stuck = False

    def __init__(self, *, target, args, **_kwargs):
        self.target = target
        self.args = args
        self.started = False
        self.joined = False
        self.instances.append(self)

    def start(self):
        self.started = True
        if not self.stuck:
            self.target(*self.args)

    def is_alive(self):
        return self.started and self.stuck

    def join(self, timeout=None):
        self.joined = True


def test_pipe_read_error_is_not_treated_as_eof(monkeypatch):
    _InlineReader.instances = []
    _InlineReader.stuck = False
    process = _TrackingProcess(
        _TrackingStream(error=OSError("private pipe detail")), _TrackingStream()
    )
    monkeypatch.setattr(storage.subprocess, "Popen", lambda *_a, **_kw: process)
    monkeypatch.setattr(storage.threading, "Thread", _InlineReader)
    with pytest.raises(RuntimeError, match="pipe read failed"):
        storage._run_bounded_subprocess(
            ["fixed"], timeout_seconds=0.2, stdout_limit=64, stderr_limit=64
        )
    assert process.stdout.closed and process.stderr.closed


def test_reader_start_failure_still_kills_child_closes_pipes(monkeypatch):
    process = _TrackingProcess(_TrackingStream(), _TrackingStream(), running=True)
    monkeypatch.setattr(storage.subprocess, "Popen", lambda *_a, **_kw: process)

    class StartFailure:
        def __init__(self, **_kwargs):
            pass
        def start(self):
            raise RuntimeError("simulated thread-start failure")
        def is_alive(self):
            return False
        def join(self, timeout=None):
            raise AssertionError("unstarted reader must not be joined")

    monkeypatch.setattr(storage.threading, "Thread", StartFailure)
    with pytest.raises(RuntimeError, match="reader.*start|thread-start"):
        storage._run_bounded_subprocess(
            ["fixed"], timeout_seconds=0.2, stdout_limit=64, stderr_limit=64
        )
    assert process.killed
    assert process.stdout.closed and process.stderr.closed


def test_reap_timeout_still_closes_streams_and_joins_started_readers(monkeypatch):
    _InlineReader.instances = []
    _InlineReader.stuck = False
    process = _TrackingProcess(
        _TrackingStream(), _TrackingStream(),
        wait_error=subprocess.TimeoutExpired(["fixed"], 0.1),
    )
    monkeypatch.setattr(storage.subprocess, "Popen", lambda *_a, **_kw: process)
    monkeypatch.setattr(storage.threading, "Thread", _InlineReader)
    with pytest.raises(RuntimeError, match="reap|cleanup"):
        storage._run_bounded_subprocess(
            ["fixed"], timeout_seconds=0.2, stdout_limit=64, stderr_limit=64
        )
    assert all(reader.started and reader.joined for reader in _InlineReader.instances)
    assert process.stdout.closed and process.stderr.closed


def test_reader_still_alive_after_bounded_join_fails_closed(monkeypatch):
    _InlineReader.instances = []
    _InlineReader.stuck = True
    process = _TrackingProcess(_TrackingStream(), _TrackingStream())
    monkeypatch.setattr(storage.subprocess, "Popen", lambda *_a, **_kw: process)
    monkeypatch.setattr(storage.threading, "Thread", _InlineReader)
    try:
        with pytest.raises(RuntimeError, match="reader did not stop"):
            storage._run_bounded_subprocess(
                ["fixed"], timeout_seconds=0.03, stdout_limit=64, stderr_limit=64
            )
        assert all(reader.joined for reader in _InlineReader.instances)
        assert process.stdout.closed and process.stderr.closed
    finally:
        _InlineReader.stuck = False
