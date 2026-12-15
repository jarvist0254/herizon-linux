from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import stat

import pytest


def test_history_store_appends_only_explicit_completed_exchange(tmp_path):
    from li.assistance_history import HistoryStore
    state = tmp_path / 'state'
    unrelated = state / 'conversation.json'
    state.mkdir(mode=0o700)
    unrelated.write_bytes(b'owner data remains byte-exact')

    store = HistoryStore(state)
    assert store.load() == []
    store.append_exchange('What is this system?', 'A local Linux desktop.')

    assert store.load() == [
        {'speaker': 'user', 'text': 'What is this system?'},
        {'speaker': 'assistant', 'text': 'A local Linux desktop.'},
    ]
    assert unrelated.read_bytes() == b'owner data remains byte-exact'


@pytest.mark.parametrize(('query', 'answer'), [('q' * 4097, 'a'), ('q', 'a' * 8193)])
def test_history_store_refuses_oversized_message_without_changing_history(tmp_path, query, answer):
    from li.assistance_history import HistoryStore
    store = HistoryStore(tmp_path / 'state')
    store.append_exchange('kept query', 'kept answer')
    path = tmp_path / 'state' / 'assistance-history.json'
    before = path.read_bytes()

    with pytest.raises(ValueError):
        store.append_exchange(query, answer)

    assert path.read_bytes() == before
    assert store.load()[0]['text'] == 'kept query'


def test_history_store_trims_complete_old_exchanges_to_count_and_byte_caps(tmp_path):
    from li.assistance_history import HistoryStore
    store = HistoryStore(tmp_path / 'state')

    for index in range(40):
        store.append_exchange(f'q{index}', f'a{index}')

    messages = store.load()
    assert len(messages) == 64
    assert len(messages) % 2 == 0
    assert messages[0] == {'speaker': 'user', 'text': 'q8'}
    assert messages[-1] == {'speaker': 'assistant', 'text': 'a39'}
    path = tmp_path / 'state' / 'assistance-history.json'
    assert path.stat().st_size <= 64 * 1024
    payload = json.loads(path.read_text(encoding='utf-8'))
    assert len(payload['messages']) == 64
    assert list((tmp_path / 'state').glob('assistance-history.json.*.tmp')) == []


def test_history_store_trims_by_file_bytes_without_splitting_an_exchange(tmp_path):
    from li.assistance_history import HistoryStore
    store = HistoryStore(tmp_path / 'state')
    for index in range(12):
        store.append_exchange(f'q{index}' * 1024, f'a{index}' * 2048)

    messages = store.load()
    path = tmp_path / 'state' / 'assistance-history.json'
    assert len(messages) < 64
    assert len(messages) % 2 == 0
    assert all(messages[index]['speaker'] == 'user' and messages[index + 1]['speaker'] == 'assistant'
               for index in range(0, len(messages), 2))
    assert messages[-1]['text'] == 'a11' * 2048
    assert path.stat().st_size <= 64 * 1024


def test_corrupt_history_fails_closed_and_preserves_original_bytes(tmp_path):
    from li.assistance_history import HistoryStore
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    path = state / 'assistance-history.json'
    original = b'{"schema":"wrong","messages":[{"speaker":"assistant"}]}'
    path.write_bytes(original)
    path.chmod(0o600)
    store = HistoryStore(state)

    with pytest.raises(ValueError):
        store.load()
    with pytest.raises(ValueError):
        store.append_exchange('new', 'answer')

    assert path.read_bytes() == original
    assert list(state.glob('assistance-history.json.corrupt-*')) == []


@pytest.mark.skipif(os.name != 'posix', reason='Linux ownership and modes require POSIX')
def test_history_file_and_private_state_have_owner_only_modes(tmp_path):
    from li.assistance_history import HistoryStore
    state = tmp_path / 'state'
    store = HistoryStore(state)
    store.append_exchange('question', 'answer')

    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    for name in ('assistance-history.json', 'assistance-preferences.lock'):
        info = (state / name).stat()
        assert info.st_uid == os.getuid()
        assert stat.S_IMODE(info.st_mode) == 0o600


