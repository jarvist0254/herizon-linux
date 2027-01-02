"""Durable, bounded records for dispatched local-assistance effects."""
from __future__ import annotations

import json
import os
import re
import secrets
import stat
import time
from contextlib import contextmanager
from pathlib import Path

from li.os_assistance_preferences import private_directory
from li.os_assistance_protocol import MAX_RESPONSE_BYTES

_SCHEMA = 'herizon-assistance-receipt-v1'
_LOCK = '.receipts.lock'
_MAX_RECORDS = 256
_MAX_TOTAL_BYTES = 16 * 1024 * 1024
_MAX_FILE_BYTES = MAX_RESPONSE_BYTES - 4096
_IDENTIFIER = re.compile(r'^[A-Za-z0-9._:-]{1,128}$')
_STATES = frozenset({'pending', 'accounted', 'cancelled_before_dispatch'})


def known_complete(record: object) -> bool:
    """Only clear completed outcomes can be removed or capacity-pruned."""
    if not isinstance(record, dict):
        return False
    if record.get('state') == 'cancelled_before_dispatch':
        return True
    if record.get('state') != 'accounted':
        return False
    result = record.get('result')
    if not isinstance(result, dict):
        return False
    receipt = result.get('receipt')
    return (isinstance(receipt, dict)
            and result.get('state') in ('observed', 'failed')
            and receipt.get('state') == result.get('state'))

# Records the offline runtime wrote here before it got its own namespace. The store
# recognizes this exact foreign contract so it can retain the bytes; it never reads them
# as receipts, prunes them, or replaces them. Anything else in the directory stays
# unknown and fails closed.
_LEGACY_OFFLINE_NAME = re.compile(r'^offline-[0-9a-f]{32}\.json$')
_LEGACY_OFFLINE_KEYS = frozenset({'state', 'execution', 'observed_text', 'provenance', 'receipt_path'})
_LEGACY_OFFLINE_STATES = frozenset({'VERIFIED', 'UNVERIFIED'})
#: Must equal, character for character, the provenance literal the producer writes
#: (`li.os_runtime.OFFLINE_PROVENANCE`); a drifted record is unknown, not grandfathered.
_LEGACY_OFFLINE_PROVENANCE = ('local observation; not a cryptographic signature or '
                              'executable certification')
#: The producer bound its observation to 256 KiB of text, so its own records can exceed
#: the Assistance per-file receipt limit without being corrupt.
# MAX_FILE_BYTES is 256 KiB. JSON escapes control characters as six-byte
# ``\\u00xx`` sequences, so a valid producer record can exceed 1 MiB.
# Two MiB covers that encoded maximum plus the bounded execution metadata.
_LEGACY_OFFLINE_BYTES = 2_097_152
_LEGACY_COLLISION = 'Request ID collides with a retained legacy offline record'


def _identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f'{label} is invalid')
    return value


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Receipt has duplicate fields')
        result[key] = value
    return result


def _constant(_value):
    raise ValueError('Receipt contains an invalid number')


def _encoded(value: dict) -> bytes:
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(',', ':')) + '\n').encode('utf-8')
    if len(raw) > _MAX_FILE_BYTES:
        raise ValueError('Receipt exceeds the per-file size limit')
    return raw


