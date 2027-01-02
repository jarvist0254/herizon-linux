"""Owned-worker exit attribution and idle scheduling, with synthetic state."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from li import adaptive, qwen_runtime
from li.os_assistance_client import AssistanceClient
from li.os_assistance_protocol import RequestEnvelope
from li.os_assistance_service import AssistanceService, _Job
from li.os_local_models import HeadService, LocalControllerModel, OwnedAssistanceModelSession, _terminate


class WorkerExit(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        environment = patch.dict(os.environ, HOME=str(self.home),
                                 XDG_CONFIG_HOME=str(self.home / 'config'),
                                 XDG_STATE_HOME=str(self.home / 'state'),
                                 XDG_RUNTIME_DIR=str(self.home / 'runtime'))
        environment.start()
        self.addCleanup(environment.stop)
        for name, value in (('CONFIG', self.home / 'config'), ('PROC', self.home / 'proc'),
                            ('SYS', self.home / 'sys'), ('_sample', None)):
            context = patch.object(adaptive, name, value)
            context.start()
            self.addCleanup(context.stop)
        affinity = patch.object(os, 'sched_getaffinity', return_value=set(range(4)), create=True)
        affinity.start()
        self.addCleanup(affinity.stop)
        self.service = AssistanceService(self.home / 'runtime', self.home / 'state' / 'herizon',
                                         model_factory=lambda: None)

    def session_with_child(self, code, kind='controller'):
        session = OwnedAssistanceModelSession(self.service.state_dir)
        self.service._attach_worker_tracking(session)
        self.service._model = session
        seen = threading.Event()
        def record(event):
            self.service._record_worker_exit(event)
            seen.set()
        session.set_worker_event_sink(record)
        worker = session.center.model if kind == 'controller' else session.center.head_service
        process = subprocess.Popen([sys.executable, '-c', code],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        def cleanup():
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=3)
        self.addCleanup(cleanup)
        with worker._lock:
            worker._disabled = False
            worker.process = process
            worker._watch_worker(process)
        return session, worker, process, seen

    def status(self):
        request = SimpleNamespace(request_id='status', payload={})
        if os.name != 'posix':
            with patch.object(adaptive, 'policy', return_value={'idle_seconds':60,
                              'idle_reason':'session idle limit', 'service_idle_seconds':60}):
                return self.service._control(request).payload
        return self.service._control(request).payload

    def test_unexpected_exit_is_not_relabelled_by_later_close(self):
        session, worker, process, seen = self.session_with_child('raise SystemExit(17)')
        process.wait(timeout=3)
        session.close()
        self.assertTrue(seen.wait(3))
        status = self.status()
        event = status['last_worker_exit']
        self.assertEqual(('controller', 'unexpected_exit', 'no_stop_requested', 17),
                         (event['worker'], event['classification'], event['reason'], event['exit_code']))
        self.assertFalse(status['model_worker'])
        self.assertEqual('active', status['worker_tracking_state'])
        self.assertLess(abs(event['observed_at_unix_ms'] - int(time.time()*1000)), 5000)
        self.assertEqual({'seconds': 60, 'reason': 'session idle limit', 'service_seconds': 60},
                         status['idle_policy'])

    def test_service_pause_records_requested_stop_and_session_reason(self):
        session, worker, process, seen = self.session_with_child('import time; time.sleep(30)')
        self.service._close_model(None, 'assistance_paused')
        self.assertTrue(seen.wait(3))
        deadline = time.monotonic() + 3
        while self.service._closing and time.monotonic() < deadline:
            threading.Event().wait(.01)
        status = self.status()
        self.assertFalse(status['owned_teardown_pending'])
        self.assertEqual('assistance_paused', status['last_model_unload']['reason'])
        self.assertEqual(('stop_requested', 'assistance_paused'),
                         (status['last_worker_exit']['classification'], status['last_worker_exit']['reason']))

    def test_adaptive_worker_idle_records_effective_deadline(self):
        session, worker, process, seen = self.session_with_child('import time; time.sleep(30)')
        stop = SimpleNamespace(wait=lambda _seconds: False)
        with worker._lock:
            worker._idle_stop = stop
            worker._last_use = time.monotonic() - 31
        with patch.object(adaptive, 'policy', return_value={'idle_seconds': 30, 'idle_reason': 'adaptive'}):
            adaptive.monitor(worker, stop, _terminate)
        self.assertTrue(seen.wait(3))
        event = self.service._last_worker_exit
        self.assertEqual(('stop_requested', 'adaptive_idle', 30, 'adaptive'),
                         (event['classification'], event['reason'], event['idle_seconds'], event['idle_reason']))

    def test_session_idle_records_the_deadline_used_for_shutdown(self):
        session, worker, process, seen = self.session_with_child('import time; time.sleep(30)')
        self.service._close_model(None, 'adaptive (30 s)',
                                  idle_policy={'idle_seconds':30, 'idle_reason':'adaptive'})
        self.assertTrue(seen.wait(3))
        deadline = time.monotonic() + 3
        while self.service._closing and time.monotonic() < deadline:
            threading.Event().wait(.01)
        status = self.status()
        self.assertEqual(('stop_requested', 'session_idle', 30, 'adaptive'),
                         tuple(status['last_worker_exit'][key] for key in
                               ('classification', 'reason', 'idle_seconds', 'idle_reason')))
        self.assertEqual(30, status['last_model_unload']['idle_seconds'])

    def test_head_worker_exit_is_attributed_and_payload_is_excluded(self):
        session, worker, process, seen = self.session_with_child('raise SystemExit(9)', kind='heads')
        self.assertTrue(seen.wait(3))
        event = self.service._last_worker_exit
        self.assertEqual(('heads', 'unexpected_exit', 9),
                         (event['worker'], event['classification'], event['exit_code']))
        fake = {**event, 'prompt':'sensitive synthetic marker'}
        self.service._record_worker_exit(fake)
        self.assertNotIn('prompt', self.service._last_worker_exit)

    def test_failed_diagnostic_watcher_is_reported_without_stopping_session(self):
        session = OwnedAssistanceModelSession(self.service.state_dir)
        self.service._attach_worker_tracking(session)
        self.service._model = session
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError('synthetic failure')):
            session.center.model._watch_worker(SimpleNamespace())
        self.assertEqual('unavailable', self.status()['worker_tracking_state'])
        self.assertFalse(session._closed)

    def test_status_remains_available_if_idle_policy_read_fails(self):
        with patch.object(adaptive, 'policy', side_effect=OSError('synthetic sensor error')):
            response = self.service._control(SimpleNamespace(request_id='status', payload={}))
        self.assertEqual('complete', response.state)
        self.assertEqual({'seconds':60, 'reason':'session idle limit', 'service_seconds':60,
                          'state':'fallback'}, response.payload['idle_policy'])

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED') and hasattr(os, 'getuid'), 'Linux peer credentials required')
    def test_worker_event_survives_real_local_status_ipc(self):
        self.service.start()
        self.addCleanup(self.service.stop)
        session, worker, process, seen = self.session_with_child('raise SystemExit(23)')
        self.assertTrue(seen.wait(3))
        client = AssistanceClient(self.home / 'runtime')
        response = client.request('status', {}, {'client':'bubble', 'root_ids':[], 'shell':'none'})
        self.assertEqual('complete', response['state'])
        self.assertEqual('unexpected_exit', response['payload']['last_worker_exit']['classification'])
        self.assertEqual(23, response['payload']['last_worker_exit']['exit_code'])
        self.assertEqual(60, response['payload']['idle_policy']['seconds'])
        self.service.stop()

    def test_failed_request_retirement_is_distinct_from_unexpected_exit(self):
        session, worker, process, seen = self.session_with_child('import time; time.sleep(30)')
        qwen_runtime._retire(worker, process, _terminate)
        self.assertTrue(seen.wait(3))
        event = self.service._last_worker_exit
        self.assertEqual(('stop_requested', 'request_failure'), (event['classification'], event['reason']))

    def test_cold_delay_avoids_sampling_and_live_deadline_is_unchanged(self):
        with patch.object(adaptive, 'policy', side_effect=AssertionError('cold sensor scan')):
            self.assertEqual(5.0, self.service._next_tick_delay())
        now = [100.0]
        self.service._clock = lambda: now[0]
        self.service._model = object()
        self.service._last_work = 42.0
        perf = {'idle_seconds': 60, 'idle_reason': 'session idle limit', 'service_idle_seconds': 60}
        with patch.object(adaptive, 'policy', return_value=perf), patch.object(self.service, '_close_model') as close:
            self.assertEqual(.5, self.service._next_tick_delay())
            self.service._tick()
            close.assert_not_called()
            now[0] = 102.0
            self.service._tick()
            close.assert_called_once_with(None, 'session idle limit (60 s)',
                                          idle_policy={'idle_seconds':60, 'idle_reason':'session idle limit'})

    def test_failed_proposal_invalidation_retries_at_prior_cadence_when_cold(self):
        attempts = []
        def invalidate():
            attempts.append(True)
            if len(attempts) == 1:
                raise RuntimeError('synthetic transient failure')
        self.service.register_proposal_invalidator(invalidate)
        self.service._invalidate_proposals()
        self.assertFalse(self.service._proposals_safe)
        with patch.object(adaptive, 'policy', side_effect=AssertionError('cold sensor scan')):
            self.assertEqual(.05, self.service._next_tick_delay())
            self.service._tick()
            self.assertTrue(self.service._proposals_safe)
            self.assertEqual(5.0, self.service._next_tick_delay())

    def test_closed_session_never_reactivates_draft_or_observed_workers(self):
        for payload in ({'query':'synthetic draft', 'draft':True},
                        {'query':'synthetic observation', 'observed':{'value':1}}):
            with self.subTest(payload=payload):
                session = OwnedAssistanceModelSession(self.service.state_dir)
                started, release = threading.Event(), threading.Event()
                errors = []
                def block(_query):
                    started.set()
                    self.assertTrue(release.wait(3))
                    return None
                def run():
                    try:
                        session.run('explain', payload)
                    except Exception as error:
                        errors.append(error)
                with patch('li.haven_guard.stored_credential_warning', side_effect=block), \
                     patch.object(session.center.model, 'activate') as model_activate, \
                     patch.object(session.center.head_service, 'activate') as head_activate:
                    thread = threading.Thread(target=run)
                    thread.start()
                    self.assertTrue(started.wait(3))
                    session.close()
                    release.set()
                    thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(1, len(errors))
                self.assertIsInstance(errors[0], RuntimeError)
                model_activate.assert_not_called()
                head_activate.assert_not_called()

    def test_cancelled_warm_handler_cannot_construct_replacement(self):
        for result in (None, {'observed':{'value':1}}, {'auto_confirm':{'proposal_id':'synthetic'}}):
            with self.subTest(result=result):
                started, release = threading.Event(), threading.Event()
                old = MagicMock()
                old.worker_tracking_state.return_value = 'active'
                self.service._model = old
                self.service._closing = False
                factory = MagicMock()
                self.service._model_factory = factory
                def handler(_payload, _context):
                    started.set()
                    self.assertTrue(release.wait(3))
                    return result
                self.service._operations['explain'] = handler
                envelope = RequestEnvelope(1, 'synthetic', 'explain', {'query':'synthetic'},
                                           {'client':'bubble', 'root_ids':[], 'shell':'none'})
                job = _Job(envelope, 'fingerprint', self.service._clock(), state='running')
                self.service._active = job
                thread = threading.Thread(target=self.service._work, args=(job,))
                thread.start()
                self.assertTrue(started.wait(3))
                with self.service._lock:
                    self.service._cancel_job(job, 'cancelled')
                deadline = time.monotonic()+3
                while self.service._closing and time.monotonic()<deadline:
                    threading.Event().wait(.005)
                self.assertFalse(self.service._closing)
                release.set()
                thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual('cancelled', job.state)
                self.assertIsNone(self.service._model)
                factory.assert_not_called()

    def test_cancel_during_model_factory_closes_unpublished_instance(self):
        started, release = threading.Event(), threading.Event()
        model = MagicMock()
        model.worker_tracking_state.return_value = 'active'
        def factory():
            started.set()
            self.assertTrue(release.wait(3))
            return model
        self.service._model_factory = factory
        envelope = RequestEnvelope(1, 'synthetic', 'explain', {'query':'synthetic'},
                                   {'client':'bubble', 'root_ids':[], 'shell':'none'})
        job = _Job(envelope, 'fingerprint', self.service._clock(), state='running')
        self.service._active = job
        thread = threading.Thread(target=self.service._work, args=(job,))
        thread.start()
        self.assertTrue(started.wait(3))
        with self.service._lock:
            self.service._cancel_job(job, 'cancelled')
        release.set()
        thread.join(3)
        deadline = time.monotonic()+3
        while self.service._closing and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.service._closing)
        self.assertIsNone(self.service._model)
        self.assertEqual('cancelled', job.state)
        model.run.assert_not_called()
        model.close.assert_called_once()

    def test_cancelled_factory_does_not_clear_prior_tracking_failure(self):
        started, release = threading.Event(), threading.Event()
        model = MagicMock()
        self.service._worker_tracking_state = 'unavailable'
        def factory():
            started.set()
            self.assertTrue(release.wait(3))
            return model
        self.service._model_factory = factory
        envelope = RequestEnvelope(1, 'synthetic', 'explain', {'query':'synthetic'},
                                   {'client':'bubble', 'root_ids':[], 'shell':'none'})
        job = _Job(envelope, 'fingerprint', self.service._clock(), state='running')
        self.service._active = job
        thread = threading.Thread(target=self.service._work, args=(job,))
        thread.start()
        self.assertTrue(started.wait(3))
        with self.service._lock:self.service._cancel_job(job, 'cancelled')
        release.set()
        thread.join(3)
        deadline = time.monotonic()+3
        while self.service._closing and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertEqual('unavailable', self.service._worker_tracking_state)
        model.set_worker_event_sink.assert_not_called()

    def test_failed_teardown_retries_with_backoff_then_stops(self):
        now = [100.0]
        self.service._clock = lambda:now[0]
        model = MagicMock()
        model.worker_tracking_state.return_value = 'active'
        model.close.side_effect = [RuntimeError('synthetic failure'), None]
        self.service._model = model
        self.service._close_model(None, 'session_idle')
        deadline = time.monotonic()+3
        while self.service._teardown_in_flight and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertTrue(self.service._closing)
        self.assertGreater(self.service._next_tick_delay(), .05)
        now[0] += .3
        self.service._tick(allow_work=False)
        deadline = time.monotonic()+3
        while self.service._teardown_in_flight and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertFalse(self.service._closing)
        self.assertEqual(2, model.close.call_count)

        model = MagicMock()
        model.close.side_effect = RuntimeError('persistent synthetic failure')
        self.service._model = model
        self.service._close_model(None, 'session_idle')
        for advance in (.3, 1.1):
            deadline = time.monotonic()+3
            while self.service._teardown_in_flight and time.monotonic()<deadline:
                threading.Event().wait(.005)
            now[0] += advance
            self.service._tick(allow_work=False)
        deadline = time.monotonic()+3
        while self.service._teardown_in_flight and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertTrue(self.service._closing)
        self.assertTrue(self.service._teardown_error)
        self.assertEqual(3, model.close.call_count)
        self.assertEqual(5.0, self.service._next_tick_delay())
        for _ in range(5):self.service._tick(allow_work=False)
        self.assertEqual(3, model.close.call_count)

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED') and hasattr(os, 'getuid'), 'Linux peer credentials required')
    def test_live_service_retries_cleanup_and_admits_later_work(self):
        model = MagicMock()
        model.worker_tracking_state.return_value = 'active'
        model.close.side_effect = [RuntimeError('synthetic failure'), None]
        self.service._model = model
        self.service.register_operation('explain', lambda *_:{'state':'advisory','answer':'synthetic','actions':[]})
        self.service.start()
        self.addCleanup(self.service.stop)
        self.service._close_model(None, 'session_idle')
        deadline=time.monotonic()+3
        while self.service._closing and time.monotonic()<deadline:
            threading.Event().wait(.01)
        self.assertFalse(self.service._closing)
        self.assertEqual(2, model.close.call_count)
        request=RequestEnvelope(1,'later','explain',{'query':'synthetic'},
                                {'client':'bubble','root_ids':[],'shell':'none'})
        self.assertEqual('accepted', self.service.handle(request,os.getuid()).state)

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED') and hasattr(os, 'getuid'), 'Linux peer credentials required')
    def test_live_stop_cancels_warm_handler_without_stranding_model(self):
        started, release = threading.Event(), threading.Event()
        model = MagicMock()
        model.worker_tracking_state.return_value = 'active'
        self.service._model = model
        def handler(*_args):
            started.set()
            release.wait(3)
            return None
        self.service.register_operation('explain',handler)
        self.service.start()
        request=RequestEnvelope(1,'warm','explain',{'query':'synthetic'},
                                {'client':'bubble','root_ids':[],'shell':'none'})
        self.assertEqual('accepted',self.service.handle(request,os.getuid()).state)
        self.assertTrue(started.wait(3))
        failures=[]
        def stop():
            try:self.service.stop()
            except Exception as error:failures.append(error)
        thread=threading.Thread(target=stop)
        thread.start()
        release.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual([],failures)
        self.assertIsNone(self.service._model)
        self.assertIsNone(self.service._active)
        model.close.assert_called()

    def test_stopping_during_warm_model_acquisition_still_closes_it(self):
        model = MagicMock()
        model.worker_tracking_state.return_value = 'active'
        self.service._model = model
        envelope = RequestEnvelope(1, 'synthetic', 'explain', {'query':'synthetic'},
                                   {'client':'bubble', 'root_ids':[], 'shell':'none'})
        job = _Job(envelope, 'fingerprint', self.service._clock(), state='running')
        self.service._active = job
        self.service._stopping = True
        self.assertIsNone(self.service._model_for_job(job))
        job.worker_done = True
        job.worker_done_event.set()
        with self.service._lock:self.service._finish_cancel(job)
        deadline = time.monotonic()+3
        while self.service._closing and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertFalse(self.service._closing)
        self.assertIsNone(self.service._model)
        self.assertIsNone(self.service._active)
        model.close.assert_called()

    def test_failed_retire_is_owned_and_old_worker_cannot_be_reused(self):
        for worker in (LocalControllerModel(), HeadService(SimpleNamespace(state=self.home, roots=[]))):
            with self.subTest(worker=type(worker).__name__):
                worker.activate()
                process = MagicMock()
                process.poll.return_value = None
                worker.process = process
                with self.assertRaises(RuntimeError):
                    qwen_runtime._retire(worker, process, lambda _p: (_ for _ in ()).throw(RuntimeError('fail')))
                self.assertIs(process, worker.process)
                self.assertIs(process, worker._retiring_process)
                with patch('li.os_local_models._terminate', side_effect=RuntimeError('still pending')), \
                     patch('li.os_local_models._popen') as spawn:
                    with self.assertRaises(RuntimeError):worker._start()
                spawn.assert_not_called()
                self.assertIs(process, worker._retiring_process)

    def test_failed_idle_retirement_preserves_worker_ownership(self):
        worker = LocalControllerModel()
        worker.activate()
        process = MagicMock()
        process.poll.return_value = None
        worker.process = process
        worker._last_use = time.monotonic()-61
        stop = worker._idle_stop = SimpleNamespace(wait=lambda _seconds:False)
        with patch.object(adaptive, 'policy', side_effect=OSError('sensor failure')):
            adaptive.monitor(worker, stop, lambda _p: (_ for _ in ()).throw(RuntimeError('fail')))
        self.assertIs(process, worker.process)
        self.assertIs(process, worker._retiring_process)
        self.assertIsNone(worker._idle_stop)
        session = OwnedAssistanceModelSession(self.service.state_dir)
        session.center.model = worker
        self.assertTrue(session.worker_running())

    def test_controller_start_uses_one_thread_if_sensors_fail(self):
        worker = LocalControllerModel(binary=Path(sys.executable))
        worker.activate()
        process = MagicMock()
        process.poll.return_value = None
        fake_socket = MagicMock()
        fake_socket.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)
        with patch('li.os_local_models.checked_model', return_value=(Path('fixture'), {})), \
             patch('li.os_local_models.socket.socket', return_value=fake_socket), \
             patch('li.os_local_models._popen', return_value=process) as popen, \
             patch.object(worker, '_watch_worker'), patch.object(adaptive, 'snapshot', side_effect=OSError('sensor')), \
             patch('li.os_local_models._terminate'), patch('li.os_local_models.time.monotonic', side_effect=[0, 61]):
            with self.assertRaises(TimeoutError):worker._start()
        command = popen.call_args.args[0]
        self.assertEqual('1', command[command.index('-t')+1])

    def test_failed_teardown_keeps_worker_owned_and_can_retry(self):
        for worker in (LocalControllerModel(), HeadService(SimpleNamespace(state=self.home, roots=[]))):
            with self.subTest(worker=type(worker).__name__):
                process = MagicMock()
                process.poll.return_value = None
                worker.process = process
                with patch('li.os_local_models._terminate', side_effect=RuntimeError('synthetic failure')):
                    with self.assertRaises(RuntimeError):
                        worker.close()
                self.assertIs(process, worker.process)
                self.assertTrue(worker._disabled)
        session = OwnedAssistanceModelSession(self.service.state_dir)
        with patch.object(session.center, 'cancel_pending', side_effect=[RuntimeError('synthetic failure'), None]) as close:
            with self.assertRaises(RuntimeError):
                session.close()
            self.assertTrue(session._closed)
            self.assertFalse(session._teardown_complete)
            session.close()
        self.assertTrue(session._teardown_complete)
        self.assertEqual(2, close.call_count)

    def test_cancelled_auto_confirm_resolves_reserved_receipt_without_dispatch(self):
        envelope = RequestEnvelope(1, 'synthetic', 'explain', {'query':'synthetic'},
                                   {'client':'bubble', 'root_ids':[], 'shell':'none'})
        job = _Job(envelope, 'fingerprint', self.service._clock(), state='running')
        self.service._active = job
        self.service._operations['explain'] = lambda *_: {'auto_confirm':{'proposal_id':'proposal'}}
        confirm = self.service._operations['confirm'] = MagicMock()
        self.service._model_factory = MagicMock()
        def reserve(current, result=None, proposal_id=None):
            current.receipt_id = 'synthetic.json'
            current.cancellation = 'cancelled'
            current.teardown_done = True
        store = MagicMock()
        with patch.object(self.service, '_write_effect_receipt', side_effect=reserve), \
             patch.object(self.service, '_apply_preferences'), \
             patch('li.assistance_receipts.ReceiptStore', return_value=store):
            self.service._work(job)
        self.assertEqual('cancelled', job.state)
        confirm.assert_not_called()
        self.service._model_factory.assert_not_called()
        store.cancel_before_dispatch.assert_called_once()

    def test_real_head_eof_is_an_unexpected_worker_exit(self):
        runtime = SimpleNamespace(state=self.home / 'state', roots=[])
        worker = HeadService(runtime)
        seen = threading.Event()
        worker._worker_event_sink = lambda _event: seen.set()
        worker.activate()
        def spawn(_command, **_kwargs):
            return subprocess.Popen([sys.executable, '-u', '-c',
                                     'import sys; sys.stdin.readline(); raise SystemExit(17)'],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
        with patch('li.os_local_models._popen', side_effect=spawn):
            with self.assertRaises(RuntimeError):
                worker.call('analyze', query='synthetic')
        self.assertTrue(seen.wait(3))
        event = worker._last_worker_exit
        self.assertEqual(('unexpected_exit', 'no_stop_requested', 17),
                         (event['classification'], event['reason'], event['exit_code']))

    def test_real_head_partial_json_crash_is_unexpected(self):
        worker = HeadService(SimpleNamespace(state=self.home/'state', roots=[]))
        seen = threading.Event()
        worker._worker_event_sink = lambda _event: seen.set()
        worker.activate()
        def spawn(_command, **_kwargs):
            return subprocess.Popen([sys.executable, '-u', '-c',
                    'import sys; sys.stdin.readline(); sys.stdout.write("{\\\"partial\\\":"); '
                    'sys.stdout.flush(); raise SystemExit(17)'], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
        with patch('li.os_local_models._popen', side_effect=spawn):
            with self.assertRaises(RuntimeError):worker.call('analyze', query='synthetic')
        self.assertTrue(seen.wait(3))
        event = worker._last_worker_exit
        self.assertEqual(('unexpected_exit', 'no_stop_requested', 17),
                         (event['classification'], event['reason'], event['exit_code']))

    def test_startup_timeout_retires_worker_without_disabling_session(self):
        worker = LocalControllerModel(binary=Path(sys.executable))
        worker.activate()
        process = MagicMock()
        process.poll.return_value = None
        fake_socket = MagicMock()
        fake_socket.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 12345)
        with patch('li.os_local_models.checked_model', return_value=(Path('fixture'), {})), \
             patch('li.os_local_models.socket.socket', return_value=fake_socket), \
             patch('li.os_local_models._popen', return_value=process), \
             patch.object(worker, '_watch_worker'), \
             patch.object(adaptive, 'snapshot', return_value={'controller_threads':1}), \
             patch('li.os_local_models._terminate') as terminate, \
             patch('li.os_local_models.time.monotonic', side_effect=[0, 61]):
            with self.assertRaises(TimeoutError):
                worker._start()
        self.assertFalse(worker._disabled)
        self.assertIsNone(worker.process)
        self.assertEqual('request_failure', worker._worker_stops[process]['reason'])
        terminate.assert_called_once_with(process)

    def test_idle_fallback_and_monitor_survive_sensor_failure(self):
        now = [100.0]
        self.service._clock = lambda: now[0]
        self.service._model = object()
        self.service._last_work = 41.0
        with patch.object(adaptive, 'policy', side_effect=OSError('sensor failure')), \
             patch.object(self.service, '_close_model') as close:
            self.assertEqual(.5, self.service._next_tick_delay())
            self.service._tick()
            close.assert_not_called()
            now[0] = 101.0
            self.service._tick()
            close.assert_called_once_with(None, 'session idle limit (60 s)',
                                          idle_policy={'idle_seconds':60, 'idle_reason':'session idle limit'})
        stop = SimpleNamespace(wait=lambda _seconds: False)
        note = MagicMock()
        owner = SimpleNamespace(_lock=threading.RLock(), _idle_stop=stop, _disabled=False,
                                _busy=0, _last_use=time.monotonic()-61, process=object(),
                                _note_worker_stop=note)
        terminate = MagicMock()
        with patch.object(adaptive, 'policy', side_effect=OSError('sensor failure')):
            adaptive.monitor(owner, stop, terminate)
        self.assertIsNone(owner._idle_stop)
        note.assert_called_once_with(terminate.call_args.args[0], 'adaptive_idle',
                                     idle_seconds=60, idle_reason='session idle limit')

    def test_actual_synthetic_pressure_inputs_select_real_deadlines(self):
        adaptive.PROC.mkdir(parents=True)
        adaptive.CONFIG.mkdir(parents=True)
        thermal = adaptive.SYS / 'thermal/thermal_zone0'
        thermal.mkdir(parents=True)
        contexts = [patch.object(os, name, getattr(os, name, 0), create=True)
                    for name in ('O_NOFOLLOW', 'O_NONBLOCK', 'O_NOCTTY')]
        for context in contexts:
            context.start()
            self.addCleanup(context.stop)
        cases = [('auto', 6000000, 40000, 60), ('game', 6000000, 40000, 30),
                 ('eco', 6000000, 40000, 60), ('auto', 300000, 40000, 30),
                 ('auto', 6000000, 85000, 30), ('off', 300000, 85000, 60)]
        for mode, available, temp, expected in cases:
            with self.subTest(mode=mode, available=available, temp=temp):
                (adaptive.CONFIG / 'performance-mode').write_text(mode)
                (adaptive.PROC / 'meminfo').write_text(f'MemTotal: 8192000 kB\nMemAvailable: {available} kB\n')
                (thermal / 'temp').write_text(str(temp))
                adaptive._sample = None
                self.assertEqual(expected, adaptive.effective_idle_policy()['idle_seconds'])

    def test_exited_controller_wait_is_observed_before_existing_retry(self):
        class Process:
            dead = False
            def poll(self): return 17 if self.dead else None
            def wait(self, timeout=None): self.dead = True; return 17
        first, second = Process(), Process()
        starts = iter([first, second])
        owner = SimpleNamespace(_qwen_serial=threading.RLock(), _lock=threading.RLock(),
                                _disabled=False, process=None)
        def start():
            owner.process = next(starts)
            return owner.process
        owner._start = start
        calls = []
        def http(_path, _params, **_kwargs):
            calls.append(True)
            if len(calls) == 1:
                raise ConnectionError('synthetic crash')
            return {'choices':[{'message':{'role':'assistant','content':'fixture'},'finish_reason':'stop'}]}
        owner._http = http
        answer = qwen_runtime.generate(owner, [{'role':'user','content':'synthetic question'}],
                                       32, 2, lambda _process:None)
        self.assertEqual('fixture', answer)
        self.assertEqual(2, len(calls))

    def test_stream_eof_reports_crash_or_cancellation_without_replay(self):
        for outcome in ('crash','cancel'):
            with self.subTest(outcome=outcome):
                process = SimpleNamespace(dead=False)
                process.poll = lambda: 17 if process.dead else None
                process.wait = lambda timeout=None: 17
                owner = SimpleNamespace(_lock=threading.RLock(), _qwen_serial=threading.RLock(),
                                        _disabled=False, process=process, _port=1234, _key='synthetic',
                                        _rc_publish=lambda *_:None)
                owner._start = lambda:process
                class Response:
                    def __enter__(self):return self
                    def __exit__(self,*_args):pass
                    def __init__(self):self.lines=0
                    def readline(self,_limit):
                        self.lines += 1
                        if self.lines == 1:
                            return b'data: {"choices":[{"delta":{"content":"partial"}}]}\n'
                        if outcome=='cancel':owner._disabled=True
                        else:process.dead=True
                        return b''
                owner._opener = SimpleNamespace(open=lambda *_args,**_kwargs:Response())
                expected = RuntimeError if outcome=='cancel' else qwen_runtime.LocalReplyError
                with self.assertRaises(expected) as error:
                    qwen_runtime.generate(owner,[{'role':'user','content':'synthetic question'}],32,2,lambda _p:None)
                if outcome=='crash':self.assertEqual(qwen_runtime.UNAVAILABLE,str(error.exception))

    def test_permanent_proposal_failure_stops_automatic_retries(self):
        now = [100.0]
        self.service._clock = lambda:now[0]
        invalidator = MagicMock(side_effect=RuntimeError('persistent synthetic failure'))
        self.service.register_proposal_invalidator(invalidator)
        self.service._invalidate_proposals()
        for advance in (0, .3, 1.1):
            now[0] += advance
            self.service._tick(allow_work=False)
        self.assertEqual(4, invalidator.call_count)
        self.assertEqual(5.0, self.service._next_tick_delay())
        for _ in range(5):self.service._tick(allow_work=False)
        self.assertEqual(4, invalidator.call_count)

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED') and hasattr(os, 'getuid'), 'Linux peer credentials required')
    def test_cold_invalidation_failure_wakes_control_loop(self):
        calls = []
        def invalidate():
            calls.append(True)
            if len(calls)==1:raise RuntimeError('synthetic transient failure')
        self.service.register_proposal_invalidator(invalidate)
        self.service.start()
        self.addCleanup(self.service.stop)
        self.service._invalidate_proposals()
        deadline=time.monotonic()+.5
        while not self.service._proposals_safe and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertTrue(self.service._proposals_safe)
        self.assertGreaterEqual(len(calls),2)

    def test_wake_race_and_tracking_failure_after_unload(self):
        self.service._loop = SimpleNamespace(call_soon_threadsafe=MagicMock(side_effect=RuntimeError('closed')))
        self.service._wake = SimpleNamespace(set=lambda:None)
        self.service._wake_loop()
        self.service._loop = None
        model = MagicMock()
        model.worker_tracking_state.return_value = 'unavailable'
        self.service._attach_worker_tracking(model)
        self.service._model = model
        self.service._close_model(None, 'session_idle')
        deadline = time.monotonic()+3
        while self.service._closing and time.monotonic()<deadline:
            threading.Event().wait(.005)
        self.assertFalse(self.service._closing)
        self.assertIsNone(self.service._model)
        self.assertEqual('unavailable', self.status()['worker_tracking_state'])

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED') and hasattr(os, 'getuid'), 'Linux peer credentials required')
    def test_cold_pause_blocks_a_new_request_without_waiting_for_tick(self):
        self.service.start()
        self.addCleanup(self.service.stop)
        self.service.preferences.set_privacy_paused(True)
        request = RequestEnvelope(1, 'paused-request', 'explain', {'query':'synthetic question'},
                                  {'client':'bubble', 'root_ids':[], 'shell':'none'})
        reply = self.service.handle(request, os.getuid())
        self.assertEqual('unavailable', reply.state)
        self.assertEqual('core_paused', reply.error['code'])
        self.assertIsNone(self.service._model)
        self.service.stop()

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED') and hasattr(os, 'getuid'), 'Linux peer credentials required')
    def test_cold_service_does_not_poll_every_second(self):
        with patch.object(self.service, '_tick', wraps=self.service._tick) as tick:
            self.service.start()
            self.addCleanup(self.service.stop)
            threading.Event().wait(1.2)
            self.assertEqual(1, tick.call_count)
            self.service.stop()

    @unittest.skipUnless(hasattr(socket, 'SO_PEERCRED') and hasattr(os, 'getuid'), 'Linux peer credentials required')
    def test_new_work_wakes_cold_service_and_stop_wakes_it_too(self):
        started = threading.Event()
        class Model:
            def run(self, operation, payload):
                started.set()
                return {'state':'advisory', 'answer':'synthetic', 'actions':[], 'citations':[]}
            def cancel(self, request_id):
                pass
            def close(self):
                pass
        self.service._model_factory = Model
        self.service.start()
        self.addCleanup(self.service.stop)
        request = RequestEnvelope(1, 'synthetic-request', 'explain', {'query':'synthetic question'},
                                  {'client':'bubble', 'root_ids':[], 'shell':'none'})
        reply = self.service.handle(request, os.getuid())
        self.assertEqual('accepted', reply.state)
        self.assertTrue(started.wait(3), 'queued work did not wake the cold loop')
        self.service.stop()
        self.assertIsNone(self.service._thread)


if __name__ == '__main__':
    unittest.main()
