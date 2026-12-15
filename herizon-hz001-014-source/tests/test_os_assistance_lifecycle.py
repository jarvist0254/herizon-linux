"""Executable lifetime and cancellation evidence for the assistance control plane.

The socket-owning tests in ``tests/test_os_assistance_service.py`` are gated on
Linux ``SO_PEERCRED`` and therefore never execute on the Windows build host.  The
cases below drive the same in-process control plane (``handle``/``_tick``) that
``_connection`` drives after the kernel has checked the peer, so they run on
Windows *and* Linux and pin the state-machine half of the Task Q3 lifetime and
cancellation claims: unknown or expired request identity, cancel-before-effect on
work that never started, control rows that must not be cancellable as work, the
eviction rule that keeps pending owned teardown addressable, and a work deadline
that must never turn into a duplicate retry.

Nothing here asserts a transport, UID or file-descriptor guarantee: those stay
Linux-gated in the sibling module.
"""
import os
import threading
import time

import pytest

from li.os_assistance_service import AssistanceService

CONTEXT = {'client': 'bubble', 'root_ids': [], 'shell': 'none'}


@pytest.fixture
def linux_identity(monkeypatch):
    """Give non-POSIX hosts the one kernel fact the core reads: the peer's real UID.

    ``AssistanceService.handle`` compares the peer UID against ``os.getuid()``,
    which is the kernel-derived identity of the connected peer on Linux and does
    not exist on Windows.  On Linux this fixture is a no-op, so the same code path
    is exercised there.  This emulates no security property: peer credentials,
    socket mode and second-UID refusal remain covered only by the POSIX-gated
    module.
    """
    if not hasattr(os, 'getuid'):
        monkeypatch.setattr(os, 'getuid', lambda: 1000, raising=False)
    return os.getuid()


class OwnedDouble:
    """An owned inference worker: blocks until released, tears down on demand."""

    def __init__(self, *, hold_run=False, hold_close=False):
        self.run_entered = threading.Event()
        self.run_release = threading.Event()
        self.close_entered = threading.Event()
        self.close_release = threading.Event()
        self.closed = threading.Event()
        self.cancelled = []
        self.calls = 0
        if not hold_run:
            self.run_release.set()
        if not hold_close:
            self.close_release.set()

    def run(self, operation, payload):
        self.calls += 1
        self.run_entered.set()
        assert self.run_release.wait(5)
        return {'answer': 'owned test result'}

    def cancel(self, request_id):
        self.cancelled.append(request_id)
        self.run_release.set()

    def close(self):
        self.close_entered.set()
        assert self.close_release.wait(5)
        self.run_release.set()
        self.closed.set()


def _envelope(request_id, operation, payload):
    from li.os_assistance_protocol import RequestEnvelope
    return RequestEnvelope(1, request_id, operation, payload, dict(CONTEXT))


def _status(service, peer, target=None):
    payload = {} if target is None else {'target_request_id': target}
    return service.handle(_envelope('poll-' + (target or 'core'), 'status', payload), peer)


