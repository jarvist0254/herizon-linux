"""Private, bounded persistence for explicitly completed local chat exchanges."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from li.os_assistance_preferences import PreferencesStore, _open, _read

_FILE = 'assistance-history.json'
_TEMP_PREFIX = _FILE + '.'
_SCHEMA = 'herizon-assistance-history-v1'
_MAX_BYTES = 64 * 1024
_MAX_MESSAGES = 64
_MAX_QUERY_BYTES = 4096
_MAX_ANSWER_BYTES = 8192
_LOCK_WAIT_SECONDS = 2


def _unique_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('History contains duplicate fields')
        value[key] = item
    return value


def _reject_constant(_value):
    raise ValueError('History contains an invalid number')


def _text_size(value, maximum, label):
    if not isinstance(value, str):
        raise ValueError(f'{label} must be text')
    try:
        size = len(value.encode('utf-8'))
    except UnicodeEncodeError as exc:
        raise ValueError(f'{label} is not valid UTF-8 text') from exc
    if size > maximum:
        raise ValueError(f'{label} exceeds its size limit')
    return size


def _validate_messages(messages):
    if not isinstance(messages, list) or len(messages) > _MAX_MESSAGES or len(messages) % 2:
        raise ValueError('History message list is invalid')
    validated = []
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or set(message) != {'speaker', 'text'}:
            raise ValueError('History message fields are invalid')
        expected_speaker = 'user' if index % 2 == 0 else 'assistant'
        if message['speaker'] != expected_speaker:
            raise ValueError('History exchanges are incomplete or out of order')
        _text_size(message['text'], _MAX_QUERY_BYTES if index % 2 == 0 else _MAX_ANSWER_BYTES,
                   'Query' if index % 2 == 0 else 'Answer')
        validated.append({'speaker': expected_speaker, 'text': message['text']})
    return validated


class HistoryStore:
    """Store only complete user/assistant exchanges in private per-user state.

    The same directory lock used for preferences serializes cross-process reads
    and atomic replacement on Linux, so independent UI clients cannot overwrite
    each other's recent exchanges.
    """

    def __init__(self, state_dir: Path):
        self.state_dir = Path(os.path.abspath(state_dir))
        self._lock = PreferencesStore(self.state_dir)

    @staticmethod
    def _encode(messages):
        record = {'schema': _SCHEMA, 'messages': messages}
        return (json.dumps(record, ensure_ascii=False, allow_nan=False,
                           separators=(',', ':')) + '\n').encode('utf-8')

    def _read(self, directory):
        try:
            raw = _read(self.state_dir, _FILE, directory)
        except FileNotFoundError:
            return []
        try:
            record = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs,
                                parse_constant=_reject_constant)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise ValueError('Private chat history is invalid; original bytes were preserved') from exc
        if not isinstance(record, dict) or set(record) != {'schema', 'messages'} or record['schema'] != _SCHEMA:
            raise ValueError('Private chat history schema is unsupported; original bytes were preserved')
        return _validate_messages(record['messages'])

    def _replace(self, directory, raw):
        temporary = _TEMP_PREFIX + secrets.token_hex(16) + '.tmp'
        fd = _open(self.state_dir, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, directory, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if directory is None:
                os.replace(self.state_dir / temporary, self.state_dir / _FILE)
            else:
                os.replace(temporary, _FILE, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
        finally:
            try:
                if directory is None:
                    (self.state_dir / temporary).unlink()
                else:
                    os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass

    def load(self) -> list[dict]:
        """Return a copy of the bounded history, or fail closed on corruption."""
        with self._lock._locked(timeout=_LOCK_WAIT_SECONDS) as directory:
            return self._read(directory)

    def append_exchange(self, query: str, answer: str) -> None:
        """Append a completed explicit exchange and trim only whole old turns."""
        _text_size(query, _MAX_QUERY_BYTES, 'Query')
        _text_size(answer, _MAX_ANSWER_BYTES, 'Answer')
        with self._lock._locked(timeout=_LOCK_WAIT_SECONDS) as directory:
            messages = self._read(directory)
            messages.extend(({'speaker': 'user', 'text': query},
                             {'speaker': 'assistant', 'text': answer}))
            while len(messages) > _MAX_MESSAGES:
                del messages[:2]
            raw = self._encode(messages)
            while len(raw) > _MAX_BYTES and len(messages) >= 2:
                del messages[:2]
                raw = self._encode(messages)
            if len(raw) > _MAX_BYTES:
                raise ValueError('Newest exchange cannot fit the history size limit')
            self._replace(directory, raw)
