import dataclasses
import os
import shutil
import socket
import stat
import tempfile
import threading
import time
from pathlib import Path

import pytest

from li.os_assistance_client import AssistanceClient
from li.os_assistance_protocol import RequestEnvelope, validate_request
from li.os_assistance_service import AssistanceService, connected_peer_uid

pytestmark = pytest.mark.skipif(not hasattr(socket, 'SO_PEERCRED'), reason='Requires actual Linux Unix socket credentials')
CONTEXT = {'client': 'bubble', 'root_ids': [], 'shell': 'none'}


def test_socket_responses_bind_status_and_accepted_work_to_owned_session(tmp_path):
    from li.assistance_session import session_token
    token=session_token('test-login',':0')
    model=OwnedModel()
    service=AssistanceService(tmp_path/'session-run',tmp_path/'session-state',
        model_factory=lambda:model,session_token=token)
    client=AssistanceClient(service.runtime_dir,expected_session_token=token)
    service.start()
    try:
        status=client.request('status',{},CONTEXT)
        assert status['payload']['session_token']==token
        accepted=client.request('explain',{'query':'test request'},CONTEXT)
        assert accepted['state']=='accepted' and accepted['payload']['session_token']==token
        completed=client.wait(accepted['request_id'],timeout=2)
        assert completed['state']=='complete' and completed['payload']['session_token']==token
    finally:
        service.stop()


def test_unbound_wire_request_cannot_enter_session_bound_core_after_handover(tmp_path):
    from li.assistance_session import session_token
    token=session_token('new-login',':1')
    model=OwnedModel()
    service=AssistanceService(tmp_path/'handover-run',tmp_path/'handover-state',
        model_factory=lambda:model,session_token=token)
    service.start()
    try:
        stale=AssistanceClient(service.runtime_dir)
        reply=stale.request('explain',{'query':'stale display request'},CONTEXT)
        assert reply['state']=='unavailable' and reply['error']['code']=='session_affinity_unavailable'
        assert not service._jobs and model.calls==0
    finally:
        service.stop()


class OwnedModel:
    def __init__(self, *, wait=False, slow_close=False):
        self.started = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.close_release = threading.Event()
        if not slow_close:
            self.close_release.set()
        if not wait:
            self.release.set()
        self.calls = 0

    def run(self, operation, payload):
        self.calls += 1
        self.started.set()
        self.release.wait(5)
        return {'answer': 'Owned test result'}

    def cancel(self, request_id):
        self.release.set()

    def close(self):
        self.close_release.wait(5)
        self.release.set()
        self.closed.set()


@pytest.fixture
def running(tmp_path):
    models = []
    services = []

    def create(model=None, clock=time.monotonic, operations=None, invalidators=()):
        model = model or OwnedModel()
        models.append(model)
        runtime = tmp_path / f'run-{len(services)}'
        service = AssistanceService(runtime, tmp_path / f'state-{len(services)}', model_factory=lambda: model, clock=clock)
        for operation, handler in (operations or {}).items():
            service.register_operation(operation, handler)
        for invalidator in invalidators:
            service.register_proposal_invalidator(invalidator)
        service.start()
        services.append(service)
        return service, AssistanceClient(runtime), model

    yield create
    for model in models:
        model.release.set()
        model.close_release.set()
    for service in services:
        service.stop()


def eventually(check, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.01)
    assert check()


def test_kernel_socket_peer_credentials_match_actual_uid():
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        assert connected_peer_uid(left) == os.getuid()
    finally:
        left.close()
        right.close()


def test_private_socket_and_real_client_complete_work(running):
    service, client, model = running()
    info = (service.runtime_dir / 'assistance.sock').stat()
    assert info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600
    assert stat.S_IMODE(service.runtime_dir.stat().st_mode) == 0o700
    accepted = client.request('explain', {'query': 'overview'}, CONTEXT)
    assert accepted['state'] == 'accepted'
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'complete' and result['payload']['result'] == {'answer': 'Owned test result'}
    assert model.calls == 1


def test_registered_explain_falls_back_only_when_adapter_returns_none(running):
    service,client,model=running(operations={'explain':lambda payload,context:None})
    accepted=client.request('explain',{'query':'unrecognized workflow'},CONTEXT)
    result=client.wait(accepted['request_id'],timeout=2)
    assert result['payload']['result']=={'answer':'Owned test result'}
    assert model.calls==1


