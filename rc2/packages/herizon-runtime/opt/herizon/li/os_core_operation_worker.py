"""Root-only, bounded AF_UNIX typed file worker for the native OS core.

The read/search daemon keeps its read-only capability set. This worker receives
the actual locked authorization descriptor and authenticates the kernel peer
against private native-core enrollment. No command, shell, network, arbitrary
callable, client identity claim or client-selected policy path exists here.
"""
from __future__ import annotations

import argparse
import array
import json
import math
import os
import signal
import socket
import stat
import time
from dataclasses import dataclass

from li import os_core_operations as ops
from li import os_core_policy as policy
from li.os_core_lease import HeldFileLease, LeaseError
from li.os_core_operation_binding import NativeOperationBinding, AGENT_IDENTITY_PATH

SOCKET_PATH = '/run/herizon-core/operations.sock'
POLICY_PATH = '/var/lib/herizon-core/policy.json'
JOURNAL_PATH = '/var/lib/herizon-core/operations'
MAX_REQUEST = ops.MAX_ENVELOPE_BYTES
MAX_RESPONSE = 256*1024
TIMEOUT = 10.0
PHASE_KEYS = {'roots': set(), 'status': set(), 'recover': set(), 'prepare': {'request'},
              'apply': {'request', 'operation_id', 'receipt_token', 'confirmation'},
              'revert': {'operation_id', 'receipt_token', 'confirmation'}}


@dataclass
class WorkerConfig:
    socket_path: str = SOCKET_PATH
    policy_path: str = POLICY_PATH
    journal_path: str = JOURNAL_PATH
    enrollment_path: str = AGENT_IDENTITY_PATH
    mount_table_path: str | None = None
    fixture_roots: tuple = ()
    idle_exit_seconds: float = 60.0


def _remaining(connection, deadline):
    remaining = deadline-time.monotonic()
    if remaining <= 0:
        raise ops.OperationUnavailable('worker_deadline_exhausted', 'native worker IPC deadline exhausted')
    connection.settimeout(remaining)


def _message(connection, maximum, *, first=b'', deadline=None):
    deadline = time.monotonic()+TIMEOUT if deadline is None else deadline
    data = bytearray(first)
    while b'\n' not in data:
        if len(data) > maximum:
            raise ops.OperationError('payload_too_large', 'native operation message exceeded its bound')
        _remaining(connection, deadline)
        chunk = connection.recv(min(4096, maximum+1-len(data)))
        if not chunk:
            break
        data.extend(chunk)
    if len(data) > maximum or not data.endswith(b'\n') or data.count(b'\n') != 1:
        raise ops.OperationError('invalid_envelope', 'one bounded newline-terminated JSON message is required')
    return ops.decode_envelope(bytes(data[:-1]))


def _capabilities():
    fields = {}
    with open('/proc/self/status', 'r', encoding='ascii') as handle:
        for line in handle:
            if line.startswith(('CapEff:', 'CapBnd:', 'NoNewPrivs:')):
                name, value = line.split(':', 1)
                fields[name] = value.strip()
    return {'cap_eff': fields.get('CapEff'), 'cap_bnd': fields.get('CapBnd'),
            'no_new_privs': int(fields.get('NoNewPrivs', '-1'))}


def _payload(phase, payload):
    if phase not in PHASE_KEYS or type(payload) is not dict or set(payload) != PHASE_KEYS[phase]:
        raise ops.OperationError('invalid_operation', 'unknown phase or incomplete typed phase payload')
    if phase in ('prepare', 'apply'):
        ops.parse_operation_request(payload['request'])
    if phase in ('apply', 'revert'):
        if type(payload['confirmation']) is not bool:
            raise ops.OperationError('invalid_type', 'confirmation must be an exact boolean')
        for name in ('operation_id', 'receipt_token'):
            if type(payload[name]) is not str or not 1 <= len(payload[name]) <= 128:
                raise ops.OperationError('invalid_type', 'operation identity and receipt token must be bounded text')


def _reply(connection, document, *, deadline):
    raw = json.dumps(document, sort_keys=True, allow_nan=False).encode('utf-8')+b'\n'
    if len(raw) > MAX_RESPONSE:
        raw = b'{"ok":false,"error":{"code":"response_too_large","message":"native response exceeded its bound"}}\n'
    _remaining(connection, deadline)
    connection.sendall(raw)


