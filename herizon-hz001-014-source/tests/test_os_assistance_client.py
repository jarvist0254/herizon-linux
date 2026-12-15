import os
import socket
import threading
import time
import json

import pytest

from li.os_assistance_client import AssistanceClient
from li.os_assistance_protocol import ProtocolError

pytestmark = pytest.mark.skipif(not hasattr(socket, 'SO_PEERCRED'), reason='Requires Linux peer-checked transport')


def test_client_refuses_unsafe_runtime_directory_before_connect(tmp_path):
    runtime = tmp_path / 'run'
    runtime.mkdir(mode=0o777)
    runtime.chmod(0o777)
    with pytest.raises(PermissionError):
        AssistanceClient(runtime).request('status', {}, {'client':'bubble','root_ids':[],'shell':'none'})


@pytest.mark.parametrize('reply', [b'{"protocol_version":1,"request_id":"other","state":"complete","payload":{},"error":null}\n',
                                b'not-json\n', b'x' * (256*1024 + 1) + b'\n'], ids=['correlation', 'malformed', 'oversize'])
def test_client_refuses_malformed_oversize_or_wrong_correlation_reply(tmp_path, reply):
    runtime = tmp_path / 'run'
    runtime.mkdir(mode=0o700)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leaf = runtime / 'assistance.sock'
    server.bind(str(leaf))
    leaf.chmod(0o600)
    server.listen(1)
    def respond():
        connection, _ = server.accept()
        try:
            connection.recv(65536)
            connection.sendall(reply)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            connection.close()
    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    try:
        with pytest.raises(ProtocolError):
            AssistanceClient(runtime).request('status', {}, {'client':'bubble','root_ids':[],'shell':'none'}, request_id='matching')
    finally:
        server.close()
        thread.join(2)


def _runtime(tmp_path):
    runtime = tmp_path / 'run'
    runtime.mkdir(mode=0o700)
    return runtime


def test_retry_status_real_stalled_socket_has_one_total_deadline(tmp_path):
    """Exercise the actual facade/client/peer-checked socket, without reply or effect."""
    from li.os_controller import CommandCenter

    runtime = _runtime(tmp_path)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leaf = runtime / 'assistance.sock'
    listener.bind(str(leaf))
    leaf.chmod(0o600)
    listener.listen(5)
    listener.settimeout(0.05)
    stop = threading.Event()
    requests = []
    connections = []
    errors = []

    def stall():
        try:
            while not stop.is_set():
                try:
                    connection, _ = listener.accept()
                except socket.timeout:
                    continue
                connections.append(connection)
                connection.settimeout(0.3)
                raw = bytearray()
                while b'\n' not in raw:
                    part = connection.recv(65536)
                    if not part:
                        break
                    raw.extend(part)
                requests.append(json.loads(raw))
                # Keep every accepted socket open but send nothing: real recv times out.
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=stall, daemon=True)
    thread.start()
    center = CommandCenter(state_dir=tmp_path/'state', client=AssistanceClient(runtime))
    center.preferences.set_chat_show(False)
    before = (tmp_path/'state'/'assistance-preferences.json').read_bytes()
    try:
        start = time.monotonic()
        result = center.retry_status()
        elapsed = time.monotonic() - start
        assert elapsed <= 1.0, f'stalled Retry exceeded one total second: {elapsed:.3f}s'
        assert result['availability_cause'] == 'timeout'
        assert result['service_state'] == 'unavailable'
        assert result['retry_available'] is True
        assert len(requests) == 3
        assert all(row['operation'] == 'status' and row['payload'] == {} for row in requests)
        assert len({row['request_id'] for row in requests}) == 1
        assert (tmp_path/'state'/'assistance-preferences.json').read_bytes() == before
        assert not errors
    finally:
        stop.set()
        thread.join(1)
        listener.close()
        for connection in connections:
            connection.close()


def test_client_refuses_empty_or_overlong_query_before_connecting(tmp_path):
    runtime = _runtime(tmp_path)
    for payload in ({'query': ''}, {'query': 'x' * 4097}):
        with pytest.raises(ProtocolError):
            AssistanceClient(runtime).request('explain', payload, {'client': 'bubble', 'root_ids': [], 'shell': 'none'})
    assert not (runtime / 'assistance.sock').exists()


def test_client_refuses_oversized_payload_before_connecting(tmp_path):
    runtime = _runtime(tmp_path)
    with pytest.raises(ProtocolError) as excinfo:
        AssistanceClient(runtime).request(
            'explain', {'query': 'x' * (32 * 1024)}, {'client': 'bubble', 'root_ids': [], 'shell': 'none'})
    assert excinfo.value.code == 'payload_too_large'
    assert not (runtime / 'assistance.sock').exists()


def test_max_size_query_passes_validation_and_reaches_transport(tmp_path):
    # A legal boundary query is not rejected as malformed: validation passes and
    # the request proceeds to the transport layer, where the missing socket is
    # reported honestly as unavailability.
    runtime = _runtime(tmp_path)
    with pytest.raises(FileNotFoundError, match='Local assistance is unavailable'):
        AssistanceClient(runtime).request(
            'explain', {'query': 'x' * 4096}, {'client': 'bubble', 'root_ids': [], 'shell': 'none'},
            request_id='max-query')
    assert not (runtime / 'assistance.sock').exists()


@pytest.mark.parametrize('connect_elapsed', [0.20, 0.30])
def test_socket_send_uses_remaining_roundtrip_deadline(monkeypatch, tmp_path, connect_elapsed):
    """A slow connect cannot grant sendall a second full request budget."""
    import struct
    import li.os_assistance_client as module

    runtime = _runtime(tmp_path)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(runtime / 'assistance.sock'))
    (runtime / 'assistance.sock').chmod(0o600)
    now = [0.0]
    sent = []

    class TimedSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, value):
            self.timeout = value

        def connect(self, _):
            now[0] += connect_elapsed

        def getsockopt(self, *_):
            return struct.pack('3i', os.getpid(), os.getuid(), os.getgid())

        def sendall(self, line):
            sent.append(line)
            assert self.timeout <= 0.051, 'sendall was given a fresh full timeout after connect'
            assert now[0] < 0.25, 'sendall ran after the request deadline'

        def recv(self, _):
            return b'{"protocol_version":1,"request_id":"deadline-probe","state":"complete","payload":{},"error":null}\n'

    monkeypatch.setattr(module.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(module.socket, 'socket', lambda *_: TimedSocket())
    try:
        if connect_elapsed >= 0.25:
            with pytest.raises(TimeoutError):
                AssistanceClient(runtime).request('status', {}, {'client': 'bubble', 'root_ids': [], 'shell': 'none'},
                                                  timeout=0.25, request_id='deadline-probe')
            assert sent == []
        else:
            result = AssistanceClient(runtime).request('status', {}, {'client': 'bubble', 'root_ids': [], 'shell': 'none'},
                                                       timeout=0.25, request_id='deadline-probe')
            assert result['state'] == 'complete' and len(sent) == 1
    finally:
        server.close()