def _wait_until(predicate, timeout=2.0, service=None):
    """Drive the tick loop the way the control loop would, until the fact holds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        if service is not None:
            service._tick()
        time.sleep(.01)
    return predicate()


def test_status_for_an_unknown_request_id_is_unavailable_and_never_fabricated(tmp_path, linux_identity):
    """A client that reconnects to a restarted core must be told the truth.

    Task Q3: disconnect/restart of the per-user IPC.  Work admitted by a previous
    core instance is not addressable in the new one, so the only honest answer is
    "unavailable".  Inventing ``cancelled``/``complete``/``no effect`` here would
    let a UI report a terminal outcome for work whose fate is unknown, and a stale
    poll must not be enough to construct a second model worker.
    """
    peer = linux_identity
    created = []
    service = AssistanceService(tmp_path / 'run', tmp_path / 'state',
                                model_factory=lambda: created.append(OwnedDouble()) or created[-1])

    stale_id = 's-0123456789abcdef-previous-core-instance'
    status = _status(service, peer, stale_id)
    assert status.state == 'unavailable'
    assert status.error == {'code': 'request_unavailable',
                            'message': 'Requested work is unavailable or its status expired'}

    # A poll about unknown work is not work: it must never reserve a model worker.
    assert created == [] and service._model is None and service._active is None
    # The subject of the poll must not be materialised into the identity table,
    # or a forged id could grow the bounded job table indefinitely.
    assert stale_id not in service._jobs
    # The same honesty applies to a cancel: refusing to cancel is not confirming it.
    cancel = service.handle(_envelope('kill-1', 'cancel', {'target_request_id': stale_id}), peer)
    assert cancel.state == 'unavailable' and cancel.error['code'] == 'request_unavailable'
    service.stop()


def test_cancel_of_queued_work_is_terminal_leaves_no_effect_and_does_not_stall_queue(tmp_path, linux_identity):
    """Cancel-before-effect for work that never reached a worker.

    Task Q3: "cancel-before-effect must leave no effect" and an explicit stop must
    act promptly.  A queued job owns no worker yet, so cancelling it must be
    terminal on the spot (no owned-teardown wait), must report that nothing was
    dispatched, must not create a receipt, must not survive a re-click as new work,
    and must not wedge the queue behind it.
    """
    peer = linux_identity
    created = []
    factory_busy = OwnedDouble(hold_run=True)

    def counted_factory():
        created.append(factory_busy)
        return factory_busy

    service = AssistanceService(tmp_path / 'run', tmp_path / 'state', model_factory=counted_factory)
    first = service.handle(_envelope('work-1', 'explain', {'query': 'running turn'}), peer)
    assert first.state == 'accepted'
    service._tick()
    assert factory_busy.run_entered.wait(2)

    queued = service.handle(_envelope('work-2', 'explain', {'query': 'queued turn'}), peer)
    assert queued.state == 'accepted'
    assert [job.envelope.request_id for job in service._queue] == ['work-2']

    ack = service.handle(_envelope('kill-2', 'cancel', {'target_request_id': 'work-2'}), peer)
    assert ack.state == 'complete' and ack.payload['cancel_acknowledged'] is True
    # Prompt: a queued job has no owned worker, so cancellation is already terminal.
    assert service._jobs['work-2'].state == 'cancelled'
    assert service._closing is False and factory_busy.cancelled == []

    terminal = service._jobs['work-2'].response
    assert terminal.state == 'cancelled'
    assert terminal.payload['effect_state'] == 'No registered action was dispatched'
    assert 'receipt_id' not in terminal.payload
    assert not (service.state_dir / 'receipts').exists()

    # A duplicate re-click of the cancelled request returns that terminal result
    # instead of admitting the work again.
    reclick = service.handle(_envelope('work-2', 'explain', {'query': 'queued turn'}), peer)
    assert reclick.state == 'cancelled' and reclick.payload['effect_state'] == 'No registered action was dispatched'

    # The queue must keep moving: the cancelled row is drained, later work is run.
    third = service.handle(_envelope('work-3', 'explain', {'query': 'later turn'}), peer)
    assert third.state == 'accepted'
    factory_busy.run_release.set()
    assert _wait_until(lambda: factory_busy.calls == 2, service=service)
    assert _wait_until(lambda: service._jobs['work-1'].state == 'complete', service=service)
    assert len(created) == 1, 'a cancelled queued job must never spawn another worker'
    service.stop()


def test_a_control_row_can_never_be_cancelled_as_work(tmp_path, linux_identity):
    """Status/cancel rows are identity-table entries, not cancellable work.

    Task Q3 bullet 6: the bounded job table holds status and cancel requests so
    correlation keys are not reused.  Cancelling one must not answer
    ``cancel_acknowledged``: doing so would tell the user that work they never
    identified was cancelled while their real inference kept running.
    """
    peer = linux_identity
    calls = []
    service = AssistanceService(tmp_path / 'run', tmp_path / 'state',
                                model_factory=lambda: calls.append('factory') or OwnedDouble())

    poll = _status(service, peer)
    assert poll.state == 'complete' and poll.payload['model_loaded'] is False
    assert 'poll-core' in service._jobs, 'the status row must occupy the bounded table'

    refusal = service.handle(_envelope('kill-poll', 'cancel', {'target_request_id': 'poll-core'}), peer)
    assert refusal.state == 'unavailable' and refusal.error['code'] == 'request_unavailable'
    assert refusal.payload.get('cancel_acknowledged') is not True

    # The same guard applies to a recorded cancel row.
    cancel_row = service.handle(_envelope('kill-none', 'cancel', {'target_request_id': 'absent-work'}), peer)
    assert cancel_row.state == 'unavailable' and cancel_row.error['code'] == 'request_unavailable'
    assert 'kill-none' in service._jobs, 'the cancel row must occupy the bounded table'
    nested = service.handle(_envelope('kill-again', 'cancel', {'target_request_id': 'kill-none'}), peer)
    assert nested.state == 'unavailable' and nested.error['code'] == 'request_unavailable'

    assert calls == [] and service._model is None
    service.stop()


def test_pending_owned_teardown_is_never_evicted_while_a_terminal_row_expires(tmp_path, linux_identity):
    """Eviction must keep work with pending owned teardown addressable.

    Task Q3 bullets 1/2/3: a slow model close must not strand the caller.  If the
    identity table expired a job whose owned teardown has not finished, the
    terminal state would become unreachable and the UI would wait forever on a
    request the core no longer recognises; the row is also still the only evidence
    that the deadline, not a user cancel, ended the work.  Once the job *is*
    terminal, the same time bound must reclaim it.
    """
    peer = linux_identity
    now = [100.0]
    model = OwnedDouble(hold_run=True, hold_close=True)
    service = AssistanceService(tmp_path / 'run', tmp_path / 'state',
                                model_factory=lambda: model, clock=lambda: now[0])

    accepted = service.handle(_envelope('slow-1', 'explain', {'query': 'work'}), peer)
    assert accepted.state == 'accepted'
    service._tick()
    assert model.run_entered.wait(2)

    # The work deadline fires, and cancellation waits on the owned close.
    now[0] = 160.01
    assert _wait_until(model.close_entered.is_set, service=service)
    assert service._closing is True and service._jobs['slow-1'].finished is None

    # Past the identity-table window: unfinished owned work must stay addressable.
    now[0] = 700.0
    pending = _status(service, peer, 'slow-1')
    assert pending.state == 'complete', 'pending owned teardown must not be evicted'
    assert pending.payload['request_state'] == 'running'
    assert pending.payload['progress'] == 'Stopping owned work'
    assert 'slow-1' in service._jobs

    # Owned teardown completes, the terminal deadline result becomes readable.
    model.close_release.set()
    assert _wait_until(lambda: service._jobs['slow-1'].finished is not None, service=service)
    resolved = _status(service, peer, 'slow-1')
    assert resolved.payload['request_state'] == 'failed'
    assert resolved.payload['response']['error']['code'] == 'work_deadline'

    # A terminal row is reclaimed by the same bound, and then is honestly expired.
    now[0] = 1400.0
    service._tick()
    assert 'slow-1' not in service._jobs
    expired = _status(service, peer, 'slow-1')
    assert expired.state == 'unavailable' and expired.error['code'] == 'request_unavailable'
    assert model.closed.is_set()
    service.stop()


def test_work_deadline_is_terminal_and_a_reclick_does_not_retry_the_work(tmp_path, linux_identity):
    """A timeout must not be converted into a duplicate retry.

    Task Q3 bullet 2.  The deadline publishes a terminal ``failed`` result with its
    own code (never a user-cancel story), and re-clicking the same request must
    return that stored terminal envelope instead of running inference a second
    time; only an explicitly new request identity is admitted.
    """
    peer = linux_identity
    now = [200.0]
    model = OwnedDouble(hold_run=True)
    service = AssistanceService(tmp_path / 'run', tmp_path / 'state',
                                model_factory=lambda: model, clock=lambda: now[0])

    accepted = service.handle(_envelope('late-1', 'explain', {'query': 'slow work'}), peer)
    assert accepted.state == 'accepted'
    service._tick()
    assert model.run_entered.wait(2)

    now[0] = 260.01
    assert _wait_until(lambda: service._jobs['late-1'].state == 'failed', service=service)
    terminal = service._jobs['late-1'].response
    assert terminal.state == 'error' and terminal.error['code'] == 'work_deadline'
    assert terminal.payload['effect_state'] == 'No registered action was dispatched'

    reclick = service.handle(_envelope('late-1', 'explain', {'query': 'slow work'}), peer)
    assert reclick is terminal or (reclick.state == 'error' and reclick.error['code'] == 'work_deadline')
    assert model.calls == 1, 'a deadline must not re-enqueue the same owned work'
    assert model.cancelled == ['late-1']

    # A distinct identity is new work, not a retry of the expired one.
    fresh = service.handle(_envelope('late-2', 'explain', {'query': 'slow work'}), peer)
    assert fresh.state == 'accepted'
    assert _wait_until(lambda: model.calls == 2, service=service)
    service.stop()


def test_receipt_reservation_failure_aborts_dispatch_and_reports_no_effect(tmp_path, linux_identity, monkeypatch):
    """A failed durable reservation must block the effect and never claim one.

    Task Q3 bullet 5: reservation failure blocks dispatch.  Whatever makes the
    ledger unwritable (an unsafe receipt directory on Linux, an unwritable
    descriptor-relative store elsewhere), the core must stop before the handler
    runs, report a typed refusal, and say plainly that nothing was dispatched —
    the opposite of the honest-uncertainty case, where an effect may have landed.
    """
    import li.assistance_receipts as receipts_module
    peer = linux_identity
    dispatched = []
    def no_inference_owner():
        raise AssertionError('an effect turn must not construct an inference owner')

    service = AssistanceService(tmp_path / 'run', tmp_path / 'state', model_factory=no_inference_owner)
    service.register_operation('confirm', lambda payload, context: dispatched.append(payload) or {})

    def refuse_reserve(self, *args, **kwargs):
        raise OSError('injected receipt reservation failure')

    monkeypatch.setattr(receipts_module.ReceiptStore, 'reserve', refuse_reserve)

    accepted = service.handle(_envelope('act-1', 'confirm', {'proposal_id': 'proposal-x'}), peer)
    assert accepted.state == 'accepted'
    assert _wait_until(lambda: service._jobs['act-1'].state in {'failed', 'complete'}, service=service)
    assert dispatched == [], 'an effect must never be dispatched without a reserved receipt'

    terminal = service._jobs['act-1'].response
    assert terminal.state == 'error' and terminal.error['code'] == 'receipt_unavailable'
    assert terminal.error['message'] == 'The local action record is unavailable; no action was dispatched'
    assert service._jobs['act-1'].effect_dispatched is False and service._jobs['act-1'].receipt_id is None

    report = _status(service, peer, 'act-1')
    assert report.payload['request_state'] == 'failed'
    assert report.payload['response']['payload']['effect_state'] == 'No registered action was dispatched'
    assert not (service.state_dir / 'receipts').exists(), 'a refused reservation must leave no ledger entry'
    service.stop()