def _perform(config, phase, payload, held, peer):
    store = policy.OwnerPolicyStore(config.policy_path, require_root_owner=True)
    record = store.load()
    engine = policy.PolicyEngine(record, mount_table_path=config.mount_table_path)
    guards = NativeOperationBinding(engine=engine, policy_path=config.policy_path, held_lease=held,
                                    peer=peer, journal_path=config.journal_path,
                                    enrollment_path=config.enrollment_path,
                                    scope_ceiling=config.fixture_roots)
    if phase == 'roots':
        return {'roots': guards.roots(), 'principal_id': guards.current_principal().principal_id}
    with ops.OperationJournal(config.journal_path) as journal:
        with guards.adapter(journal) as adapter:
            if phase == 'status':
                return dict(adapter.journal_status(), worker_pid=os.getpid(), peer_pid=peer.pid,
                            principal_id=guards.current_principal().principal_id, **_capabilities())
            if phase == 'prepare':
                prepared = adapter.prepare(payload['request'])
                return dict(prepared.to_public_dict(), receipt_token=prepared.receipt_token)
            if phase == 'apply':
                return adapter.apply(**payload).to_public_dict()
            if phase == 'revert':
                return adapter.revert(**payload).to_public_dict()
            return adapter.recover().to_public_dict()


def handle_connection(connection, config):
    deadline = time.monotonic()+TIMEOUT
    received = []
    held = None
    try:
        _remaining(connection, deadline)
        peer = policy.read_peer_credentials(connection)
        if peer.uid != 0:
            raise ops.OperationDenied('core_peer_required', 'only the root native core may reach the file worker')
        _remaining(connection, deadline)
        # The installed socket enables PassCredentials: the kernel adds a
        # struct ucred (pid/uid/gid) alongside SCM_RIGHTS. Reserve space for
        # both messages so a legitimate single lease is not truncated.
        control_size = (socket.CMSG_SPACE(8*array.array('i').itemsize)
                        + socket.CMSG_SPACE(3*array.array('i').itemsize))
        raw, ancillary, flags, address = connection.recvmsg(MAX_REQUEST+1, control_size,
                                                          socket.MSG_CMSG_CLOEXEC)
        for level, kind, data in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                descriptors = array.array('i')
                descriptors.frombytes(data[:len(data)-(len(data) % descriptors.itemsize)])
                received.extend(descriptors)
        if flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC) or len(received) != 1:
            raise ops.OperationDenied('lease_required', 'exactly one actual authorization descriptor is required')
        document = _message(connection, MAX_REQUEST, first=raw, deadline=deadline)
        if set(document) != {'version', 'phase', 'payload'} or type(document['version']) is not int or document['version'] != 1:
            raise ops.OperationError('invalid_envelope', 'unknown native worker envelope')
        phase, payload = document['phase'], document['payload']
        if type(phase) is not str:
            raise ops.OperationError('invalid_operation', 'phase must be a typed operation name')
        _payload(phase, payload)
        descriptor = received.pop()
        held = HeldFileLease.from_fd(descriptor, config.policy_path+'.lock', expected_uid=0)
        _remaining(connection, deadline)
        # A filesystem commit already in progress must reach a durable journal
        # outcome even if the caller's IPC deadline expires during that work.
        result = _perform(config, phase, payload, held, peer)
        # Keep the duplicate while the durable outcome is delivered, too. A new
        # core cannot replace identity/policy during this final response window.
        _reply(connection, {'ok': True, 'data': result}, deadline=deadline)
    except Exception as exc:
        try:
            _reply(connection, {'ok': False, 'error': {'code': getattr(exc, 'code', 'operation_unavailable'),
                                                      'message': 'Native typed operation refused or unavailable.'}}, deadline=deadline)
        except (OSError, ops.OperationAdapterError):
            pass
    finally:
        if held is not None:
            held.close()
        for descriptor in received:
            os.close(descriptor)