def test_cancel_completed_preview_invalidates_stored_action(running):
    invalidations=[]
    service,client,model=running(operations={'propose':lambda payload,context:{'proposal':{'proposal_id':'p1'}}},
                               invalidators=(lambda:invalidations.append('cancel'),))
    accepted=client.request('propose',{'capability_id':'apps.open','target_id':'terminal','arguments':{}},CONTEXT)
    assert client.wait(accepted['request_id'],timeout=2)['state']=='complete'
    assert invalidations==[]
    assert client.cancel(accepted['request_id'])['payload']['cancel_acknowledged']
    assert invalidations==['cancel']
    assert model.calls==0


def test_disconnect_and_status_polling_do_not_cancel_core(running):
    service, client, model = running(OwnedModel(wait=True))
    accepted = client.request('explain', {'query': 'first'}, CONTEXT)
    assert model.started.wait(1)
    second_client = AssistanceClient(service.runtime_dir)
    assert second_client.request('status', {}, CONTEXT)['payload']['core_enabled'] is True
    model.release.set()
    assert second_client.wait(accepted['request_id'], timeout=2)['state'] == 'complete'
    assert not model.closed.is_set()


def test_eight_waiting_jobs_and_one_active_are_bounded(running):
    service, client, model = running(OwnedModel(wait=True))
    first = client.request('explain', {'query': 'active'}, CONTEXT)
    assert first['state'] == 'accepted' and model.started.wait(1)
    for i in range(8):
        assert client.request('explain', {'query': f'queued {i}'}, CONTEXT)['state'] == 'accepted'
    assert client.request('explain', {'query': 'overflow'}, CONTEXT)['state'] == 'busy'
    assert model.calls == 1


def test_duplicate_id_changed_payload_is_refused_and_same_payload_does_not_reenqueue(running):
    service, client, model = running(OwnedModel(wait=True))
    original = client.request('explain', {'query': 'original'}, CONTEXT, request_id='stable-id')
    assert model.started.wait(1)
    replay = client.request('explain', {'query': 'original'}, CONTEXT, request_id='stable-id')
    assert replay['state'] == 'accepted' and replay['request_id'] == original['request_id']
    changed = client.request('explain', {'query': 'changed'}, CONTEXT, request_id='stable-id')
    assert changed['state'] == 'refused' and changed['error']['code'] == 'duplicate_request'
    assert model.calls == 1


def test_cancel_ack_is_responsive_and_terminal_cancel_waits_for_owned_teardown(running):
    service, client, model = running(OwnedModel(wait=True, slow_close=True))
    accepted = client.request('explain', {'query': 'work'}, CONTEXT)
    assert model.started.wait(1)
    started = time.monotonic()
    reply = client.cancel(accepted['request_id'])
    assert time.monotonic() - started < 1
    assert reply['state'] == 'complete' and reply['payload']['cancel_acknowledged'] is True
    status = client.request('status', {'target_request_id': accepted['request_id']}, CONTEXT)
    assert status['payload']['request_state'] != 'cancelled'
    model.close_release.set()
    assert client.wait(accepted['request_id'], timeout=2)['state'] == 'cancelled'
    assert model.closed.is_set()


def test_privacy_settings_apply_promptly_without_blocking_on_slow_close(running):
    service, client, model = running(OwnedModel(wait=True, slow_close=True))
    client.request('explain', {'query': 'work'}, CONTEXT)
    assert model.started.wait(1)
    service.preferences.set_privacy_paused(True)
    eventually(lambda: client.request('status', {}, CONTEXT)['payload']['privacy_paused'], timeout=1)
    assert client.request('explain', {'query': 'new'}, CONTEXT)['state'] == 'unavailable'
    assert model.calls == 1
    model.close_release.set()
    eventually(model.closed.is_set)


def test_chat_hide_does_not_stop_active_model(running):
    service, client, model = running(OwnedModel(wait=True))
    client.request('explain', {'query': 'work'}, CONTEXT)
    assert model.started.wait(1)
    service.preferences.set_chat_show(False)
    eventually(lambda: client.request('status', {}, CONTEXT)['payload']['chat_show'] is False)
    assert not model.closed.is_set()
    assert client.request('status', {}, CONTEXT)['payload']['core_enabled'] is True