@pytest.mark.skipif(os.name != 'posix', reason='Linux no-follow directory and file checks')
def test_history_store_refuses_directory_and_file_symlinks(tmp_path):
    from li.assistance_history import HistoryStore
    outside = tmp_path / 'outside'
    outside.mkdir(mode=0o700)
    directory_link = tmp_path / 'state-link'
    directory_link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError):
        HistoryStore(directory_link).load()
    assert list(outside.iterdir()) == []

    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    target = tmp_path / 'private-target'
    target.write_bytes(b'untouched')
    (state / 'assistance-history.json').symlink_to(target)
    with pytest.raises(PermissionError):
        HistoryStore(state).append_exchange('query', 'answer')
    assert target.read_bytes() == b'untouched'


def test_concurrent_history_appends_merge_under_shared_directory_lock(tmp_path):
    from li.assistance_history import HistoryStore
    state = tmp_path / 'state'
    stores = [HistoryStore(state) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(store.append_exchange, f'q{index}', f'a{index}')
                   for index, store in enumerate(stores)]
        for future in futures:
            future.result(timeout=5)

    messages = HistoryStore(state).load()
    assert len(messages) == 16
    exchanges = [(messages[index]['text'], messages[index + 1]['text']) for index in range(0, len(messages), 2)]
    assert len(set(exchanges)) == 8
    assert all(answer == 'a' + query[1:] for query, answer in exchanges)


def _append_from_process(state, index):
    from li.assistance_history import HistoryStore
    HistoryStore(Path(state)).append_exchange(f'process-q{index}', f'process-a{index}')


@pytest.mark.skipif(os.name != 'posix', reason='POSIX flock contention uses independent file descriptors')
def test_history_waits_for_a_short_external_writer_without_losing_the_exchange(tmp_path):
    import threading
    from li.assistance_history import HistoryStore
    from li.os_assistance_preferences import PreferencesStore
    state = tmp_path / 'state'
    started = threading.Event()
    def append():
        started.set()
        HistoryStore(state).append_exchange('waiting question', 'saved answer')
    with ThreadPoolExecutor(max_workers=1) as pool:
        with PreferencesStore(state)._locked():
            future = pool.submit(append)
            assert started.wait(1)
            # A healthy atomic writer can hold the shared lock longer than the
            # settings UI's short busy threshold during an fsync.
            threading.Event().wait(.25)
        future.result(timeout=3)
    assert HistoryStore(state).load() == [
        {'speaker': 'user', 'text': 'waiting question'},
        {'speaker': 'assistant', 'text': 'saved answer'},
    ]


@pytest.mark.skipif(os.name != 'posix', reason='POSIX flock serializes independent writer descriptors')
def test_history_waits_for_external_flock_but_refuses_a_stuck_writer_without_changes(tmp_path):
    import fcntl
    import threading
    from li.assistance_history import HistoryStore
    from li.os_assistance_preferences import PreferencesStore
    state = tmp_path / 'state'
    PreferencesStore(state).load()
    lock_fd = os.open(state / 'assistance-preferences.lock', os.O_RDWR)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(HistoryStore(state).append_exchange, 'external question', 'saved answer')
            threading.Event().wait(.25)
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            future.result(timeout=3)
        original = (state / 'assistance-history.json').read_bytes()
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(HistoryStore(state).append_exchange, 'blocked question', 'unwritten answer')
            try:
                with pytest.raises(TimeoutError, match='Private settings are busy'):
                    future.result(timeout=4)
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
        assert (state / 'assistance-history.json').read_bytes() == original
        assert HistoryStore(state).load()[-1]['text'] == 'saved answer'
    finally:
        os.close(lock_fd)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX flock serializes independent writer processes')
def test_independent_process_appends_do_not_overwrite_each_other(tmp_path):
    from li.assistance_history import HistoryStore
    state = tmp_path / 'state'
    with ProcessPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_append_from_process, str(state), index) for index in range(12)]
        for future in futures:
            future.result(timeout=10)

    messages = HistoryStore(state).load()
    exchanges = [(messages[index]['text'], messages[index + 1]['text']) for index in range(0, len(messages), 2)]
    assert len(exchanges) == 12
    assert len(set(exchanges)) == 12
    assert all(answer == 'process-a' + query.removeprefix('process-q') for query, answer in exchanges)


def test_loading_history_after_ui_hide_preserves_same_bytes(tmp_path):
    from li.assistance_history import HistoryStore
    state = tmp_path / 'state'
    first = HistoryStore(state)
    first.append_exchange('visible chat exchange', 'durable local answer')
    path = state / 'assistance-history.json'
    before = path.read_bytes()

    reopened = HistoryStore(state)
    assert reopened.load() == first.load()
    assert path.read_bytes() == before
