"""Unprivileged session core with bounded IPC, serial work and prompt cancellation.

Model calls and owned-child teardown run outside the asyncio control loop. The
control loop never logs prompts, source contents, exception text or credentials.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import secrets
import socket
import stat
import struct
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable, Protocol

from li.os_assistance_preferences import PreferencesStore, private_directory
from li.os_assistance_protocol import (MAX_QUEUED_REQUESTS, MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, ProtocolError,
                                       RequestEnvelope, ResponseEnvelope, decode_request,
                                       encode_response, validate_request)


class ModelSession(Protocol):
    def run(self, operation: str, payload: dict[str, object]) -> dict[str, object]: ...
    def cancel(self, request_id: str) -> None: ...
    def close(self) -> None: ...


def connected_peer_uid(connection: socket.socket) -> int:
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    _, uid, _ = struct.unpack('3i', raw)
    if uid != os.getuid():
        raise PermissionError('Assistant connection belongs to another user')
    return uid


@dataclass
class _Job:
    envelope: RequestEnvelope
    fingerprint: str
    created: float
    state: str = 'queued'
    response: ResponseEnvelope | None = None
    finished: float | None = None
    cancellation: str | None = None
    partial: str = ""
    worker_done: bool = False
    teardown_done: bool = False
    effect_dispatched: bool = False
    effect_accounted: bool = False
    effect_uncertain: bool = False
    receipt_id: str | None = None
    receipt_state: str | None = None
    receipt_retained: bool | None = None
    effect_proposal_id: str | None = None
    worker_done_event: threading.Event = field(default_factory=threading.Event)


def _reply(request_id, state, payload=None, *, code=None, message=None):
    return ResponseEnvelope(1, request_id, state, payload or {},
                            {'code':code, 'message':message} if code else None)


class AssistanceService:
    def __init__(self, runtime_dir: Path, state_dir: Path, *, model_factory: Callable[[], ModelSession],
                 clock: Callable[[], float] = time.monotonic, session_token: str | None = None):
        if session_token is not None and (type(session_token) is not str or len(session_token)!=64
                or any(char not in '0123456789abcdef' for char in session_token)):
            raise ValueError('Session affinity metadata is invalid')
        self._session_token=session_token
        self.runtime_dir, self.state_dir = Path(runtime_dir), Path(state_dir)
        self.preferences = PreferencesStore(self.state_dir)
        self._prefs = self.preferences.load()
        self._settings_state = 'available'
        self._model_factory, self._clock = model_factory, clock
        self._lock = threading.RLock()
        self._jobs: dict[str, _Job] = {}
        self._queue = deque()
        self._active: _Job | None = None
        self._model: ModelSession | None = None
        self._last_work = self._clock()
        self._last_unload = None
        self._last_worker_exit = None
        self._worker_tracking_state = 'not_started'
        self._closing = False
        self._teardown_in_flight = False
        self._teardown_context = None
        self._teardown_attempts = 0
        self._teardown_retry_at = 0.0
        self._teardown_error = False
        self._stopping = False
        self._ready = threading.Event()
        self._startup_error = None
        self._loop = self._server = self._thread = self._wake = None
        self._socket_identity = None
        self._operations: dict[str, Callable] = {}
        self._proposal_invalidators: list[Callable[[], None]] = []
        self._proposals_safe = True
        self._proposal_retry_count = 0
        self._proposal_retry_at = 0.0
        self._status_provider = lambda: {}
        self._receipt_intent_provider = lambda _proposal_id: None

    def register_status_provider(self, callback: Callable[[], dict]) -> None:
        """Trusted cached metadata only; callback must perform no I/O or waits."""
        if not callable(callback) or self._thread is not None:
            raise ValueError('Register cached status before starting the service')
        self._status_provider = callback

    def register_receipt_intent_provider(self, callback: Callable[[str], dict]) -> None:
        """Trusted cached typed proposal metadata; neither execution nor a grant."""
        if not callable(callback) or self._thread is not None:
            raise ValueError('Register receipt metadata before starting the service')
        self._receipt_intent_provider = callback

    def register_operation(self, operation: str, handler: Callable[[dict, dict], dict]) -> None:
        """Trusted in-process adapter wiring; never exposed as an IPC operation."""
        if operation not in {'explain','suggest','retrieve','propose','confirm'} or self._thread is not None:
            raise ValueError('Register supported adapters before starting the service')
        self._operations[operation] = handler

    def register_proposal_invalidator(self, callback: Callable[[], None]) -> None:
        """Trusted adapter hook; must be nonblocking and release no external effects."""
        if not callable(callback) or self._thread is not None:
            raise ValueError('Register proposal invalidators before starting the service')
        self._proposal_invalidators.append(callback)

    def _invalidate_proposals(self, *, automatic=False):
        was_safe = self._proposals_safe
        succeeded = True
        for invalidate in self._proposal_invalidators:
            try:
                invalidate()
            except Exception:
                succeeded = False
        self._proposals_safe = succeeded
        if succeeded:
            self._proposal_retry_count = 0
        elif automatic:
            self._proposal_retry_count += 1
            self._proposal_retry_at = self._clock() + (.25 if self._proposal_retry_count == 1 else 1.0)
        elif was_safe:
            self._proposal_retry_count = 0
            self._proposal_retry_at = self._clock()
            self._wake_loop()

    def start(self) -> None:
        if not hasattr(socket, 'SO_PEERCRED'):
            raise OSError('Assistance service requires Linux peer credentials')
        if self._thread is not None:
            raise RuntimeError('Assistance service is already started')
        # Binding via the inspected path is safe against other UIDs: every writable
        # user ancestor was rejected and the leaf directory is owner-only.
        with private_directory(self.runtime_dir) as directory:
            try:
                info = os.stat('assistance.sock', dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                    raise PermissionError('Existing assistance socket path is unsafe')
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    probe.settimeout(.2)
                    probe.connect(str(self.runtime_dir / 'assistance.sock'))
                except ConnectionRefusedError:
                    current = os.stat('assistance.sock', dir_fd=directory, follow_symlinks=False)
                    if (current.st_dev,current.st_ino) != (info.st_dev,info.st_ino):
                        raise PermissionError('Existing assistance socket changed')
                    os.unlink('assistance.sock', dir_fd=directory)
                else:
                    raise RuntimeError('Assistance is already running')
                finally:
                    probe.close()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name='Herizon-assistance-control')
        self._thread.start()
        if not self._ready.wait(2):
            self.stop()
            raise TimeoutError('Assistance socket startup timed out')
        if self._startup_error:
            self._thread.join(2)
            self._thread = None
            raise self._startup_error

    def _run_loop(self):
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            self._startup_error = exc
            self._ready.set()

    async def _serve(self):
        self._wake = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._server = await asyncio.start_unix_server(self._connection, str(self.runtime_dir/'assistance.sock'),
                                                       limit=MAX_REQUEST_BYTES)
        os.chmod(self.runtime_dir/'assistance.sock', 0o600)
        info = (self.runtime_dir/'assistance.sock').stat()
        self._socket_identity = (info.st_dev,info.st_ino)
        self._ready.set()
        try:
            while True:
                self._wake.clear()
                if self._stopping:
                    break
                self._tick()
                # Wake on work instead of polling an empty queue twenty times a second.
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=self._next_tick_delay())
                except asyncio.TimeoutError:
                    pass
        finally:
            self._server.close()
            await self._server.wait_closed()
            self._cancel_all('shutdown')
            end = time.monotonic() + 9
            while (self._active is not None or self._closing) and time.monotonic() < end:
                self._tick(allow_work=False)
                await asyncio.sleep(min(.25, self._next_tick_delay()))
            with private_directory(self.runtime_dir) as directory:
                try:
                    info = os.stat('assistance.sock', dir_fd=directory, follow_symlinks=False)
                    if (info.st_dev,info.st_ino) == self._socket_identity:
                        os.unlink('assistance.sock', dir_fd=directory)
                except FileNotFoundError:
                    pass

    async def _connection(self, reader, writer):
        request_id = 'invalid-request'
        try:
            peer_uid = connected_peer_uid(writer.get_extra_info('socket'))
            raw = await asyncio.wait_for(reader.readuntil(b'\n'), timeout=2)
            envelope = decode_request(raw)
            request_id = envelope.request_id
            if peer_uid!=os.getuid():
                raise PermissionError('Different user')
            if self._session_token is not None and not request_id.startswith('s-'+self._session_token[:16]+'-'):
                # Same-UID routing metadata, independent from authorization.
                # Refuse a display-owner handover race before queuing any work.
                response=_reply(request_id,'unavailable',code='session_affinity_unavailable',
                    message='Local assistance is not bound to this graphical session')
            else:
                response = self.handle(envelope, peer_uid)
        except ProtocolError as exc:
            response = _reply(request_id, 'error', code=exc.code, message=str(exc))
        except PermissionError:
            response = _reply(request_id, 'refused', code='peer_refused', message='This assistant belongs to another user')
        except (asyncio.LimitOverrunError, asyncio.IncompleteReadError, TimeoutError):
            response = _reply(request_id, 'error', code='invalid_line', message='Request was incomplete or exceeded the limit')
        except Exception:
            response = _reply(request_id, 'error', code='request_failed', message='Local assistance could not accept the request')
        try:
            if self._session_token is not None:
                payload={**response.payload,'session_token':self._session_token}
                # A status poll returns the stored terminal envelope nested.
                # Bind that envelope too without mutating the retained result.
                nested=payload.get('response')
                if type(nested) is dict and type(nested.get('payload')) is dict:
                    payload['response']={**nested,'payload':{**nested['payload'],'session_token':self._session_token}}
                response=replace(response,payload=payload)
            writer.write(encode_response(response))
            await asyncio.wait_for(writer.drain(), timeout=1)
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    def handle(self, envelope: RequestEnvelope, peer_uid: int) -> ResponseEnvelope:
        request_id = 'invalid-request'
        try:
            envelope = validate_request(asdict(envelope))
            request_id = envelope.request_id
        except (ProtocolError, TypeError):
            return _reply(request_id, 'refused', code='invalid_request', message='Request schema was refused')
        if type(peer_uid) is not int or peer_uid != os.getuid():
            return _reply(request_id, 'refused', code='peer_refused', message='This assistant belongs to another user')
        fingerprint = hashlib.sha256(json.dumps(asdict(envelope), sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        with self._lock:
            self._apply_preferences()
            self._evict()
            prior = self._jobs.get(request_id)
            if prior and prior.fingerprint != fingerprint:
                return _reply(request_id, 'refused', code='duplicate_request', message='Request ID was already used for different work')
            if prior and envelope.operation not in {'status','cancel'}:
                return prior.response or self._accepted(prior)
            if envelope.operation in {'status','cancel'}:
                response = self._control(envelope)
                if not prior and len(self._jobs) < 256:
                    self._jobs[request_id] = _Job(envelope,fingerprint,self._clock(),'complete',response,self._clock())
                return response
            if not prior and len(self._jobs) >= 256:
                return _reply(request_id, 'busy', {'reason':'Request history is at its bounded limit'})
            if self._stopping or self._prefs.privacy_paused or not self._prefs.core_enabled:
                return _reply(request_id, 'unavailable', code='core_paused', message='Local assistance is paused; ordinary Linux remains available')
            if self._closing:
                return _reply(request_id, 'unavailable', code='owned_teardown_pending',
                              message='Owned assistance cleanup is pending; retry after it completes')
            if envelope.operation in {'propose','confirm'} and not self._proposals_safe:
                return _reply(request_id, 'unavailable', code='proposal_state_unavailable', message='Action proposals are unavailable until their invalidation completes')
            waiting = sum(job.state == 'queued' for job in self._queue)
            # Reserve the first accepted job as active even before the next 50-ms tick.
            if waiting >= MAX_QUEUED_REQUESTS + (1 if self._active is None and not self._closing else 0):
                return _reply(request_id, 'busy', {'reason':'Local assistance queue is full'})
            if envelope.operation in {'propose','confirm','retrieve','suggest'} and envelope.operation not in self._operations:
                return _reply(request_id,'refused',code='unsupported_operation',message='This workflow has no registered local adapter')
            job = _Job(envelope,fingerprint,self._clock())
            self._jobs[request_id] = job
            self._queue.append(job)
            self._wake_loop()
            return self._accepted(job)

    def _accepted(self, job):
        accepted = int(job.created * 1000)
        return _reply(job.envelope.request_id,'accepted',{'accepted_at_monotonic_ms':accepted,'deadline_ms':accepted+120000})

    def _control(self, envelope):
        request_id, payload = envelope.request_id, envelope.payload
        target = payload.get('target_request_id')
        if target is None:
            from li.adaptive import effective_idle_policy
            perf = effective_idle_policy()
            idle_policy = {'seconds':perf['idle_seconds'], 'reason':perf['idle_reason'],
                           'service_seconds':perf['service_idle_seconds']}
            if perf.get('fallback'):
                idle_policy['state'] = 'fallback'
            tracking = self._worker_tracking_state
            worker_tracking = getattr(self._model, 'worker_tracking_state', None)
            if tracking == 'active' and callable(worker_tracking):
                try:
                    tracking = worker_tracking()
                except Exception:
                    tracking = 'unavailable'
                if tracking not in ('active', 'unavailable'):
                    tracking = 'unavailable'
            return _reply(request_id,'complete',{'core_enabled':self._prefs.core_enabled,
                'privacy_paused':self._prefs.privacy_paused,'chat_show':self._prefs.chat_show,
                'settings_state':self._settings_state,
                'retain_conversations':self._prefs.retain_conversations,
                'retain_receipts':self._prefs.retain_receipts,
                'proposal_state':'available' if self._proposals_safe else 'unavailable',
                'root_ids':list(self._prefs.root_ids),'model_loaded':self._model is not None,
                'chat_api':2,'model_worker':getattr(self._model,'worker_running',lambda:False)(),
                'last_model_unload':self._last_unload,
                'last_worker_exit':self._last_worker_exit,
                'worker_tracking_state':tracking,
                'idle_policy':idle_policy,
                'owned_teardown_pending':self._closing,
                'owned_teardown_error':'cleanup_failed' if self._teardown_error else None,
                'active_request_id':self._active.envelope.request_id if self._active else None,
                'queued':sum(job.state=='queued' for job in self._queue),'network_required':False,
                **self._status_provider()})
        job = self._jobs.get(target)
        if job is None or job.envelope.operation in {'status','cancel'}:
            return _reply(request_id,'unavailable',code='request_unavailable',message='Requested work is unavailable or its status expired')
        if envelope.operation == 'cancel':
            if job.state == 'complete' and job.envelope.operation in {'propose','explain'}:
                self._invalidate_proposals()
            self._cancel_job(job,'cancelled')
            return _reply(request_id,'complete',{'cancel_acknowledged':True,'target_request_id':target})
        state = job.state
        return _reply(request_id,'complete',{'request_state':state,'progress':'Stopping owned work' if job.cancellation and state=='running' else state,
                    'partial':job.partial if not job.response and not job.cancellation else '', 'response':asdict(job.response) if job.response else None})

    def _apply_preferences(self):
        try:
            preferences = self.preferences.load()
            self._settings_state = 'available'
        except (OSError, ValueError):
            # A denied/corrupt/busy store disables admission while control/status
            # remain available. Never write inferred choices back to user state.
            preferences = replace(self._prefs,core_enabled=False,privacy_paused=True)
            self._settings_state = 'unavailable'
        changed = preferences != self._prefs
        self._prefs = preferences
        if (not preferences.core_enabled or preferences.privacy_paused) and (changed or self._model or self._active or self._queue):
            self._cancel_all('cancelled', stop_reason=('assistance_paused' if preferences.privacy_paused
                                                       else 'assistance_disabled'))

    def set_paused(self, paused: bool) -> dict:
        self.preferences.set_privacy_paused(paused)
        with self._lock:
            self._apply_preferences()
            return {'privacy_paused':self._prefs.privacy_paused,'owned_teardown_pending':self._closing}

    def _cancel_all(self, reason, stop_reason=None):
        with self._lock:
            self._invalidate_proposals()
            for job in tuple(self._queue):
                self._cancel_job(job,reason)
            if self._active:
                self._cancel_job(self._active,reason,stop_reason)
            elif self._model is not None:
                self._close_model(None,stop_reason or reason)

    def _cancel_job(self, job, reason, stop_reason=None):
        if job.state in {'complete','failed','cancelled'} or job.cancellation:
            return
        job.cancellation = reason
        if job.envelope.operation in {'propose', 'confirm'} or job.effect_proposal_id is not None:
            # Late invalidation also covers a one-step explain effect parked
            # between reservation and confirm: without it, a cancel landing in
            # that gap would still launch through the surviving proposal.
            self._invalidate_proposals()
        if job.state == 'queued':
            job.worker_done = job.teardown_done = True
            job.worker_done_event.set()
            self._finish_cancel(job)
        else:
            self._close_model(job,stop_reason)

    def _record_worker_exit(self, event):
        # Accept only fixed lifecycle metadata; never copy prompts or payloads.
        if not isinstance(event, dict):
            return
        fields = ('worker', 'classification', 'reason', 'exit_code',
                  'observed_at_monotonic_ms', 'observed_at_unix_ms', 'idle_seconds', 'idle_reason')
        safe = {key: event[key] for key in fields if key in event}
        if (safe.get('worker') not in ('controller', 'heads') or
                safe.get('classification') not in ('unexpected_exit', 'stop_requested') or
                safe.get('reason') not in ('no_stop_requested', 'adaptive_idle', 'session_idle',
                                           'session_closed', 'assistance_paused', 'assistance_disabled',
                                           'cancelled', 'shutdown', 'work_deadline', 'request_failure') or
                type(safe.get('observed_at_monotonic_ms')) is not int or
                type(safe.get('observed_at_unix_ms')) is not int or
                (safe.get('exit_code') is not None and type(safe['exit_code']) is not int) or
                ('idle_seconds' in safe and type(safe['idle_seconds']) is not int) or
                ('idle_reason' in safe and safe['idle_reason'] not in ('adaptive', 'session idle limit'))):
            return
        with self._lock:
            if (self._last_worker_exit is None or safe['observed_at_monotonic_ms'] >=
                    self._last_worker_exit['observed_at_monotonic_ms']):
                self._last_worker_exit = safe

    def _attach_worker_tracking(self, model):
        setter = getattr(model, 'set_worker_event_sink', None)
        if not callable(setter):
            self._worker_tracking_state = 'unsupported'
            return
        try:
            setter(self._record_worker_exit)
        except Exception:
            self._worker_tracking_state = 'unavailable'
        else:
            self._worker_tracking_state = 'active'

    def _close_model(self, job, reason=None, *, idle_policy=None):
        with self._lock:
            if self._closing:
                return
            if self._model is None and job is None:
                return
            self._closing = True
            self._teardown_context = (job, reason, idle_policy)
            self._teardown_attempts = 0
            self._teardown_retry_at = self._clock()
            self._teardown_error = False
            self._attempt_teardown()

    def _attempt_teardown(self):
        with self._lock:
            if (not self._closing or self._teardown_in_flight or self._teardown_attempts >= 3
                    or self._clock() < self._teardown_retry_at):
                return
            self._teardown_in_flight = True
            self._teardown_attempts += 1
            job, reason, idle_policy = self._teardown_context
            model = self._model
        def close():
            succeeded = False
            current = model
            try:
                # A cancellation arriving during factory construction waits for its
                # owned session to become known. It cannot admit a second worker.
                if current is None and job and not job.worker_done:
                    job.worker_done_event.wait()
                if current is None:
                    with self._lock:
                        current = self._model
                if current is not None:
                    detail = reason or (job.cancellation if job else None) or 'session_closed'
                    category = ('session_idle' if detail.startswith(('adaptive (', 'session idle limit ('))
                                else detail if detail in ('assistance_paused', 'assistance_disabled',
                                                          'cancelled', 'shutdown', 'work_deadline')
                                else 'session_closed')
                    set_reason = getattr(current, 'set_worker_stop_reason', None)
                    if callable(set_reason):
                        try:
                            if category == 'session_idle' and isinstance(idle_policy, dict):
                                set_reason(category, idle_seconds=idle_policy.get('idle_seconds'),
                                           idle_reason=idle_policy.get('idle_reason'))
                            else:
                                set_reason(category)
                        except Exception:
                            with self._lock:
                                self._worker_tracking_state = 'unavailable'
                    if job:
                        current.cancel(job.envelope.request_id)
                    current.close()
                succeeded = True
            except Exception:
                # Retain pending ownership; do not certify cancellation on a failed close.
                pass
            finally:
                with self._lock:
                    self._teardown_in_flight = False
                    if succeeded:
                        if current is not None:
                            tracking = getattr(current, 'worker_tracking_state', None)
                            if callable(tracking) and self._worker_tracking_state == 'active':
                                try:
                                    if tracking() != 'active':
                                        self._worker_tracking_state = 'unavailable'
                                except Exception:
                                    self._worker_tracking_state = 'unavailable'
                            self._last_unload={'reason':reason or (job.cancellation if job else None) or 'session closed',
                                               'at_monotonic_ms':int(self._clock()*1000),
                                               'at_unix_ms':int(time.time()*1000)}
                            if isinstance(idle_policy, dict):
                                self._last_unload.update(idle_seconds=idle_policy.get('idle_seconds'),
                                                         idle_reason=idle_policy.get('idle_reason'))
                        self._model = None
                        self._closing = False
                        self._teardown_context = None
                        self._teardown_error = False
                        if job:
                            job.teardown_done = True
                            self._finish_cancel(job)
                    else:
                        self._teardown_error = self._teardown_attempts >= 3
                        if not self._teardown_error:
                            self._teardown_retry_at = self._clock() + (.25 if self._teardown_attempts == 1 else 1.0)
                self._wake_loop()
        threading.Thread(target=close,daemon=True,name='Herizon-owned-teardown').start()

    def _finish_cancel(self, job):
        if not (job.worker_done and job.teardown_done):
            return
        if job.envelope.operation in {'propose', 'confirm'} or job.effect_proposal_id is not None:
            # Invalidate a proposal that an already-running adapter created late,
            # including an unconsumed one-step explain effect that never dispatched.
            self._invalidate_proposals()
        payload = self._effect_status(job)
        if job.effect_accounted and job.response:
            payload.update(job.response.payload)
        if job.cancellation == 'work_deadline':
            job.state = 'failed'
            job.response = _reply(job.envelope.request_id,'error',payload,code='work_deadline',message='Local assistance exceeded its work deadline')
        else:
            job.state = 'cancelled'
            job.response = _reply(job.envelope.request_id,'cancelled',payload)
        job.finished = self._clock()
        if self._active is job:
            self._active = None

    @staticmethod
    def _effect_status(job):
        metadata = ({'receipt_id': job.receipt_id, 'receipt_state': job.receipt_state,
                     'receipt_retained': job.receipt_retained} if job.receipt_id else {})
        if job.effect_accounted and getattr(job, 'effect_uncertain', False):
            return {'effect_state': 'The action outcome is uncertain; inspect the local receipt before retrying', **metadata}
        if job.effect_accounted:
            message = ('The action outcome is recorded in the local receipt' if job.receipt_retained
                       else 'The action outcome is shown here; no completed record was retained')
            return {'effect_state': message, **metadata}
        if job.effect_dispatched:
            return {'effect_state': 'The action outcome is uncertain; inspect the local receipt before retrying', **metadata}
        return {'effect_state': 'No registered action was dispatched', **metadata}

    def _write_effect_receipt(self, job, result=None, proposal_id=None):
        """Reserve durable evidence before dispatch; retain uncertain intent on failure."""
        from li.assistance_receipts import ReceiptStore, known_complete
        store = ReceiptStore(self.state_dir)
        request_id = job.envelope.request_id
        if proposal_id is None:
            proposal_id = job.effect_proposal_id
        if proposal_id is None:
            proposal_id = job.envelope.payload['proposal_id']
        if result is None:
            job.receipt_id = store.reserve(request_id, proposal_id,
                                          intent=self._receipt_intent_provider(proposal_id))
        else:
            job.receipt_id = store.account(request_id, proposal_id, result, retain=self._prefs.retain_receipts)
        job.effect_accounted = result is not None
        job.effect_uncertain = (result is not None and
                                not known_complete({'state':'accounted', 'result':result}))
        job.receipt_state = 'accounted' if result is not None else 'pending'
        job.receipt_retained = result is None or self._prefs.retain_receipts or job.effect_uncertain

    def _next_tick_delay(self):
        """Sleep when cold; keep model deadlines and queued work responsive."""
        with self._lock:
            if self._closing:
                if self._teardown_in_flight:
                    return .5
                if self._teardown_attempts >= 3:
                    return 5.0
                return max(.05, min(1.0, self._teardown_retry_at-self._clock()))
            if self._active or self._queue:
                return .05
            if not self._proposals_safe:
                if self._proposal_retry_count >= 3:
                    return 5.0
                return max(.05, min(1.0, self._proposal_retry_at-self._clock()))
            if self._model is None:
                return 5.0
            from li.adaptive import effective_idle_policy
            remaining = effective_idle_policy()['idle_seconds'] - (self._clock() - self._last_work)
            # Preserve the prior half-second preference/policy check while a
            # session is live; only a fully cold service uses the longer wait.
            return max(.05, min(.5, remaining))

    def _tick(self, allow_work=True):
        with self._lock:
            if self._closing:
                self._attempt_teardown()
            if (not self._proposals_safe and self._proposal_retry_count < 3
                    and self._clock() >= self._proposal_retry_at):
                self._invalidate_proposals(automatic=True)
            self._apply_preferences()
            self._evict()
            for job in tuple(self._queue):
                if job.state == 'queued' and self._clock() - job.created >= 60:
                    self._cancel_job(job,'work_deadline')
            # Inference has a two-minute client timeout. Leave time to send
            # cancellation. Keep the existing cutoff for registered effects.
            if self._active and self._clock() - self._active.created >= (
                    115 if self._active.envelope.operation=='explain' and not self._active.effect_dispatched else 60):
                self._cancel_job(self._active,'work_deadline')
            if self._active or self._closing:
                return
            while self._queue and self._queue[0].state != 'queued':
                self._queue.popleft()
            if allow_work and self._queue and self._prefs.core_enabled and not self._prefs.privacy_paused:
                job = self._queue.popleft()
                self._active = job
                job.state = 'running'
                threading.Thread(target=self._work,args=(job,),daemon=True,name='Herizon-foreground-work').start()
            elif self._model is not None:
                from li.adaptive import effective_idle_policy
                perf=effective_idle_policy()
                if self._clock() - self._last_work >= perf['idle_seconds']:
                    self._close_model(None, f"{perf['idle_reason']} ({perf['idle_seconds']} s)",
                                      idle_policy={'idle_seconds':perf['idle_seconds'],
                                                   'idle_reason':perf['idle_reason']})

    def _model_for_job(self, job):
        """Acquire a model without publishing a session after cancellation."""
        with self._lock:
            if job.cancellation or self._stopping:
                if self._stopping and not job.cancellation:
                    self._cancel_job(job, 'shutdown')
                return None
            model = self._model
        if model is not None:
            return model
        model = self._model_factory()
        with self._lock:
            cancelled = bool(job.cancellation or self._stopping or self._closing)
            if not cancelled:
                self._attach_worker_tracking(model)
                self._model = model
                return model
            if not job.cancellation:
                self._cancel_job(job, 'shutdown' if self._stopping else 'cancelled')
            reason = 'shutdown' if self._stopping else job.cancellation
        try:
            setter = getattr(model, 'set_worker_stop_reason', None)
            if callable(setter):
                setter(reason)
            model.close()
        except Exception:
            # Retain ownership if local teardown fails; the existing closer can
            # retry it, and no second job is admitted while teardown is pending.
            with self._lock:
                self._model = model
                job.teardown_done = False
                if not self._closing:
                    self._close_model(job, reason)
        return None

    def _work(self, job):
        response = None
        try:
            operation = job.envelope.operation
            handler = self._operations.get(operation)
            if handler:
                if operation == 'confirm':
                    job.effect_proposal_id = job.envelope.payload['proposal_id']
                    try:
                        self._write_effect_receipt(job)
                    except (OSError, ValueError) as exc:
                        raise ProtocolError('receipt_unavailable', 'Action receipt could not be reserved') from exc
                    with self._lock:
                        self._apply_preferences()
                        if job.cancellation:
                            return
                        job.effect_dispatched = True
                result = handler(job.envelope.payload,job.envelope.context)
                if operation == 'explain' and type(result) is dict:
                    if job.cancellation:
                        return
                    result = self._run_explain_effect(job, result)
                    if job.cancellation and not job.effect_dispatched:
                        return
                    if type(result) is dict and 'observed' in result and not job.effect_dispatched:
                        result = self._enrich_observed(job, result)
            if handler is None or (operation == 'explain' and result is None):
                model = self._model_for_job(job)
                if model is None:
                    return
                if job.cancellation:
                    return
                counts={}
                def publish(text,usage=None):
                    if not job.cancellation:
                        job.partial=text
                        if usage:
                            for key in ('prompt_tokens','completion_tokens'):
                                if type(usage.get(key)) is int:
                                    counts[key]=usage[key]
                from li.os_local_models import OwnedAssistanceModelSession
                if isinstance(model,OwnedAssistanceModelSession):
                    model._rc_publish=publish
                try:
                    result = model.run(operation,job.envelope.payload)
                    if os.environ.get('HERIZON_CHAT_METRICS')=='1' and isinstance(result,dict):
                        # Opt-in QA metadata only. No payload, answer, path or prompt content.
                        import sys
                        route=(result.get('heads') or {}).get('route')
                        if route not in ('manual','local_model','action_guard','observation_ack','uncertainty','policy_guard'):
                            route='draft' if job.envelope.payload.get('draft') is True else 'local'
                        print('Herizon request',job.envelope.request_id,route,counts or result.get('usage',{}),flush=True,file=sys.stderr)
                    if isinstance(result,dict) and counts:
                        result['usage']=counts
                finally:
                    job.partial=''
                    if isinstance(model,OwnedAssistanceModelSession):
                        model._rc_publish=None
                if type(result) is dict and 'auto_confirm' in result:
                    result = {'answer': 'The local model returned an unverified action claim. Use a registered action to request a change.',
                              'state': 'advisory', 'actions': [], 'citations': []}
                elif type(result) is dict and result.get('actions'):
                    result = {'answer': 'The local model returned an unverified action claim. Use a registered action to request a change.',
                              'state': 'advisory', 'actions': [], 'citations': []}
            if job.effect_dispatched and type(result) is not dict:
                raise ProtocolError('invalid_effect_result', 'The action result could not be verified')
            response = _reply(job.envelope.request_id,'complete',{'result':result})
            encoded = encode_response(response)  # Reserve room for the nested status envelope.
            if len(encoded) > MAX_RESPONSE_BYTES - 4096:
                raise ProtocolError('work_result_too_large','Local work result exceeded the retained result limit')
            if job.effect_dispatched:
                self._write_effect_receipt(job, result)
                response = replace(response, payload={**response.payload, **self._effect_status(job)})
        except ProtocolError as exc:
            message = ('The local action record is unavailable; no action was dispatched'
                       if exc.code == 'receipt_unavailable' and not job.effect_dispatched
                       else 'The action result could not be verified; inspect its local recovery record'
                       if exc.code == 'invalid_effect_result'
                       else 'Local assistance returned a result outside its supported bounds')
            response = _reply(job.envelope.request_id,'error',self._effect_status(job),code=exc.code,message=message)
        except Exception:
            response = _reply(job.envelope.request_id,'error',self._effect_status(job),code='work_failed',message='Local assistance could not complete this request')
        finally:
            # Resolve a reservation known not to have entered any registered
            # effect before publishing terminal cancellation. Disk I/O stays
            # outside the control/status lock.
            if job.receipt_id and not job.effect_dispatched:
                effect_proposal_id = job.effect_proposal_id
                if effect_proposal_id is None:
                    effect_proposal_id = job.envelope.payload['proposal_id']
                try:
                    from li.assistance_receipts import ReceiptStore
                    ReceiptStore(self.state_dir).cancel_before_dispatch(
                        job.envelope.request_id, effect_proposal_id,
                        retain=self._prefs.retain_receipts)
                    job.receipt_state = 'cancelled_before_dispatch'
                    job.receipt_retained = self._prefs.retain_receipts
                except (OSError, ValueError):
                    job.receipt_state = 'pending'
                    job.receipt_retained = True
            with self._lock:
                job.worker_done = True
                job.worker_done_event.set()
                job.response = response
                self._last_work = self._clock()
                if job.cancellation:
                    self._finish_cancel(job)
                else:
                    job.response = response
                    job.state = 'complete' if response and response.state=='complete' else 'failed'
                    job.finished = self._clock()
                    if self._active is job:
                        self._active = None

    def _enrich_observed(self, job, baseline):
        from li.os_observed_models import merge_observed_result
        import copy
        observed = baseline['observed']
        fallback = {k: v for k, v in baseline.items() if k != 'observed'}
        try:
            model = self._model_for_job(job)
            if model is None:
                return fallback
            if job.cancellation:
                return fallback
            candidate = model.run('explain', {**job.envelope.payload, 'observed': copy.deepcopy(observed)})
            return merge_observed_result(fallback, observed, candidate)
        except Exception as exc:
            # Facts remain available when inference fails, abstains or is disabled.
            return {**fallback, 'model_advisory': {'state': 'DEGRADED', 'reason': type(exc).__name__,
                                                'authority_granted': False}}

    def _run_explain_effect(self, job, result):
        """Execute a user-authorized explain effect through the confirm durable path.

        The dispatcher marks exact user requests for routine app opens with an
        internal pending-proposal reference instead of launching. The service
        reserves the durable receipt first, then runs the registered confirm
        handler, then accounts — the same reserve-before-dispatch/account-after
        order as a reviewed confirmation — so a receipt failure or a
        cancellation beforehand can never misreport an effect that never
        happened. The marker is validated, consumed, and stripped: it never
        reaches clients, and a forged or model-authored marker fails the
        confirm lookup with no effect.
        """
        marker = result.get('auto_confirm')
        if marker is None:
            return result
        if type(marker) is not dict or set(marker) != {'proposal_id'} or type(marker['proposal_id']) is not str:
            raise ProtocolError('invalid_effect_result', 'The action result could not be verified')
        proposal_id = marker['proposal_id']
        confirm = self._operations.get('confirm')
        if confirm is None:
            raise ProtocolError('unsupported_operation', 'This workflow has no registered local adapter')
        job.effect_proposal_id = proposal_id
        if not self._proposals_safe:
            raise ProtocolError('proposal_state_unavailable',
                                'Action proposals are unavailable until their invalidation completes')
        try:
            self._write_effect_receipt(job, proposal_id=proposal_id)
        except (OSError, ValueError) as exc:
            raise ProtocolError('receipt_unavailable', 'Action receipt could not be reserved') from exc
        with self._lock:
            self._apply_preferences()
            if job.cancellation:
                return None
            job.effect_dispatched = True
        outcome = confirm({'proposal_id': proposal_id}, job.envelope.context)
        if type(outcome) is not dict:
            raise ProtocolError('invalid_effect_result', 'The action result could not be verified')
        receipt = outcome.get('receipt')
        if type(receipt) is not dict:
            raise ProtocolError('invalid_effect_result', 'The action result could not be verified')
        target = receipt.get('target')
        display = target.get('display_name') if type(target) is dict else None
        if type(display) is not str or not display:
            display = 'The application'
        state = receipt.get('state', 'uncertain')
        if state == 'observed':
            answer = f'{display} is now open on this desktop.'
        elif state == 'uncertain':
            after = receipt.get('after')
            launch = after.get('launch') if type(after) is dict else None
            if launch == 'not_started':
                answer = f'Could not inspect {display} windows; no launch was attempted.'
            elif launch == 'started':
                answer = (f'{display} was started but its window could not be verified. '
                          'Check the desktop before trying again.')
            else:
                answer = f'{display} window state could not be verified.'
        else:
            answer = (f'{display} could not be opened. '
                      'Use the desktop menu while its installed identity is checked.')
        finalized = {**result, **outcome, 'state': state, 'answer': answer,
                     'message': answer, 'actions': []}
        finalized.pop('auto_confirm', None)
        return finalized

    def _evict(self):
        expired = [key for key,job in self._jobs.items() if job.finished is not None and self._clock()-job.finished >= 600]
        for key in expired:
            self._jobs.pop(key,None)

    def _wake_loop(self):
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                # The loop may close after its state is read here.
                pass

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            self._cancel_all('shutdown')
            if self._closing and not self._teardown_in_flight and self._teardown_attempts >= 3:
                # One explicit shutdown attempt after automatic retries are exhausted.
                self._teardown_attempts = 2
                self._teardown_retry_at = self._clock()
                self._attempt_teardown()
        self._wake_loop()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(10)
            if self._thread.is_alive():
                raise TimeoutError('Owned assistance shutdown is still pending')
        with self._lock:
            if self._closing or self._active is not None:
                raise TimeoutError('Owned assistance shutdown is still pending')
        self._thread = None


def build_session_adapters(preferences, *, manifest, knowledge, apps, qt_call, core_provider=None):
    """Construct the installed session's dispatch bound to the shared native search core.

    Normal startup passes no ``core_provider``: it is created here from the single
    shared ``default_provider()`` so an installed assistant can only retrieve file
    answers through the current core and the owner policy it reports. A deterministic
    test may inject a provider, but anything that is not a ``CoreSearchProvider`` —
    including ``None`` — is refused outright. There is deliberately no ``FileManifest``
    or ``AssistanceSearch`` fallback in this path: a native-core outage is an honest
    unavailable result, never a silent return to the legacy per-user selected-folder
    index. The legacy selected-folder seam stays reachable only where a caller builds
    ``AssistanceDispatch`` directly for a fixture, which installed startup never does.
    """
    from li.os_core_settings import CoreSearchProvider, default_provider
    from li.os_assistance_dispatch import AssistanceDispatch

    provider = default_provider() if core_provider is None else core_provider
    if not isinstance(provider, CoreSearchProvider):
        raise TypeError(
            'The installed assistance session must be wired to the shared CoreSearchProvider; '
            'normal startup never falls back to the legacy selected-folder manifest.')
    return AssistanceDispatch(preferences, manifest=manifest, knowledge=knowledge, apps=apps,
                              qt_call=qt_call, core_provider=provider)


def main():
    if os.getuid() == 0:
        raise PermissionError('Run local assistance as the signed-in user')
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime:
        raise OSError('A signed-in user runtime is required')
    state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home()/'.local/state'))) / 'herizon'
    from li.os_local_models import OwnedAssistanceModelSession
    from li.assistance_session import session_token
    from PySide6.QtCore import QCoreApplication, QTimer
    from li.os_assistance_qt import QtCallBridge
    from li.assistance_apps import RegisteredApps
    from li.command_knowledge import CommandKnowledge
    from li.file_manifest import FileManifest
    from li.storage_assistance import StorageAdapter, UDisksBackend
    app = QCoreApplication([])
    bridge = QtCallBridge()
    service = AssistanceService(Path(runtime)/'herizon',state,
        model_factory=lambda: OwnedAssistanceModelSession(state),
        session_token=session_token(os.environ.get('XDG_SESSION_ID',''),os.environ.get('DISPLAY','')))
    cache = Path(os.environ.get('XDG_CACHE_HOME',str(Path.home()/'.cache'))) / 'herizon'
    manifest = FileManifest(state.parent,cache.parent)
    dispatch = build_session_adapters(service.preferences,manifest=manifest,
        knowledge=CommandKnowledge(Path('/usr/share/herizon/command-knowledge')),
        apps=RegisteredApps(),qt_call=bridge.call)
    dispatch.storage = StorageAdapter(UDisksBackend(),dispatch.broker)
    dispatch.wire(service)
    stopped = threading.Event()
    finished = threading.Event()
    shutdown_error = []
    for signum in (signal.SIGINT,signal.SIGTERM):
        signal.signal(signum,lambda *_: stopped.set())
    timer = QTimer()
    timer.setInterval(250)
    def shutdown():
        try:
            service.stop()
        except Exception as exc:
            shutdown_error.append(exc)
        finally:
            finished.set()
    stopping = False
    def tick():
        nonlocal stopping
        if stopped.is_set() and not stopping:
            stopping = True
            # Keep Qt pumping until owned DBus callbacks and service accounting
            # finish. systemd KillMode=control-group bounds a stuck shutdown.
            threading.Thread(target=shutdown,daemon=True,name='Herizon-session-stop').start()
        if finished.is_set():
            app.quit()
    timer.timeout.connect(tick)
    try:
        service.start()
        timer.start()
        app.exec()
    finally:
        bridge.stop()
        manifest.close()
        if not stopping:
            service.stop()
    if shutdown_error:
        raise RuntimeError('Owned session shutdown is still pending') from shutdown_error[0]


if __name__ == '__main__':
    main()