class ReceiptStore:
    """Store pending and resolved effect receipts below private per-user state.

    A pending record is fsynced before an effect may be dispatched. Only the
    matching request/proposal pair can resolve it. Limits apply to receipt JSON
    files; the lock file is small fixed metadata outside that accounting.
    """

    def __init__(self, state_dir: Path):
        self.state_dir = Path(os.path.abspath(state_dir))
        self.receipts_dir = self.state_dir / 'receipts'

    @contextmanager
    def _locked(self):
        with private_directory(self.receipts_dir) as directory:
            if directory is None:
                raise OSError('Durable receipts require POSIX descriptor-relative storage')
            try:
                fd = os.open(_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                             0o600, dir_fd=directory)
            except OSError as exc:
                raise PermissionError('Receipt lock is unsafe') from exc
            try:
                lock_info = self._check_file(fd, allow_empty=True)
                if lock_info.st_size != 0:
                    raise PermissionError('Receipt lock contains unexpected data')
                import fcntl
                deadline = time.monotonic() + 1.0
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError('Receipt store is busy') from None
                        time.sleep(.005)
                yield directory
            finally:
                os.close(fd)

    @staticmethod
    def _check_file(fd: int, *, allow_empty: bool = False) -> os.stat_result:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
                or (not allow_empty and info.st_size == 0)):
            raise PermissionError('Receipt file ownership, type, link count, or mode is unsafe')
        return info

    @staticmethod
    def _name(request_id: str) -> str:
        return request_id + '.json'

    def _read_record(self, directory: int, name: str) -> tuple[dict | None, int]:
        """Return the Assistance record, or None for a retained legacy offline record."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except OSError as exc:
            raise PermissionError('Receipt file is unsafe') from exc
        with os.fdopen(fd, 'rb') as stream:
            info = self._check_file(stream.fileno())
            bound = (_LEGACY_OFFLINE_BYTES if _LEGACY_OFFLINE_NAME.fullmatch(name)
                     else _MAX_FILE_BYTES)
            if info.st_size > bound:
                raise ValueError('Receipt exceeds the per-file size limit')
            raw = stream.read(bound + 1)
        try:
            record = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs,
                                parse_constant=_constant)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise ValueError('Receipt is corrupt; original bytes were preserved') from exc
        if self._legacy_offline(record, name):
            return None, info.st_size
        if len(raw) > _MAX_FILE_BYTES:
            raise ValueError('Receipt exceeds the per-file size limit')
        self._validate_record(record, name)
        return record, len(raw)

    def _legacy_offline(self, record: object, name: str) -> bool:
        """True only for the foreign offline record this directory used to hold, byte-bound to itself.

        Recognition is all the store may assume about it: the file is preserved, counted
        toward capacity, and never resolved, pruned or reinterpreted. A record that fails
        any clause here is an unknown record and the store keeps failing closed on it.
        """
        if not _LEGACY_OFFLINE_NAME.fullmatch(name) or not isinstance(record, dict):
            return False
        if set(record) != _LEGACY_OFFLINE_KEYS:
            return False
        state = record['state']
        if not isinstance(state, str) or state not in _LEGACY_OFFLINE_STATES:
            return False
        if not isinstance(record['execution'], dict):
            return False
        observed_text, receipt_path = record['observed_text'], record['receipt_path']
        if not isinstance(observed_text, str) or not isinstance(receipt_path, str):
            return False
        if record['provenance'] != _LEGACY_OFFLINE_PROVENANCE:
            return False
        try:
            claimed = Path(receipt_path)
            if claimed.name != name or not claimed.is_absolute():
                return False
            return os.path.realpath(claimed) == os.path.realpath(self.receipts_dir / name)
        except (OSError, ValueError):
            return False

    def _validate_record(self, record: object, name: str) -> None:
        if not isinstance(record, dict):
            raise ValueError('Receipt schema is invalid')
        state = record.get('state')
        expected = {'schema', 'request_id', 'proposal_id', 'state', 'created_ns'}
        if 'intent' in record:
            if not isinstance(record['intent'], dict):
                raise ValueError('Receipt intent must be an object')
            _encoded({'intent': record['intent']})
            expected.add('intent')
        if state == 'accounted':
            expected.add('result')
        if set(record) != expected or record.get('schema') != _SCHEMA or state not in _STATES:
            raise ValueError('Receipt schema or state is invalid')
        request_id = _identifier(record.get('request_id'), 'Request ID')
        _identifier(record.get('proposal_id'), 'Proposal ID')
        if name != self._name(request_id):
            raise ValueError('Receipt filename does not match its request ID')
        created = record.get('created_ns')
        if type(created) is not int or not 0 <= created < 2**63:
            raise ValueError('Receipt timestamp is invalid')
        if state == 'accounted' and not isinstance(record.get('result'), dict):
            raise ValueError('Receipt result must be an object')
        if state != 'accounted' and 'result' in record:
            raise ValueError('Unresolved receipt cannot contain a result')

    def _scan(self, directory: int) -> list[tuple[str, dict | None, int]]:
        """Every JSON entry in the store; a legacy offline record carries no record dict."""
        entries = []
        with os.scandir(directory) as iterator:
            for entry in iterator:
                if len(entries) >= _MAX_RECORDS + 1:
                    raise ValueError('Receipt directory contains too many entries')
                entries.append(entry.name)
        receipts = []
        for name in entries:
            if name == _LOCK:
                continue
            if not name.endswith('.json') or not _IDENTIFIER.fullmatch(name[:-5]):
                raise ValueError('Receipt directory contains an unexpected entry')
            record, size = self._read_record(directory, name)
            receipts.append((name, record, size))
            if len(receipts) > _MAX_RECORDS:
                raise ValueError('Receipt directory exceeds its record limit')
        return receipts

    @staticmethod
    def _sum(records) -> int:
        return sum(size for _name, _record, size in records)

    def _unlink(self, directory: int, name: str) -> None:
        os.unlink(name, dir_fd=directory)
        os.fsync(directory)

    def _prune(self, directory: int, records: list[tuple[str, dict | None, int]],
               *, keep_name: str | None, need_records: int, need_bytes: int) -> list[tuple[str, dict | None, int]]:
        records = list(records)
        def over():
            return len(records) + need_records > _MAX_RECORDS or self._sum(records) + need_bytes > _MAX_TOTAL_BYTES
        candidates = sorted((row for row in records
                             if known_complete(row[1])
                             and row[0] != keep_name),
                            key=lambda row: (row[1]['created_ns'], row[0]))
        while over() and candidates:
            candidate = candidates.pop(0)
            self._unlink(directory, candidate[0])
            records.remove(candidate)
        if over():
            raise ValueError('Receipt capacity is occupied by unresolved records')
        return records

    def _replace(self, directory: int, name: str, raw: bytes) -> None:
        temporary = '.receipt-' + secrets.token_hex(16) + '.tmp'
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=directory)
        try:
            self._check_file(fd, allow_empty=True)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass

    def reserve(self, request_id: str, proposal_id: str, *, intent: dict | None = None) -> str:
        request_id = _identifier(request_id, 'Request ID')
        proposal_id = _identifier(proposal_id, 'Proposal ID')
        if intent is not None and not isinstance(intent, dict):
            raise ValueError('Receipt intent must be an object')
        name = self._name(request_id)
        with self._locked() as directory:
            records = self._scan(directory)
            current = next((row for row in records if row[0] == name), None)
            if current:
                record = current[1]
                if record is None:
                    raise ValueError(_LEGACY_COLLISION)
                if (record['proposal_id'] == proposal_id and record['state'] == 'pending'
                        and record.get('intent') == intent):
                    return name
                raise ValueError('Request ID is already recorded')
            value = {'schema': _SCHEMA, 'request_id': request_id, 'proposal_id': proposal_id,
                     'state': 'pending', 'created_ns': time.time_ns()}
            if intent is not None:
                value['intent'] = intent
            raw = _encoded(value)
            self._prune(directory, records, keep_name=None, need_records=1, need_bytes=len(raw))
            self._replace(directory, name, raw)
        return name

    def account(self, request_id: str, proposal_id: str, result: dict, *, retain: bool = True) -> str:
        request_id = _identifier(request_id, 'Request ID')
        proposal_id = _identifier(proposal_id, 'Proposal ID')
        if type(retain) is not bool or not isinstance(result, dict):
            raise ValueError('Receipt result or retention choice is invalid')
        name = self._name(request_id)
        with self._locked() as directory:
            records = self._scan(directory)
            current = next((row for row in records if row[0] == name), None)
            if current is None:
                raise ValueError('Pending receipt was not found')
            old = current[1]
            if old is None:
                raise ValueError(_LEGACY_COLLISION)
            if old['proposal_id'] != proposal_id:
                raise ValueError('Proposal ID does not match pending receipt')
            if old['state'] == 'accounted' and old.get('result') == result:
                if not retain and known_complete(old):
                    self._unlink(directory, name)
                return name
            if old['state'] != 'pending':
                raise ValueError('Only a pending receipt can be accounted')
            value = {'schema': _SCHEMA, 'request_id': request_id, 'proposal_id': proposal_id,
                     'state': 'accounted', 'created_ns': old['created_ns'], 'result': result}
            if 'intent' in old:
                value['intent'] = old['intent']
            raw = _encoded(value)
            other_records = [row for row in records if row[0] != name]
            self._prune(directory, other_records, keep_name=None, need_records=1, need_bytes=len(raw))
            self._replace(directory, name, raw)
            if not retain and known_complete(value):
                self._unlink(directory, name)
        return name

    def cancel_before_dispatch(self, request_id: str, proposal_id: str, *, retain: bool = True) -> str:
        request_id = _identifier(request_id, 'Request ID')
        proposal_id = _identifier(proposal_id, 'Proposal ID')
        if type(retain) is not bool:
            raise ValueError('Receipt retention choice is invalid')
        name = self._name(request_id)
        with self._locked() as directory:
            records = self._scan(directory)
            current = next((row for row in records if row[0] == name), None)
            if current is None:
                raise ValueError('Pending receipt was not found')
            old = current[1]
            if old is None:
                raise ValueError(_LEGACY_COLLISION)
            if old['proposal_id'] != proposal_id:
                raise ValueError('Proposal ID does not match pending receipt')
            if old['state'] == 'cancelled_before_dispatch':
                if not retain:
                    self._unlink(directory, name)
                return name
            if old['state'] != 'pending':
                raise ValueError('Only a pending receipt can be cancelled before dispatch')
            value = {'schema': _SCHEMA, 'request_id': request_id, 'proposal_id': proposal_id,
                     'state': 'cancelled_before_dispatch', 'created_ns': old['created_ns']}
            if 'intent' in old:
                value['intent'] = old['intent']
            raw = _encoded(value)
            self._replace(directory, name, raw)
            if not retain:
                self._unlink(directory, name)
        return name
