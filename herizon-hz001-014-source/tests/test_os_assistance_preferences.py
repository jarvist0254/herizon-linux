import json
import os
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from li.os_assistance_preferences import AssistancePreferences, PreferencesStore


def test_new_profile_enables_core_and_visible_chat(tmp_path):
    prefs = AssistancePreferences.load(tmp_path / 'state')
    assert (prefs.core_enabled, prefs.chat_show, prefs.privacy_paused, prefs.root_ids) == (True, True, False, ())
    assert (prefs.retain_conversations, prefs.retain_receipts, prefs.schema_version) == (True, True, 2)
    record = json.loads((tmp_path / 'state' / 'assistance-preferences.json').read_text(encoding='utf-8'))
    assert record['schema_version'] == 2


def test_v1_settings_migrate_atomically_without_changing_existing_choices(tmp_path):
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    path = state / 'assistance-preferences.json'
    v1 = {'schema_version': 1, 'revision': 19, 'core_enabled': False, 'chat_show': False,
          'privacy_paused': True, 'root_ids': ['docs-a', 'media-b']}
    path.write_text(json.dumps(v1), encoding='utf-8')
    path.chmod(0o600)

    prefs = PreferencesStore(state).load()
    migrated = json.loads(path.read_text(encoding='utf-8'))

    assert (prefs.core_enabled, prefs.chat_show, prefs.privacy_paused, prefs.root_ids) == (
        False, False, True, ('docs-a', 'media-b'))
    assert (prefs.retain_conversations, prefs.retain_receipts, prefs.schema_version) == (True, True, 2)
    assert migrated == {**v1, 'schema_version': 2, 'retain_conversations': True, 'retain_receipts': True}
    assert list(state.glob('*.tmp')) == []


def test_retention_setters_change_only_their_own_choice(tmp_path):
    store = PreferencesStore(tmp_path / 'state')
    before = store.load()
    conversations_off = store.set_retain_conversations(False)
    receipts_off = store.set_retain_receipts(False)

    assert (conversations_off.retain_conversations, conversations_off.retain_receipts) == (False, True)
    assert (receipts_off.retain_conversations, receipts_off.retain_receipts) == (False, False)
    assert (receipts_off.core_enabled, receipts_off.chat_show, receipts_off.privacy_paused,
            receipts_off.root_ids) == (before.core_enabled, before.chat_show, before.privacy_paused, before.root_ids)
    assert json.loads((tmp_path / 'state' / 'assistance-preferences.json').read_text())['revision'] == 2


def test_retention_choices_commit_as_one_atomic_revision(tmp_path):
    store = PreferencesStore(tmp_path / 'state')
    store.load()
    path = tmp_path / 'state' / 'assistance-preferences.json'
    before_revision = json.loads(path.read_text())['revision']

    changed = store.set_retention_choices(False, False)
    record = json.loads(path.read_text())

    assert (changed.retain_conversations, changed.retain_receipts) == (False, False)
    assert record['revision'] == before_revision + 1


def test_retention_choices_write_failure_preserves_both_existing_choices(tmp_path, monkeypatch):
    store = PreferencesStore(tmp_path / 'state')
    store.set_retention_choices(False, True)
    path = tmp_path / 'state' / 'assistance-preferences.json'
    before = path.read_bytes()

    def fail_replace(source, destination, **kwargs):
        raise OSError('fixture atomic replace failure')

    monkeypatch.setattr('li.os_assistance_preferences.os.replace', fail_replace)
    with pytest.raises(OSError, match='fixture atomic replace failure'):
        store.set_retention_choices(True, False)

    assert path.read_bytes() == before
    assert (store.load().retain_conversations, store.load().retain_receipts) == (False, True)
    assert list((tmp_path / 'state').glob('*.tmp')) == []


@pytest.mark.parametrize('legacy,enabled', [({'ai_enabled': False}, False), ({'ai_enabled': True}, True)])
def test_migration_preserves_explicit_core_choice_and_other_state(tmp_path, legacy, enabled):
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    (state / 'conversation.json').write_bytes(b'{"private":"retained"}')
    prefs = AssistancePreferences.load(state, legacy_settings=legacy)
    assert prefs.core_enabled is enabled
    assert prefs.chat_show is True and prefs.privacy_paused is False
    assert (state / 'conversation.json').read_bytes() == b'{"private":"retained"}'
    assert AssistancePreferences.load(state).core_enabled is enabled


def test_migrates_existing_owned_legacy_file_before_any_default_write(tmp_path):
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    legacy = state / 'desktop-settings.json'
    legacy.write_text('{"ai_enabled":false}', encoding='utf-8')
    legacy.chmod(0o600)
    assert PreferencesStore(state).load().core_enabled is False
    assert legacy.read_bytes() == b'{"ai_enabled":false}'


def test_chat_change_does_not_enable_disabled_or_paused_core(tmp_path):
    store = PreferencesStore(tmp_path / 'state')
    store.set_core_enabled(False)
    store.set_privacy_paused(True)
    prefs = store.set_chat_show(False)
    assert (prefs.chat_show, prefs.core_enabled, prefs.privacy_paused) == (False, False, True)
    assert PreferencesStore(tmp_path / 'state').load() == prefs


