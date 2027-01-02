"""Independent local-assistance choices, private atomic storage and migration."""
from __future__ import annotations

import json
import os
import re
import secrets
import stat
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_NAME = 'assistance-preferences.json'
_LIMIT = 64 * 1024
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


@contextmanager
def private_directory(path: Path):
    """Open private state via no-follow descriptors; never chmod an existing path."""
    path = Path(os.path.abspath(path))
    if len(path.parts) < 2:
        raise PermissionError('Private state requires a dedicated directory')
    if os.name != 'posix':
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current /= part
            if current.is_symlink():
                raise PermissionError('Private state must not use symlinks')
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        yield None
        return
    descriptors = []
    try:
        fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(fd)
        for i, part in enumerate(path.parts[1:]):
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise PermissionError('Private state directory is unsafe') from exc
            descriptors.append(child)
            info = os.fstat(child)
            final = i == len(path.parts) - 2
            mode = stat.S_IMODE(info.st_mode)
            # Root-owned /tmp is safe only as a sticky ancestor, never the private leaf.
            sticky_ancestor = not final and info.st_uid == 0 and bool(mode & stat.S_ISVTX)
            if (info.st_uid not in (0, os.getuid()) or (mode & 0o022 and not sticky_ancestor)
                    or (final and (info.st_uid != os.getuid() or mode != 0o700))):
                raise PermissionError('Private state ownership or permissions are unsafe')
            fd = child
        yield fd
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _open(path: Path, name: str, flags: int, directory: int | None, mode: int = 0o600) -> int:
    if directory is not None:
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode, dir_fd=directory)
    leaf = path / name
    if leaf.is_symlink():
        raise PermissionError('Private state must not use symlinks')
    return os.open(leaf, flags | getattr(os, 'O_BINARY', 0), mode)


def _read(path: Path, name: str, directory: int | None) -> bytes:
    try:
        fd = _open(path, name, os.O_RDONLY, directory)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise PermissionError('Private settings file is unsafe') from exc
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError('Private settings must be a regular file')
        if os.name == 'posix' and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError('Private settings ownership or permissions are unsafe')
        data = stream.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ValueError('Settings exceed the size limit')
        return data


_CORE_SCOPE_NAME = 'core-search-scope.json'
_CORE_SCOPE_FIELDS = {
    'schema_version', 'revision', 'backend', 'owner_policy_generation',
    'preserved_restricted_roots', 'preserved_exclusions', 'preserved_indexing_paused',
    'legacy_folder_selections', 'migrated_unix',
}
_CORE_SCOPE_DEFAULT = {
    'schema_version': 1,
    'revision': 0,
    'backend': 'native-core',
    'owner_policy_generation': None,
    'preserved_restricted_roots': [],
    'preserved_exclusions': [],
    'preserved_indexing_paused': False,
    'legacy_folder_selections': 0,
    'migrated_unix': None,
}


def _absolute_paths(values, field):
    if not isinstance(values, list) or len(values) > 64:
        raise ValueError(f'{field} are invalid')
    result = []
    for item in values:
        if not isinstance(item, str) or not item.startswith('/') or len(item) > 4096 or '\x00' in item:
            raise ValueError(f'{field} are invalid')
        if item not in result:
            result.append(item)
    return result


def _core_scope_validated(value):
    """One locked record shape; anything else fails closed and changes nothing."""
    if not isinstance(value, dict) or set(value) != _CORE_SCOPE_FIELDS:
        raise ValueError('Core search scope record is invalid')
    if value['schema_version'] != 1 or value['backend'] != 'native-core':
        raise ValueError('Core search scope record is unsupported')
    revision = value['revision']
    if type(revision) is not int or not 0 <= revision < 2 ** 63:
        raise ValueError('Core search scope revision is invalid')
    generation = value['owner_policy_generation']
    if generation is not None and (type(generation) is not int or not 1 <= generation < 2 ** 40):
        raise ValueError('Owner policy generation is invalid')
    migrated = value['migrated_unix']
    if migrated is not None and (type(migrated) is not int or migrated < 0):
        raise ValueError('Core search scope timestamp is invalid')
    legacy = value['legacy_folder_selections']
    if type(legacy) is not int or not 0 <= legacy <= 32:
        raise ValueError('Legacy folder count is invalid')
    if type(value['preserved_indexing_paused']) is not bool:
        raise ValueError('Preserved indexing pause must be boolean')
    return {
        **value,
        'preserved_restricted_roots': _absolute_paths(value['preserved_restricted_roots'],
                                                     'preserved roots'),
        'preserved_exclusions': _absolute_paths(value['preserved_exclusions'], 'preserved exclusions'),
    }