def invoke_worker(path, phase, payload, held, *, timeout=TIMEOUT):
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= TIMEOUT:
        raise ops.OperationError('invalid_timeout', 'native worker timeout must be positive and bounded')
    deadline = time.monotonic()+timeout
    if os.geteuid() != 0 or not isinstance(held, HeldFileLease) or not held.held():
        raise ops.OperationDenied('core_peer_required', 'native worker calls need the root core and its held file lease')
    _payload(phase, payload)
    raw = json.dumps({'version': 1, 'phase': phase, 'payload': payload}, allow_nan=False).encode('utf-8')+b'\n'
    if len(raw) > MAX_REQUEST:
        raise ops.OperationError('payload_too_large', 'native operation request exceeded its bound')
    info = os.stat(path, follow_symlinks=False)
    parent = os.stat(os.path.dirname(path), follow_symlinks=False)
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600
            or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022):
        raise ops.OperationDenied('worker_endpoint_unsafe', 'native worker endpoint is not private root-controlled IPC')
    duplicate = held.duplicate_fd()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            _remaining(connection, deadline)
            connection.connect(path)
            if policy.read_peer_credentials(connection).uid != 0:
                raise ops.OperationDenied('worker_endpoint_unsafe', 'native worker peer is not root')
            _remaining(connection, deadline)
            sent = connection.sendmsg([raw], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [duplicate]))])
            if sent < len(raw):
                _remaining(connection, deadline)
                connection.sendall(raw[sent:])
            response = _message(connection, MAX_RESPONSE, deadline=deadline)
            if type(response.get('ok')) is not bool or (set(response) != ({'ok', 'data'} if response['ok'] else {'ok', 'error'})):
                raise ops.OperationError('invalid_response', 'native worker returned an invalid result envelope')
            return response
    finally:
        os.close(duplicate)


def serve(config):
    if os.geteuid() != 0:
        raise ops.OperationDenied('privileged_mode_required', 'the file worker runs only as the native root service')
    stop = False
    def stopping(signum, frame):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, stopping)
    signal.signal(signal.SIGINT, stopping)
    custody = None
    if os.environ.get('LISTEN_FDS'):
        if os.environ.get('LISTEN_PID') != str(os.getpid()) or os.environ['LISTEN_FDS'] != '1':
            raise ops.OperationDenied('socket_activation_invalid', 'unexpected worker activation descriptors')
        listener = socket.socket(fileno=3)
        if listener.family != socket.AF_UNIX or listener.getsockname() != config.socket_path or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
            listener.close()
            raise ops.OperationDenied('socket_activation_invalid', 'worker activation is not its fixed listening Unix endpoint')
    else:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(config.socket_path)
        os.chmod(config.socket_path, 0o600)
        info = os.stat(config.socket_path, follow_symlinks=False)
        custody = (info.st_dev, info.st_ino)
        listener.listen(8)
    listener.settimeout(0.25)
    last_request = time.monotonic()
    print('READY', flush=True)
    try:
        while not stop and time.monotonic()-last_request < config.idle_exit_seconds:
            try:
                connection, address = listener.accept()
            except socket.timeout:
                continue
            with connection:
                handle_connection(connection, config)
            last_request = time.monotonic()
    finally:
        listener.close()
        if custody is not None:
            try:
                info = os.stat(config.socket_path, follow_symlinks=False)
                if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == custody:
                    os.unlink(config.socket_path)
            except FileNotFoundError:
                pass


def main():
    parser = argparse.ArgumentParser(description='Herizon private typed file worker')
    parser.add_argument('--production', action='store_true')
    for flag in ('socket', 'policy', 'journal', 'enrollment', 'mount-table'):
        parser.add_argument('--'+flag)
    parser.add_argument('--fixture-root', action='append', default=[])
    args = parser.parse_args()
    overrides = (args.socket, args.policy, args.journal, args.enrollment, args.mount_table, args.fixture_root)
    if args.production and any(overrides):
        parser.error('production uses only the fixed installed worker configuration')
    config = WorkerConfig(socket_path=args.socket or SOCKET_PATH, policy_path=args.policy or POLICY_PATH,
                          journal_path=args.journal or JOURNAL_PATH, enrollment_path=args.enrollment or AGENT_IDENTITY_PATH,
                          mount_table_path=args.mount_table, fixture_roots=tuple(args.fixture_root))
    serve(config)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