def test_separate_settings_clients_do_not_lose_concurrent_fields(tmp_path):
    state = tmp_path / 'state'
    first, second = PreferencesStore(state), PreferencesStore(state)
    first.load()
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(first.set_chat_show, False), pool.submit(second.set_privacy_paused, True)]
        for job in jobs:
            job.result()
    prefs = first.load()
    assert (prefs.core_enabled, prefs.chat_show, prefs.privacy_paused) == (True, False, True)
    record = json.loads((state / 'assistance-preferences.json').read_text())
    assert record['revision'] == 2
    assert list(state.glob('*.tmp')) == []


def test_malformed_preferences_are_retained_and_fail_closed(tmp_path):
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    original = state / 'assistance-preferences.json'
    original.write_bytes(b'{"core_enabled":true,"core_enabled":false}')
    original.chmod(0o600)
    prefs = PreferencesStore(state).load()
    assert prefs.core_enabled is False and prefs.privacy_paused is True
    assert prefs.retain_conversations is False and prefs.retain_receipts is False
    quarantine = list(state.glob('assistance-preferences.json.corrupt-*'))
    assert len(quarantine) == 1
    assert quarantine[0].read_bytes() == b'{"core_enabled":true,"core_enabled":false}'


@pytest.mark.skipif(os.name != 'posix', reason='Linux ownership and modes require Linux')
def test_files_and_state_are_private_to_actual_uid(tmp_path):
    state = tmp_path / 'state'
    PreferencesStore(state).load()
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    for name in ('assistance-preferences.json', 'assistance-preferences.lock'):
        info = (state / name).stat()
        assert info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600


@pytest.mark.skipif(os.name != 'posix', reason='Linux symlink and dirfd boundary')
def test_state_symlink_and_writable_directory_are_refused(tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir(mode=0o700)
    link = tmp_path / 'link'
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError):
        PreferencesStore(link).load()
    outside.chmod(0o777)
    with pytest.raises(PermissionError):
        PreferencesStore(outside).load()
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != 'posix', reason='Linux symlink and dirfd boundary')
def test_preferences_leaf_symlink_does_not_read_or_modify_target(tmp_path):
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    outside = tmp_path / 'outside.json'
    outside.write_bytes(b'{"secret":"outside"}')
    (state / 'assistance-preferences.json').symlink_to(outside)
    with pytest.raises(PermissionError):
        PreferencesStore(state).load()
    assert outside.read_bytes() == b'{"secret":"outside"}'


@pytest.mark.parametrize('method', ['set_chat_show', 'set_privacy_paused', 'set_core_enabled',
                                    'set_retain_conversations', 'set_retain_receipts'])
def test_non_boolean_setting_is_refused_without_writing(tmp_path, method):
    store = PreferencesStore(tmp_path / 'state')
    store.load()
    before = (tmp_path / 'state' / 'assistance-preferences.json').read_bytes()
    with pytest.raises(ValueError):
        getattr(store, method)(1)
    assert (tmp_path / 'state' / 'assistance-preferences.json').read_bytes() == before


@pytest.mark.skipif(os.name != 'posix', reason='Actual Linux file lock contention')
def test_external_lock_cannot_block_request_admission_indefinitely(tmp_path):
    import fcntl
    store = PreferencesStore(tmp_path / 'state')
    store.load()
    descriptor = os.open(tmp_path / 'state' / 'assistance-preferences.lock', os.O_RDWR)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    def unlock():
        time.sleep(.5)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    worker = threading.Thread(target=unlock)
    worker.start()
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            store.load()
        assert time.monotonic() - started < .3
    finally:
        worker.join(2)
        os.close(descriptor)


def test_private_state_requires_a_dedicated_directory(tmp_path, monkeypatch):
    """A one-part path (a drive or filesystem root) is never private state."""
    from pathlib import Path
    from li.os_assistance_preferences import private_directory

    def forbid(*args, **kwargs):
        raise AssertionError('A shallow state directory must not be created')

    monkeypatch.setattr(Path, 'mkdir', forbid)
    with pytest.raises(PermissionError, match='dedicated directory'):
        with private_directory(Path(os.path.abspath(os.sep))):
            pass


