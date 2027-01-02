"""Peer-checked, bounded per-user assistance IPC; never owns inference."""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import stat
import struct
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from li.os_assistance_preferences import private_directory
from li.os_assistance_protocol import (MAX_RESPONSE_BYTES, ProtocolError, decode_response, validate_request)

_CONTEXT = {'client': 'bubble', 'root_ids': [], 'shell': 'none'}


class _SessionAffinityMismatch(Exception):
    pass


class AssistanceClient:
    def __init__(self, runtime_dir: Path, *, expected_session_token: str | None = None):
        if expected_session_token is not None and (
            type(expected_session_token) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", expected_session_token)
        ):
            raise ValueError('Expected session affinity token is invalid')
        self.runtime_dir = Path(runtime_dir)
        self.expected_session_token = expected_session_token

    def request(self, operation: str, payload: dict, context: dict, *, timeout: float = 2.0,
                request_id: str | None = None) -> dict:
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 60:
            raise ValueError('IPC timeout must be positive and at most sixty seconds')
        if self.expected_session_token is None:
            return self._request_once(operation, payload, context, timeout=timeout, request_id=request_id)

        original_request_id = request_id
        try:
            if operation != 'status' or request_id is not None:
                request_id = uuid.uuid4().hex if request_id is None else request_id
                if not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", request_id):
                    raise ProtocolError('invalid_request', 'Request identifier is invalid')
                request_id = self._wire_request_id(request_id)
            if isinstance(payload, dict) and 'target_request_id' in payload:
                payload = dict(payload)
                payload['target_request_id'] = self._wire_request_id(payload['target_request_id'])
        except _SessionAffinityMismatch:
            return self._affinity_unavailable(original_request_id or 'unavailable')
        deadline = time.monotonic() + float(timeout)
        if operation != 'status':
            # A fixed per-user socket can survive display-owner handover. Check affinity
            # immediately before every operation; SO_PEERCRED remains the UID boundary.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Local assistance request timed out')
            status = self._request_once('status', {}, _CONTEXT,
                                        timeout=min(remaining, 2.0),
                                        request_id='affinity-probe-' + self.expected_session_token[:32])
            if status.get('state') != 'complete' or not self._matches_session(status):
                return self._affinity_unavailable(request_id)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Local assistance request timed out')
        response = self._request_once(operation, payload, context, timeout=remaining, request_id=request_id)
        if not self._matches_session(response):
            return self._affinity_unavailable(request_id)
        return response

    def _matches_session(self, response: dict) -> bool:
        return isinstance(response, dict) and isinstance(response.get('payload'), dict) and (
            response['payload'].get('session_token') == self.expected_session_token
        )

    def _wire_request_id(self, original: object) -> str:
        if type(original) is not str or not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", original):
            raise ProtocolError('invalid_request', 'Request identifier is invalid')
        prefix = 's-' + self.expected_session_token[:16] + '-'
        already_bound = re.fullmatch(r's-([a-f0-9]{16})-([a-f0-9]{40})', original)
        if already_bound:
            if original.startswith(prefix):
                return original
            raise _SessionAffinityMismatch
        digest = hashlib.sha256(original.encode('ascii')).hexdigest()[:40]
        return prefix + digest

    @staticmethod
    def _affinity_unavailable(request_id: str) -> dict:
        return {
            'protocol_version': 1,
            'request_id': request_id,
            'state': 'unavailable',
            'payload': {},
            'error': {
                'code': 'session_affinity_unavailable',
                'message': 'Local assistance is not bound to this graphical session',
            },
        }

    def _request_once(self, operation: str, payload: dict, context: dict, *, timeout: float = 2.0,
                      request_id: str | None = None) -> dict:
        # Repeated read-only status inspections reuse one correlation key, avoiding ID-table churn.
        if request_id is None and operation == 'status':
            identity = json.dumps([payload, context], sort_keys=True, ensure_ascii=False, allow_nan=False)
            request_id = 'status-' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:40]
        if self.expected_session_token is not None:
            request_id = self._wire_request_id(request_id)
            if isinstance(payload, dict) and 'target_request_id' in payload:
                payload = dict(payload)
                payload['target_request_id'] = self._wire_request_id(payload['target_request_id'])
        request_id = request_id or uuid.uuid4().hex
        envelope = validate_request(dict(protocol_version=1, request_id=request_id, operation=operation,
                                        payload=payload, context=context))
        line = (json.dumps(asdict(envelope), ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode('utf-8')
        if not hasattr(socket, 'SO_PEERCRED'):
            raise OSError('Assistance IPC requires Linux peer credentials')
        if not self.runtime_dir.exists():
            raise FileNotFoundError('Local assistance is unavailable')
        with private_directory(self.runtime_dir) as directory:
            try:
                info = os.stat('assistance.sock', dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                raise FileNotFoundError('Local assistance is unavailable') from None
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise PermissionError('Local assistance socket is unsafe')
            deadline = time.monotonic() + float(timeout)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(float(timeout))
                connection.connect(str(self.runtime_dir / 'assistance.sock'))
                _, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
                if uid != os.getuid():
                    raise PermissionError('Local assistance belongs to another user')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Local assistance request timed out')
                connection.settimeout(remaining)
                connection.sendall(line)
                raw = bytearray()
                while b'\n' not in raw:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Local assistance response timed out')
                    connection.settimeout(remaining)
                    part = connection.recv(min(16384, MAX_RESPONSE_BYTES + 1 - len(raw)))
                    if not part:
                        raise ProtocolError('incomplete_response', 'Local assistance response was incomplete')
                    raw.extend(part)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise ProtocolError('response_too_large', 'Local assistance response exceeded the limit')
                response = decode_response(bytes(raw))
                if response.request_id != envelope.request_id:
                    raise ProtocolError('correlation_mismatch', 'Local assistance response did not match the request')
                return asdict(response)

    def wait(self, request_id: str, *, timeout: float = 120.0, on_delta=None) -> dict:
        if isinstance(timeout, bool) or not 0 < timeout <= 120:
            raise ValueError('Work wait must be positive and at most 120 seconds')
        if self.expected_session_token is not None:
            try:
                request_id = self._wire_request_id(request_id)
            except _SessionAffinityMismatch:
                return self._affinity_unavailable(request_id if isinstance(request_id, str) else 'unavailable')
        emitted=''
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.cancel(request_id)
                raise TimeoutError('Local assistance work timed out')
            status = self.request('status', {'target_request_id':request_id}, _CONTEXT, timeout=min(2.0, remaining))
            if status['state'] in {'unavailable', 'refused', 'error'}:
                return status
            partial=status['payload'].get('partial','')
            if on_delta and isinstance(partial,str) and partial.startswith(emitted) and len(partial)>len(emitted):
                on_delta(partial[len(emitted):])
                emitted=partial
            state = status['payload'].get('request_state')
            if state in {'complete', 'failed', 'cancelled'}:
                result = status['payload'].get('response')
                if not isinstance(result, dict):
                    raise ProtocolError('invalid_response', 'Work result was unavailable')
                # Re-validate a nested terminal result before releasing it to any UI.
                validated = decode_response((json.dumps(result, ensure_ascii=False, separators=(',', ':'))+'\n').encode('utf-8'))
                if validated.request_id != request_id:
                    raise ProtocolError('correlation_mismatch', 'Work result did not match the request')
                if emitted and on_delta:
                    answer=(validated.payload.get('result') or {}).get('answer','')
                    if isinstance(answer,str) and answer.startswith(emitted) and len(answer)>len(emitted):
                        on_delta(answer[len(emitted):])
                return asdict(validated)
            time.sleep(min(.05, max(0, deadline - time.monotonic())))

    def cancel(self, request_id: str, *, timeout: float = 1.0) -> dict:
        return self.request('cancel', {'target_request_id':request_id}, _CONTEXT, timeout=min(timeout, 1.0))
