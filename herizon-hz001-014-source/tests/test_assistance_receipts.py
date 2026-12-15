import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from li.assistance_receipts import ReceiptStore


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='receipt descriptor guarantees are Linux/POSIX')


def _read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def test_reserve_then_account_is_durable_private_and_correlated(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    intent = {'action': 'storage.mount', 'target': {'device_id': 'stable-id'}, 'effect': 'Mount selected drive'}
    name = store.reserve('req-1', 'proposal-1', intent=intent)
    path = tmp_path / 'state' / 'receipts' / name

    pending = _read(path)
    assert pending['state'] == 'pending'
    assert pending['request_id'] == 'req-1'
    assert pending['proposal_id'] == 'proposal-1'
    assert pending['intent'] == intent
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    assert store.account('req-1', 'proposal-1', {'state': 'observed', 'message': 'Done'}) == name
    accounted = _read(path)
    assert accounted['state'] == 'accounted'
    assert accounted['result'] == {'state': 'observed', 'message': 'Done'}
    assert accounted['intent'] == intent


def test_cancel_before_dispatch_is_terminal_and_cannot_be_accounted(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    name = store.reserve('req-2', 'proposal-2')
    assert store.cancel_before_dispatch('req-2', 'proposal-2') == name
    assert _read(tmp_path / 'state' / 'receipts' / name)['state'] == 'cancelled_before_dispatch'
    with pytest.raises(ValueError):
        store.account('req-2', 'proposal-2', {'state': 'observed'})


def test_resolved_retention_false_removes_only_exact_record(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    resolved = store.reserve('req-3', 'proposal-3')
    pending = store.reserve('req-4', 'proposal-4')
    assert store.account('req-3', 'proposal-3', {'state': 'observed'}, retain=False) == resolved
    receipts = tmp_path / 'state' / 'receipts'
    assert not (receipts / resolved).exists()
    assert _read(receipts / pending)['state'] == 'pending'


def test_pending_records_are_never_pruned_to_make_count_room(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    for index in range(256):
        store.reserve(f'req-{index}', f'proposal-{index}')
    with pytest.raises((ValueError, OSError)):
        store.reserve('req-overflow', 'proposal-overflow')
    assert len(list((tmp_path / 'state' / 'receipts').glob('*.json'))) == 256
    assert all(_read(path)['state'] == 'pending' for path in (tmp_path / 'state' / 'receipts').glob('*.json'))


def test_only_resolved_records_are_pruned_and_pending_survives(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    for index in range(255):
        store.reserve(f'req-{index}', f'proposal-{index}')
        store.account(f'req-{index}', f'proposal-{index}', {'state': 'observed', 'n': index})
    pending = store.reserve('req-pending', 'proposal-pending')
    newest = store.reserve('req-new', 'proposal-new')
    receipts = tmp_path / 'state' / 'receipts'
    assert _read(receipts / pending)['state'] == 'pending'
    assert _read(receipts / newest)['state'] == 'pending'
    assert len(list(receipts.glob('*.json'))) == 256
    assert not (receipts / 'req-0.json').exists()


def test_account_rejects_wrong_proposal_and_oversized_payload_without_losing_pending(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    name = store.reserve('req-5', 'proposal-5')
    with pytest.raises(ValueError):
        store.account('req-5', 'other-proposal', {'state': 'observed'})
    with pytest.raises(ValueError):
        store.account('req-5', 'proposal-5', {'message': 'x' * 300_000})
    assert _read(tmp_path / 'state' / 'receipts' / name)['state'] == 'pending'


def test_symlink_receipt_directory_and_hardlinked_files_fail_closed(tmp_path):
    state = tmp_path / 'state'
    store = ReceiptStore(state)
    name = store.reserve('req-6', 'proposal-6')
    receipt_dir = state / 'receipts'
    (receipt_dir / name).unlink()
    outside = tmp_path / 'outside.json'
    outside.write_text('{}', encoding='utf-8')
    (receipt_dir / name).symlink_to(outside)
    with pytest.raises((PermissionError, OSError)):
        store.reserve('req-7', 'proposal-7')


def test_corrupt_record_is_not_silently_replaced(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    name = store.reserve('req-8', 'proposal-8')
    path = tmp_path / 'state' / 'receipts' / name
    path.write_text('{broken', encoding='utf-8')
    with pytest.raises(ValueError):
        store.account('req-8', 'proposal-8', {'state': 'observed'})
    assert path.read_text(encoding='utf-8') == '{broken'


def test_byte_capacity_failure_keeps_pending_evidence(tmp_path, monkeypatch):
    import li.assistance_receipts as receipts_module
    monkeypatch.setattr(receipts_module, '_MAX_TOTAL_BYTES', 400)
    store = ReceiptStore(tmp_path / 'state')
    first = store.reserve('req-byte-1', 'proposal-byte-1')
    second = store.reserve('req-byte-2', 'proposal-byte-2')
    with pytest.raises(ValueError, match='unresolved'):
        store.reserve('req-byte-3', 'proposal-byte-3')
    receipts = tmp_path / 'state' / 'receipts'
    assert _read(receipts / first)['state'] == 'pending'
    assert _read(receipts / second)['state'] == 'pending'
    assert not (receipts / 'req-byte-3.json').exists()


def test_failed_atomic_account_replacement_preserves_pending(tmp_path, monkeypatch):
    import li.assistance_receipts as receipts_module
    store = ReceiptStore(tmp_path / 'state')
    name = store.reserve('req-atomic', 'proposal-atomic')
    real_replace = receipts_module.os.replace

    def fail_replace(*args, **kwargs):
        raise OSError('injected atomic replace failure')

    monkeypatch.setattr(receipts_module.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='injected'):
        store.account('req-atomic', 'proposal-atomic', {'state': 'observed'})
    monkeypatch.setattr(receipts_module.os, 'replace', real_replace)
    receipts = tmp_path / 'state' / 'receipts'
    assert _read(receipts / name)['state'] == 'pending'
    assert not list(receipts.glob('.receipt-*.tmp'))


def test_hardlinked_receipt_and_lock_are_rejected(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    name = store.reserve('req-link', 'proposal-link')
    receipt_dir = tmp_path / 'state' / 'receipts'
    os.link(receipt_dir / name, tmp_path / 'hardlink.json')
    with pytest.raises(PermissionError):
        store.reserve('req-next', 'proposal-next')


def test_resolved_records_are_idempotent_but_not_reinterpreted(tmp_path):
    store = ReceiptStore(tmp_path / 'state')
    name = store.reserve('req-repeat', 'proposal-repeat')
    assert store.account('req-repeat', 'proposal-repeat', {'state': 'observed'}) == name
    assert store.account('req-repeat', 'proposal-repeat', {'state': 'observed'}) == name
    with pytest.raises(ValueError):
        store.account('req-repeat', 'proposal-repeat', {'state': 'failed'})


def test_concurrent_reserves_keep_each_record(tmp_path):
    state = tmp_path / 'state'
    script = """from li.assistance_receipts import ReceiptStore
import sys
ReceiptStore(sys.argv[1]).reserve(sys.argv[2], 'proposal-' + sys.argv[2])
"""
    env = dict(os.environ)
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    children = [subprocess.Popen([sys.executable, '-c', script, str(state), f'req-{i}'], env=env)
                for i in range(8)]
    assert [child.wait(timeout=10) for child in children] == [0] * 8
    receipts = list((state / 'receipts').glob('*.json'))
    assert len(receipts) == 8
    assert {record['request_id'] for record in map(_read, receipts)} == {f'req-{i}' for i in range(8)}