def test_oversized_but_schema_valid_preferences_fail_closed(tmp_path):
    """The byte budget, not the field validator, is what refuses an oversized file."""
    from li.os_assistance_preferences import _LIMIT, _read
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    original = state / 'assistance-preferences.json'
    valid = {'schema_version': 2, 'revision': 4, 'core_enabled': True, 'chat_show': True,
             'privacy_paused': False, 'root_ids': ['docs-a'], 'retain_conversations': True,
             'retain_receipts': True}
    raw = json.dumps(valid).replace(' ', '\t' * 6000).encode('utf-8')
    assert len(raw) > _LIMIT and json.loads(raw) == valid
    original.write_bytes(raw)
    original.chmod(0o600)

    with pytest.raises(ValueError, match='size limit'):
        _read(state, 'assistance-preferences.json', None)

    prefs = PreferencesStore(state).load()

    assert (prefs.core_enabled, prefs.chat_show, prefs.privacy_paused) == (False, True, True)
    assert (prefs.retain_conversations, prefs.retain_receipts, prefs.root_ids) == (False, False, ())
    quarantine = list(state.glob('assistance-preferences.json.corrupt-*'))
    assert len(quarantine) == 1 and quarantine[0].read_bytes() == raw
    assert json.loads(original.read_text())['revision'] == 0


def test_busy_thread_lock_times_out_instead_of_blocking_admission(tmp_path):
    """Every OS must refuse admission quickly; only the flock is Linux-specific."""
    store = PreferencesStore(tmp_path / 'state')
    store.load()
    held, release = threading.Event(), threading.Event()

    def hold():
        with store._threaded(timeout=5):
            held.set()
            release.wait(5)

    worker = threading.Thread(target=hold)
    worker.start()
    assert held.wait(2), 'fixture holder never acquired the settings lock'
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError, match='busy'):
            store.load()
        assert time.monotonic() - started < 1
    finally:
        release.set()
        worker.join(6)
    assert not worker.is_alive()


@pytest.mark.parametrize('field', ['core_enabled', 'chat_show', 'privacy_paused',
                                   'retain_conversations', 'retain_receipts'])
def test_each_choice_setter_changes_only_its_named_field(tmp_path, field):
    """A single-field setter must never rewrite the rest of the record from defaults."""
    state = tmp_path / 'state'
    store = PreferencesStore(state)
    store.set_core_enabled(False)
    store.set_chat_show(False)
    store.set_privacy_paused(True)
    store.set_retain_conversations(False)
    store.set_retain_receipts(False)
    store.set_root_ids(('docs-a', 'media-b'))
    path = state / 'assistance-preferences.json'
    before = json.loads(path.read_text())

    saved = getattr(store, 'set_' + field)(not before[field])
    record = json.loads(path.read_text())

    assert record[field] is (not before[field])
    assert {key for key in record if record[key] != before[key]} == {field, 'revision'}
    assert record['root_ids'] == ['docs-a', 'media-b']
    assert record['schema_version'] == 2
    assert getattr(saved, field) is (not before[field])


def test_root_choice_setter_changes_only_the_root_field(tmp_path):
    state = tmp_path / 'state'
    store = PreferencesStore(state)
    store.set_core_enabled(False)
    store.set_chat_show(False)
    store.set_privacy_paused(True)
    store.set_retain_conversations(False)
    store.set_retain_receipts(False)
    path = state / 'assistance-preferences.json'
    before = json.loads(path.read_text())

    saved = store.set_root_ids(('docs-a', 'media-b'))
    record = json.loads(path.read_text())

    assert record['root_ids'] == ['docs-a', 'media-b']
    assert {key for key in record if record[key] != before[key]} == {'root_ids', 'revision'}
    assert saved.root_ids == ('docs-a', 'media-b')
    assert (saved.core_enabled, saved.chat_show, saved.privacy_paused) == (False, False, True)
    assert (saved.retain_conversations, saved.retain_receipts) == (False, False)


@pytest.mark.parametrize('roots', [['docs-a'], ('docs-a', 'docs-a'), ('bad id',),
                                   ('x' * 65,), tuple(f'r{i}' for i in range(33))])
def test_invalid_root_choices_are_refused_without_writing(tmp_path, roots):
    state = tmp_path / 'state'
    store = PreferencesStore(state)
    store.load()
    path = state / 'assistance-preferences.json'
    before = path.read_bytes()

    with pytest.raises(ValueError):
        store.set_root_ids(roots)

    assert path.read_bytes() == before
    assert store.load().root_ids == ()
    assert list(state.glob('*.tmp')) == []


def test_unparseable_legacy_settings_refuse_the_core_without_replacing_defaults(tmp_path):
    """The only first-run path that yields core_enabled=False is an unreadable prior choice.

    Fresh defaults are core on with a visible chat.  A present but unparseable
    desktop-settings.json is not evidence that the user wants the core on, so
    admission is refused; it is not the full fail-closed recovery used for a
    corrupt current file, and the legacy bytes are left for a human to inspect.
    """
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    legacy = state / 'desktop-settings.json'
    legacy.write_bytes(b'{"ai_enabled":tru')
    legacy.chmod(0o600)

    prefs = PreferencesStore(state).load()

    assert (prefs.core_enabled, prefs.chat_show, prefs.privacy_paused) == (False, True, False)
    assert (prefs.retain_conversations, prefs.retain_receipts, prefs.root_ids) == (True, True, ())
    assert legacy.read_bytes() == b'{"ai_enabled":tru'
    assert list(state.glob('desktop-settings.json.corrupt-*')) == []
    assert PreferencesStore(state).load() == prefs