def test_hide_close_reopen_clients_reuse_same_core_model_worker(tmp_path):
    created = []

    def counted_factory():
        model = OwnedModel()
        created.append(model)
        return model

    runtime = tmp_path / 'reopen-run'
    service = AssistanceService(runtime, tmp_path / 'reopen-state', model_factory=counted_factory)
    service.start()
    try:
        first = AssistanceClient(runtime)
        accepted = first.request('explain', {'query': 'first chat'}, CONTEXT)
        assert first.wait(accepted['request_id'], timeout=2)['state'] == 'complete'
        # Hiding the chat window is a UI choice: the core model stays hot with
        # the same identity, never replaced by another model worker.
        service.preferences.set_chat_show(False)
        eventually(lambda: service.preferences.load().chat_show is False)
        assert len(created) == 1 and not created[0].closed.is_set()
        # Close and reopen the chat client: a fresh IPC connection to the same
        # service must observe the exact same loaded core, not a new worker.
        reopened = AssistanceClient(runtime)
        status = reopened.request('status', {}, CONTEXT)
        assert status['state'] == 'complete' and status['payload']['model_loaded'] is True
        accepted = reopened.request('explain', {'query': 'after reopen'}, CONTEXT)
        assert reopened.wait(accepted['request_id'], timeout=2)['state'] == 'complete'
        # Exactly one model worker was ever constructed and it served both turns.
        assert len(created) == 1 and created[0].calls == 2
        assert not created[0].closed.is_set()
    finally:
        service.stop()


def test_initiating_client_crash_does_not_cancel_owned_work_and_new_client_retrieves_result(running):
    service, client, model = running(OwnedModel(wait=True))
    accepted = client.request('explain', {'query': 'survive crash'}, CONTEXT)
    assert model.started.wait(1)
    # The chat client goes away mid-work; owned inference must keep running to
    # completion and the completed state stays addressable by the same ID.
    model.release.set()
    reopened = AssistanceClient(service.runtime_dir)
    result = reopened.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'complete'
    assert model.calls == 1 and not model.closed.is_set()


def test_teardown_reads_model_published_before_its_thread_runs(tmp_path, monkeypatch):
    """The factory can finish before the cancellation helper is scheduled."""
    from types import SimpleNamespace
    published = OwnedModel()
    service = AssistanceService(tmp_path / 'late-closer-run', tmp_path / 'late-closer-state',
                                model_factory=lambda: published)
    job = SimpleNamespace(worker_done=False, teardown_done=False,
                          envelope=SimpleNamespace(request_id='late-construction'))
    finished = []
    monkeypatch.setattr(service, '_finish_cancel', lambda item: finished.append(item))

    class DelayedTeardownThread:
        def __init__(self, *, target, daemon, name):
            assert daemon and name == 'Herizon-owned-teardown'
            self.target = target

        def start(self):
            # Force publication and worker completion after _close_model captured
            # None, but before the closer can enter its wait loop.
            service._model = published
            job.worker_done = True
            self.target()

    monkeypatch.setattr(threading, 'Thread', DelayedTeardownThread)
    service._close_model(job)
    assert published.closed.is_set()
    assert job.teardown_done and finished == [job]
    assert service._model is None and not service._closing


def test_cancel_during_slow_model_construction_creates_exactly_one_worker(tmp_path):
    factory_entered, release_factory = threading.Event(), threading.Event()
    constructed = []

    def slow_factory():
        factory_entered.set()
        assert release_factory.wait(5)
        model = OwnedModel()
        constructed.append(model)
        return model

    runtime = tmp_path / 'factory-run'
    service = AssistanceService(runtime, tmp_path / 'factory-state', model_factory=slow_factory)
    service.start()
    try:
        client = AssistanceClient(runtime)
        accepted = client.request('explain', {'query': 'build'}, CONTEXT)
        # Cancel lands while the owned worker is still inside its constructor.
        assert factory_entered.wait(1)
        reply = client.cancel(accepted['request_id'])
        assert reply['state'] == 'complete' and reply['payload']['cancel_acknowledged'] is True
        release_factory.set()
        assert client.wait(accepted['request_id'], timeout=2)['state'] == 'cancelled'
        # Exactly one model was created for the cancelled turn and it was torn down.
        assert len(constructed) == 1 and constructed[0].closed.is_set()
        # New work after the teardown creates one fresh worker; never a duplicate.
        again = client.request('explain', {'query': 'after teardown'}, CONTEXT)
        assert client.wait(again['request_id'], timeout=2)['state'] == 'complete'
        assert len(constructed) == 2 and constructed[1].calls == 1
    finally:
        service.stop()