def _replace_json(state_dir: Path, directory, name: str, value):
    """Atomically replace one private leaf, with the same discipline as settings."""
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + '\n').encode('utf-8')
    temp = name + '.' + secrets.token_hex(16) + '.tmp'
    fd = _open(state_dir, temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if directory is None:
            os.replace(state_dir / temp, state_dir / name)
        else:
            os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
    finally:
        try:
            if directory is None:
                (state_dir / temp).unlink()
            else:
                os.unlink(temp, dir_fd=directory)
        except FileNotFoundError:
            pass


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate setting')
        result[key] = value
    return result


def _json(raw: bytes):
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Invalid number')))


@dataclass(frozen=True)
class AssistancePreferences:
    core_enabled: bool
    chat_show: bool
    privacy_paused: bool
    root_ids: tuple[str, ...]
    retain_conversations: bool
    retain_receipts: bool
    schema_version: int

    @classmethod
    def load(cls, state_dir: Path, legacy_settings: dict | None = None) -> 'AssistancePreferences':
        return PreferencesStore(state_dir)._load(legacy_settings)


class PreferencesStore:
    def __init__(self, state_dir: Path):
        self.state_dir = Path(os.path.abspath(state_dir))
        with _LOCKS_GUARD:
            self._thread_lock = _LOCKS.setdefault(str(self.state_dir), threading.RLock())

    @contextmanager
    def _threaded(self, timeout=.1):
        if not self._thread_lock.acquire(timeout=timeout):
            raise TimeoutError('Private settings are busy')
        try:
            yield
        finally:
            self._thread_lock.release()

    @contextmanager
    def _locked(self, timeout=.1):
        deadline = time.monotonic() + timeout
        with self._threaded(timeout), private_directory(self.state_dir) as directory:
            try:
                fd = _open(self.state_dir, 'assistance-preferences.lock', os.O_RDWR | os.O_CREAT, directory)
            except OSError as exc:
                raise PermissionError('Private settings lock is unsafe') from exc
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or (os.name == 'posix' and (
                        info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600)):
                    raise PermissionError('Private settings lock is unsafe')
                if os.name == 'posix':
                    import fcntl
                    while True:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() >= deadline:
                                raise TimeoutError('Private settings are busy') from None
                            time.sleep(.005)
                yield directory
            finally:
                os.close(fd)

    @staticmethod
    def _validated(value):
        v1_fields = {'schema_version', 'revision', 'core_enabled', 'chat_show', 'privacy_paused', 'root_ids'}
        if (isinstance(value, dict) and set(value) == v1_fields
                and type(value.get('schema_version')) is int and value['schema_version'] == 1):
            value = {**value, 'schema_version': 2,
                     'retain_conversations': True, 'retain_receipts': True}
        fields = {'schema_version', 'revision', 'core_enabled', 'chat_show', 'privacy_paused',
                  'root_ids', 'retain_conversations', 'retain_receipts'}
        if not isinstance(value, dict) or set(value) != fields:
            raise ValueError('Settings schema is invalid')
        if type(value['schema_version']) is not int or value['schema_version'] != 2:
            raise ValueError('Settings version is unsupported')
        if type(value['revision']) is not int or not 0 <= value['revision'] < 2**63:
            raise ValueError('Settings revision is invalid')
        if any(type(value[k]) is not bool for k in (
                'core_enabled', 'chat_show', 'privacy_paused', 'retain_conversations', 'retain_receipts')):
            raise ValueError('Settings choice must be boolean')
        roots = value['root_ids']
        if (not isinstance(roots, list) or len(roots) > 32 or
                any(not isinstance(x, str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,64}', x) for x in roots)
                or len(set(roots)) != len(roots)):
            raise ValueError('Root choices are invalid')
        return value

    def _replace(self, directory, value):
        _replace_json(self.state_dir, directory, _NAME, value)

    def _record(self, directory, legacy_settings=None):
        try:
            raw = _json(_read(self.state_dir, _NAME, directory))
            record = self._validated(raw)
            if isinstance(raw, dict) and raw.get('schema_version') == 1:
                # Publish the lossless v1 migration atomically while holding the settings lock.
                self._replace(directory, record)
            return record
        except FileNotFoundError:
            legacy = legacy_settings
            # A missing preference file does not by itself prove a new account.
            # Preserve the prior retention behavior when known earlier state is
            # present, without opening or changing any of that data.
            names = set(os.listdir(directory if directory is not None else self.state_dir))
            prior_install = (legacy_settings is not None or bool(names & {
                'desktop-settings.json', 'assistance-history.json', 'sessions', 'receipts'}))
            if legacy is None:
                try:
                    legacy = _json(_read(self.state_dir, 'desktop-settings.json', directory))
                except FileNotFoundError:
                    legacy = {}
                except (ValueError, UnicodeError):
                    legacy = {'ai_enabled': False}
            core = not (isinstance(legacy, dict) and legacy.get('ai_enabled') is False)
            record = dict(schema_version=2, revision=0, core_enabled=core, chat_show=True,
                          privacy_paused=False, root_ids=[], retain_conversations=prior_install,
                          retain_receipts=prior_install)
        except (ValueError, UnicodeError):
            quarantine = _NAME + '.corrupt-' + secrets.token_hex(16)
            if directory is None:
                os.rename(self.state_dir / _NAME, self.state_dir / quarantine)
            else:
                os.rename(_NAME, quarantine, src_dir_fd=directory, dst_dir_fd=directory)
            record = dict(schema_version=2, revision=0, core_enabled=False, chat_show=True,
                          privacy_paused=True, root_ids=[], retain_conversations=False, retain_receipts=False)
        self._replace(directory, record)
        return record

    @staticmethod
    def _preferences(record):
        return AssistancePreferences(record['core_enabled'], record['chat_show'], record['privacy_paused'],
                                     tuple(record['root_ids']), record['retain_conversations'],
                                     record['retain_receipts'], record['schema_version'])

    def _load(self, legacy_settings=None):
        with self._locked() as directory:
            return self._preferences(self._record(directory, legacy_settings))

    def load(self):
        return self._load()

    def _change(self, field, value):
        if type(value) is not bool:
            raise ValueError('Settings choice must be boolean')
        with self._locked() as directory:
            record = self._record(directory)
            prior_revision = record['revision']
            # Read and merge under the same per-directory flock; never persist a stale client snapshot.
            record[field] = value
            record['revision'] = prior_revision + 1
            self._validated(record)
            self._replace(directory, record)
            return self._preferences(record)

    def set_chat_show(self, visible: bool):
        return self._change('chat_show', visible)

    def set_privacy_paused(self, paused: bool):
        return self._change('privacy_paused', paused)

    def set_core_enabled(self, enabled: bool):
        return self._change('core_enabled', enabled)

    def set_retain_conversations(self, retain: bool):
        return self._change('retain_conversations', retain)

    def set_retain_receipts(self, retain: bool):
        return self._change('retain_receipts', retain)

    def set_retention_choices(self, retain_conversations: bool, retain_receipts: bool):
        if type(retain_conversations) is not bool or type(retain_receipts) is not bool:
            raise ValueError('Settings choices must be boolean')
        with self._locked() as directory:
            record = self._record(directory)
            record['retain_conversations'] = retain_conversations
            record['retain_receipts'] = retain_receipts
            record['revision'] += 1
            self._validated(record)
            self._replace(directory, record)
            return self._preferences(record)

    def set_root_ids(self, root_ids: tuple[str, ...]):
        """Persist issued roots after the core's confirmed scope transaction.

        IDs in this file are choices, never proof of a registered filesystem
        identity. The manifest revalidates them before every retrieval/effect.
        """
        if type(root_ids) is not tuple:
            raise ValueError('Root choices must be a tuple')
        with self._locked() as directory:
            record = self._record(directory)
            record['root_ids'] = list(root_ids)
            record['revision'] += 1
            self._validated(record)
            self._replace(directory, record)
            return self._preferences(record)

    # -- native core scope migration record ---------------------------------
    #
    # A separate private leaf, because the assistance schema above is locked at
    # version 2 and a migration receipt is a different fact: which owner policy
    # generation this profile was migrated against, and which explicit
    # restrictions had to survive it. It records history; it never selects an
    # index. Retrieval always asks the core for the current owner scope.
    def load_core_scope(self) -> dict:
        with self._locked() as directory:
            try:
                raw = _read(self.state_dir, _CORE_SCOPE_NAME, directory)
            except FileNotFoundError:
                return dict(_CORE_SCOPE_DEFAULT)
            record = _core_scope_validated(_json(raw))
            return record

    def record_core_scope_migration(self, *, generation, restricted_roots=(), exclusions=(),
                                    indexing_paused=False, legacy_selections=0) -> dict:
        """Persist one completed migration, preserving the restrictions it carried."""
        with self._locked() as directory:
            try:
                current = _core_scope_validated(_json(_read(self.state_dir, _CORE_SCOPE_NAME, directory)))
            except FileNotFoundError:
                current = dict(_CORE_SCOPE_DEFAULT)
            record = {
                **current,
                'revision': current['revision'] + 1,
                'owner_policy_generation': generation,
                'preserved_restricted_roots': list(restricted_roots),
                'preserved_exclusions': list(exclusions),
                'preserved_indexing_paused': bool(indexing_paused),
                'legacy_folder_selections': legacy_selections,
                'migrated_unix': int(time.time()),
            }
            record = _core_scope_validated(record)
            _replace_json(self.state_dir, directory, _CORE_SCOPE_NAME, record)
            return record