def test_concurrent_duplicate_clicks_execute_once_across_connections(running):
    service, client, model = running(OwnedModel(wait=True))
    second = AssistanceClient(service.runtime_dir)
    first_click = client.request('explain', {'query': 'double click'}, CONTEXT, request_id='click-1')
    assert first_click['state'] == 'accepted'
    # A concurrent re-click from a separate chat connection must map to the same
    # running job instead of enqueueing duplicate inference.
    duplicate = second.request('explain', {'query': 'double click'}, CONTEXT, request_id='click-1')
    assert duplicate['state'] == 'accepted' and duplicate['request_id'] == first_click['request_id']
    model.release.set()
    assert client.wait(first_click['request_id'], timeout=2)['state'] == 'complete'
    assert model.calls == 1


def test_pause_blocks_admission_and_resume_readmits_owned_work(running):
    service, client, model = running()
    service.set_paused(True)
    assert client.request('explain', {'query': 'during pause'}, CONTEXT)['state'] == 'unavailable'
    assert model.calls == 0
    service.set_paused(False)
    accepted = client.request('explain', {'query': 'after resume'}, CONTEXT)
    assert accepted['state'] == 'accepted'
    assert client.wait(accepted['request_id'], timeout=2)['state'] == 'complete'
    assert model.calls == 1


def test_work_deadline_is_enforced_independently_of_model_http_timeout(running):
    now = [100.0]
    service, client, model = running(OwnedModel(wait=True), clock=lambda: now[0])
    accepted = client.request('explain', {'query': 'work'}, CONTEXT)
    assert model.started.wait(1)
    now[0] = 160.01
    eventually(model.closed.is_set)
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'error' and result['error']['code'] == 'work_deadline'


def test_idle_eviction_leaves_socket_available(running):
    now = [100.0]
    service, client, model = running(clock=lambda: now[0])
    accepted = client.request('explain', {'query': 'work'}, CONTEXT)
    assert client.wait(accepted['request_id'], timeout=2)['state'] == 'complete'
    now[0] = 161.0
    eventually(model.closed.is_set)
    assert client.request('status', {}, CONTEXT)['state'] == 'complete'
    assert (service.runtime_dir / 'assistance.sock').is_socket()


def test_forged_uid_or_unvalidated_operation_cannot_reach_model(running):
    service, client, model = running()
    request = validate_request(dict(protocol_version=1, request_id='peer-1', operation='explain', payload={'query':'work'}, context=CONTEXT))
    assert service.handle(request, os.getuid() + 1).state == 'refused'
    invalid = dataclasses.replace(request, operation='shell')
    assert service.handle(invalid, os.getuid()).state == 'refused'
    assert model.calls == 0


def test_stale_non_socket_is_not_unlinked(tmp_path):
    runtime = tmp_path / 'run'
    runtime.mkdir(mode=0o700)
    leaf = runtime / 'assistance.sock'
    leaf.write_bytes(b'owned-file')
    leaf.chmod(0o600)
    service = AssistanceService(runtime, tmp_path / 'state', model_factory=OwnedModel)
    with pytest.raises(PermissionError):
        service.start()
    assert leaf.read_bytes() == b'owned-file'


def test_settings_contention_does_not_kill_service_or_break_status(running):
    import fcntl
    service, client, model = running()
    fd = os.open(service.state_dir/'assistance-preferences.lock', os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        time.sleep(.15)
        result = client.request('status', {}, CONTEXT)
        assert result['state'] == 'complete'
        assert result['payload']['settings_state'] == 'unavailable'
        assert result['payload']['privacy_paused'] is True
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    eventually(lambda: client.request('status', {}, CONTEXT)['payload']['settings_state'] == 'available')


def test_large_result_is_refused_before_nested_status_exceeds_wire_limit(running):
    class LargeResult(OwnedModel):
        def run(self, operation, payload):
            return {'blob': 'x' * (256 * 1024 - 190)}
    service, client, _ = running(LargeResult())
    accepted = client.request('explain', {'query':'work'}, CONTEXT)
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'error'
    assert result['error']['code'] == 'work_result_too_large'


def test_cancelled_dispatched_action_retains_observed_receipt(running):
    import json
    entered, release = threading.Event(), threading.Event()
    observed = {'receipt': {'state': 'observed', 'after': {'mounted': True}}}
    def confirm(payload, context):
        entered.set()
        assert release.wait(2)
        return observed
    service, client, _ = running(operations={'confirm': confirm})
    accepted = client.request('confirm', {'proposal_id': 'proposal-1'}, CONTEXT)
    assert entered.wait(1)
    try:
        assert client.cancel(accepted['request_id'])['payload']['cancel_acknowledged'] is True
    finally:
        release.set()
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'cancelled'
    assert result['payload']['result'] == observed
    receipt = json.loads((service.state_dir/'receipts'/f"{accepted['request_id']}.json").read_text())
    assert receipt['state'] == 'accounted' and receipt['result'] == observed


def test_cancel_after_reservation_before_dispatch_resolves_receipt_as_no_effect(running, monkeypatch):
    import json
    reserved, release = threading.Event(), threading.Event()
    calls = []
    service, client, _ = running(operations={'confirm': lambda *_: calls.append(True) or {}})
    original = service._write_effect_receipt
    def reserve_then_wait(job, result=None):
        original(job, result)
        if result is None:
            reserved.set()
            assert release.wait(2)
    monkeypatch.setattr(service, '_write_effect_receipt', reserve_then_wait)
    accepted = client.request('confirm', {'proposal_id': 'cancel-before-dispatch'}, CONTEXT)
    assert reserved.wait(1)
    try:
        client.cancel(accepted['request_id'])
    finally:
        release.set()
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'cancelled'
    assert calls == []
    receipt = json.loads((service.state_dir / 'receipts' / (accepted['request_id'] + '.json')).read_text())
    assert receipt['state'] == 'cancelled_before_dispatch'
    assert result['payload']['receipt_state'] == 'cancelled_before_dispatch'


def test_failed_action_reports_uncertainty_and_retains_pending_receipt(running):
    import json
    entered, release = threading.Event(), threading.Event()
    def confirm(payload, context):
        entered.set()
        assert release.wait(2)
        raise OSError('Postcondition could not be read')
    service, client, _ = running(operations={'confirm': confirm})
    accepted = client.request('confirm', {'proposal_id': 'proposal-2'}, CONTEXT)
    assert entered.wait(1)
    try:
        client.cancel(accepted['request_id'])
    finally:
        release.set()
    result = client.wait(accepted['request_id'], timeout=2)
    assert 'uncertain' in result['payload']['effect_state'].lower()
    receipt = json.loads((service.state_dir/'receipts'/f"{accepted['request_id']}.json").read_text())
    assert receipt['state'] == 'pending'


def test_completed_action_without_retention_returns_result_but_keeps_no_record(running):
    observed = {'receipt': {'state': 'observed', 'after': {'mounted': True}}}
    service, client, _ = running(operations={'confirm': lambda *_: observed})
    service.preferences.set_retain_receipts(False)
    eventually(lambda: client.request('status', {}, CONTEXT)['payload']['retain_receipts'] is False)
    accepted = client.request('confirm', {'proposal_id': 'private-action'}, CONTEXT)
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'complete' and result['payload']['result'] == observed
    assert result['payload']['receipt_state'] == 'accounted'
    assert result['payload']['receipt_retained'] is False
    assert list((service.state_dir/'receipts').glob('*.json')) == []


def test_invalid_effect_result_is_uncertain_and_never_reported_complete(running):
    import json
    service, client, _ = running(operations={'confirm': lambda *_: None})
    accepted = client.request('confirm', {'proposal_id': 'invalid-adapter-result'}, CONTEXT)
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'error'
    assert result['error']['code'] == 'invalid_effect_result'
    assert result['payload']['receipt_state'] == 'pending'
    assert 'uncertain' in result['payload']['effect_state'].lower()
    receipt = json.loads((service.state_dir/'receipts'/(accepted['request_id']+'.json')).read_text())
    assert receipt['state'] == 'pending'


def test_uncertain_action_keeps_typed_intent_when_retention_is_disabled(running):
    import json
    entered, release = threading.Event(), threading.Event()
    def confirm(*_):
        entered.set()
        assert release.wait(2)
        raise OSError('Postcondition could not be read')
    service, client, _ = running(operations={'confirm': confirm})
    service.preferences.set_retain_receipts(False)
    eventually(lambda: client.request('status', {}, CONTEXT)['payload']['retain_receipts'] is False)
    # The provider is a trusted pre-start adapter seam; the test substitutes its
    # cached output without introducing model or wire authority.
    intent = {'capability_id': 'storage.mount', 'target_id': 'owned-data-fixture'}
    service._receipt_intent_provider = lambda proposal_id: intent
    accepted = client.request('confirm', {'proposal_id': 'uncertain-private-action'}, CONTEXT)
    assert entered.wait(1)
    try:
        client.cancel(accepted['request_id'])
    finally:
        release.set()
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['payload']['receipt_state'] == 'pending'
    assert result['payload']['receipt_retained'] is True
    receipt = json.loads((service.state_dir/'receipts'/(accepted['request_id']+'.json')).read_text())
    assert receipt['state'] == 'pending' and receipt['intent'] == intent


def test_unsafe_receipt_directory_prevents_action_dispatch(running, tmp_path):
    calls = []
    service, client, _ = running(operations={'confirm': lambda *_: calls.append(True) or {}})
    outside = tmp_path/'outside'
    outside.mkdir()
    (service.state_dir/'receipts').symlink_to(outside, target_is_directory=True)
    accepted = client.request('confirm', {'proposal_id': 'proposal-3'}, CONTEXT)
    result = client.wait(accepted['request_id'], timeout=2)
    assert result['state'] == 'error'
    assert calls == [] and list(outside.iterdir()) == []


def test_cancelled_proposal_created_late_is_invalidated_before_terminal_status(running):
    entered, release = threading.Event(), threading.Event()
    live = []
    def propose(payload, context):
        entered.set()
        assert release.wait(2)
        live.append('late-proposal')
        return {'proposal_id': 'late-proposal'}
    service, client, _ = running(operations={'propose': propose}, invalidators=[live.clear])
    accepted = client.request('propose', {'capability_id': 'storage.mount', 'target_id': 'device-1', 'arguments': {}}, CONTEXT)
    assert entered.wait(1)
    try:
        client.cancel(accepted['request_id'])
    finally:
        release.set()
    assert client.wait(accepted['request_id'], timeout=2)['state'] == 'cancelled'
    assert live == []


def test_full_bounded_id_table_keeps_cancel_and_status_responsive(running):
    service, client, model = running(OwnedModel(wait=True))
    accepted = client.request('explain', {'query': 'work'}, CONTEXT)
    assert model.started.wait(1)
    for index in range(255):
        assert client.request('status', {}, CONTEXT, request_id=f'poll-{index}')['state'] == 'complete'
    assert client.request('explain', {'query': 'another'}, CONTEXT)['state'] == 'busy'
    assert client.cancel(accepted['request_id'])['state'] == 'complete'
    assert client.wait(accepted['request_id'], timeout=2)['state'] == 'cancelled'
    assert len(service._jobs) <= 256


def test_failed_adapter_invalidation_keeps_status_live_and_effects_refused(running):
    def broken_invalidation():
        raise OSError('Adapter failed to invalidate its proposals')
    calls = []
    service, client, _ = running(operations={'confirm': lambda *_: calls.append(True) or {}}, invalidators=[broken_invalidation])
    assert service.set_paused(True)['privacy_paused'] is True
    assert client.request('status', {}, CONTEXT)['payload']['proposal_state'] == 'unavailable'
    service.set_paused(False)
    assert client.request('confirm', {'proposal_id': 'proposal-4'}, CONTEXT)['state'] == 'unavailable'
    assert calls == []


@pytest.mark.skipif(os.getuid() != 0 if hasattr(os,'getuid') else True,
                    reason='A controlled second-UID credential fixture requires disposable Linux root')
def test_second_uid_kernel_peer_is_refused_not_only_a_forged_argument():
    import array
    control, child_control = socket.socketpair()
    child = os.fork()
    if child == 0:
        try:
            control.close()
            os.setgid(65534)
            os.setuid(65534)
            left, right = socket.socketpair()
            child_control.sendmsg([b'fd'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i',[left.fileno()]))])
            left.close()
            right.close()
            os._exit(0)
        except BaseException:
            os._exit(1)
    child_control.close()
    control.settimeout(2)
    try:
        _, ancillary, _, _ = control.recvmsg(16, socket.CMSG_SPACE(array.array('i').itemsize))
        descriptors = array.array('i')
        descriptors.frombytes(ancillary[0][2][:descriptors.itemsize])
        with socket.socket(fileno=descriptors[0]) as actual_second_uid_socket:
            with pytest.raises(PermissionError):
                connected_peer_uid(actual_second_uid_socket)
    finally:
        control.close()
        _, status = os.waitpid(child, 0)
        assert os.waitstatus_to_exitcode(status) == 0


class _StubApps:
    """Trusted test double for registered applications; records launches."""

    def __init__(self, digest='a' * 64):
        self.digest = digest
        self.calls = []

    def snapshot(self, app_id):
        if app_id != 'terminal':
            raise PermissionError('Missing registered app')
        from li.os_assistance_protocol import TargetIdentity
        return TargetIdentity('application', app_id, 'Terminal', self.digest)

    def open(self, app_id, expected, *, document_fd=None):
        from li.os_assistance_protocol import Receipt
        self.calls.append(app_id)
        return Receipt('apps.open', expected, {}, {'window_id': 'test-window'}, 'observed', (), ())


class _StubKnowledge:
    inventory_generation = 'c' * 64

    def explain(self, query, shell):
        from li.os_assistance_protocol import Explanation
        return Explanation('unknown', 'unknown', (), (), ('unverified',))

    def suggest(self, line, cursor, shell):
        return []


def _short_runtime_dir(request):
    # AF_UNIX paths are capped near 107 bytes; per-test pytest directories can
    # already consume most of that budget. Keep only the socket directory short:
    # mkdtemp is unique per call and owner-only (0700) by default, and the
    # service still enforces its private-directory ownership checks at start.
    # State, manifest and cache stay under tmp_path for normal pytest cleanup.
    runtime = Path(tempfile.mkdtemp(prefix='hz-rt-'))
    request.addfinalizer(lambda: shutil.rmtree(runtime, ignore_errors=True))
    return runtime


def _wired_assistance(tmp_path, name, request, *, apps=None, model=None, invalidators=()):
    from li.file_manifest import FileManifest
    from li.os_assistance_client import AssistanceClient
    from li.os_assistance_dispatch import AssistanceDispatch
    runtime = _short_runtime_dir(request)
    state = tmp_path / f'{name}-state'
    service = AssistanceService(runtime, state, model_factory=lambda: model or OwnedModel())
    for invalidator in invalidators:
        service.register_proposal_invalidator(invalidator)
    manifest = FileManifest(tmp_path / f'{name}-manifest', tmp_path / f'{name}-cache')
    dispatcher = AssistanceDispatch(service.preferences, manifest=manifest,
                                    knowledge=_StubKnowledge(), apps=apps or _StubApps())
    dispatcher.wire(service)
    client = AssistanceClient(runtime)
    service.start()
    return service, client, manifest, dispatcher


def test_explain_app_request_opens_through_durable_confirm_path(tmp_path, request):
    import json
    apps = _StubApps()
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-effect', request, apps=apps)
    try:
        accepted = client.request('explain', {'query': 'open terminal for me'}, CONTEXT)
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'complete'
        payload = result['payload']['result']
        assert payload['answer'] == 'Terminal is now open on this desktop.'
        assert payload['receipt']['state'] == 'observed'
        assert payload['receipt']['target']['stable_id'] == 'terminal'
        assert 'auto_confirm' not in payload
        assert apps.calls == ['terminal']
        receipt = json.loads((service.state_dir / 'receipts' / f"{accepted['request_id']}.json").read_text())
        assert receipt['state'] == 'accounted'
        assert receipt['result']['receipt']['state'] == 'observed'
    finally:
        manifest.close()
        service.stop()


@pytest.mark.parametrize(
    ('launch_state', 'expected_answer'),
    [
        ('not_started', 'Could not inspect Terminal windows; no launch was attempted.'),
        ('started', 'Terminal was started but its window could not be verified.'),
    ],
)
def test_explain_effect_reports_uncertain_outcome_truthfully(tmp_path, request,
                                                             launch_state, expected_answer):
    class UncertainApps:
        def snapshot(self, app_id):
            from li.os_assistance_protocol import TargetIdentity
            return TargetIdentity('application', app_id, 'Terminal', 'a' * 64)

        def open(self, app_id, expected, *, document_fd=None):
            from li.os_assistance_protocol import Receipt
            return Receipt('apps.open', expected, {}, {'launch': launch_state}, 'uncertain', (), ())

    import json
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-uncertain', request, apps=UncertainApps())
    try:
        accepted = client.request('explain', {'query': 'open terminal'}, CONTEXT)
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'complete'
        payload = result['payload']['result']
        # The answer and the durable receipt must state the real uncertainty
        # instead of polishing it into a success claim.
        assert payload['state'] == 'uncertain'
        assert expected_answer in payload['answer']
        assert 'now open' not in payload['answer']
        if launch_state == 'not_started':
            assert 'was started' not in payload['answer']
            assert 'Check the desktop before trying again' not in payload['answer']
        else:
            assert 'Check the desktop' in payload['answer']
        receipt = json.loads((service.state_dir / 'receipts' / f"{accepted['request_id']}.json").read_text())
        assert receipt['state'] == 'accounted'
        assert receipt['result']['receipt']['state'] == 'uncertain'
    finally:
        manifest.close()
        service.stop()


def test_explain_effect_receipt_failure_blocks_launch(tmp_path, request):
    apps = _StubApps()
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-receipt-fail', request, apps=apps)
    try:
        outside = tmp_path / 'outside'
        outside.mkdir()
        (service.state_dir / 'receipts').symlink_to(outside, target_is_directory=True)
        accepted = client.request('explain', {'query': 'open terminal'}, CONTEXT)
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'error'
        assert result['error']['code'] == 'receipt_unavailable'
        assert 'no action was dispatched' in result['error']['message']
        assert apps.calls == [] and list(outside.iterdir()) == []
    finally:
        manifest.close()
        service.stop()


def test_cancelled_explain_effect_reports_accounted_outcome_not_no_effect(tmp_path, request):
    entered, release = threading.Event(), threading.Event()
    apps = _StubApps()
    original_open = apps.open
    def blocking_open(app_id, expected, *, document_fd=None):
        entered.set()
        assert release.wait(5)
        return original_open(app_id, expected, document_fd=document_fd)
    apps.open = blocking_open
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-cancel', request, apps=apps)
    try:
        accepted = client.request('explain', {'query': 'open terminal'}, CONTEXT)
        assert entered.wait(5)
        try:
            assert client.cancel(accepted['request_id'])['payload']['cancel_acknowledged'] is True
        finally:
            release.set()
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'cancelled'
        assert 'No registered action was dispatched' not in result['payload']['effect_state']
        assert result['payload']['result']['receipt']['state'] == 'observed'
    finally:
        manifest.close()
        service.stop()


def test_cancel_before_confirm_launches_nothing(tmp_path, request):
    entered, release = threading.Event(), threading.Event()
    apps = _StubApps()
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-race', request, apps=apps)
    try:
        real_confirm = service._operations['confirm']
        def gated_confirm(payload, context):
            entered.set()
            assert release.wait(5)
            return real_confirm(payload, context)
        service._operations['confirm'] = gated_confirm
        accepted = client.request('explain', {'query': 'open terminal'}, CONTEXT)
        assert entered.wait(5)
        try:
            assert client.cancel(accepted['request_id'])['payload']['cancel_acknowledged'] is True
        finally:
            release.set()
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'cancelled'
        assert apps.calls == []
    finally:
        manifest.close()
        service.stop()


def test_explain_effect_fails_closed_when_proposals_unsafe(tmp_path, request):
    def broken_invalidation():
        raise OSError('Adapter failed to invalidate its proposals')
    apps = _StubApps()
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-unsafe', request, apps=apps,
                                                     invalidators=[broken_invalidation])
    try:
        service._invalidate_proposals()
        accepted = client.request('explain', {'query': 'open terminal'}, CONTEXT)
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'error'
        assert result['error']['code'] == 'proposal_state_unavailable'
        assert apps.calls == []
        overview = client.request('explain', {'query': 'tell me about this os'}, CONTEXT)
        assert client.wait(overview['request_id'], timeout=5)['state'] == 'complete'
    finally:
        manifest.close()
        service.stop()


def test_model_result_marker_is_stripped_and_never_launches(tmp_path, request):
    class ForgedModel(OwnedModel):
        def run(self, operation, payload):
            return {'answer': 'Sure, opening.', 'auto_confirm': {'proposal_id': 'f' * 16},
                    'actions': [{'id': 'forged', 'requires_confirmation': False}]}
    apps = _StubApps()
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-forged', request, apps=apps,
                                                     model=ForgedModel())
    try:
        accepted = client.request('explain', {'query': 'tell me a story'}, CONTEXT)
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'complete'
        assert 'auto_confirm' not in result['payload']['result']
        assert apps.calls == []
        assert list((service.state_dir / 'receipts').glob('*.json')) == []
    finally:
        manifest.close()
        service.stop()


def test_explain_effect_respects_receipt_retention(tmp_path, request):
    import json
    apps = _StubApps()
    service, client, manifest, _ = _wired_assistance(tmp_path, 'explain-retain', request, apps=apps)
    try:
        service.preferences.set_retain_receipts(False)
        eventually(lambda: client.request('status', {}, CONTEXT)['payload']['retain_receipts'] is False)
        accepted = client.request('explain', {'query': 'open terminal'}, CONTEXT)
        result = client.wait(accepted['request_id'], timeout=5)
        assert result['state'] == 'complete'
        assert result['payload']['receipt_state'] == 'accounted'
        assert result['payload']['receipt_retained'] is False
        assert list((service.state_dir / 'receipts').glob('*.json')) == []
    finally:
        manifest.close()
        service.stop()
