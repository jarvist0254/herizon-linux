"""Desktop compatibility facade; inference belongs to the signed-in core."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict
from pathlib import Path

from li.os_assistance_client import AssistanceClient
from li.assistance_session import expected_session_token_from_env
from li.os_assistance_preferences import PreferencesStore
from li.os_assistance_protocol import ProtocolError
from li.assistance_history import HistoryStore
# Pure planner helpers remain import-compatible for existing source tests.
from li.os_legacy_controller import (ROUTES, build_messages, explicit_fields, parse_proposal,
                                     proposal_allowed, wrap_proposal)

AVAILABILITY_CAUSES = frozenset({
    'service_missing',
    'connection_refused',
    'permission_denied',
    'session_affinity_unavailable',
    'timeout',
    'protocol_error',
    'transport_error',
})

RETRYABLE_CAUSES = frozenset({
    'service_missing',
    'connection_refused',
    'timeout',
})

KNOWN_APPLICATION_ERRORS = {
    'duplicate_request': 'Request ID was already used for different work',
    'unsupported_operation': 'This workflow has no registered local adapter',
    'core_paused': 'Local assistance is paused; ordinary Linux remains available',
    'proposal_state_unavailable': 'Action proposals are unavailable until their invalidation completes',
    'request_unavailable': 'Requested work is unavailable or its status expired',
}

# The service may word this differently per response, so no server copy of it is ever
# renderable: the receipt's absence is a fact about local state, not a server narrative.
RECEIPT_UNAVAILABLE_MESSAGE = 'The local action record is unavailable; no action was dispatched'

_CAUSE_MESSAGES = {
    'service_missing': 'Local assistance service is not running. Your saved choices are unchanged.',
    'connection_refused': 'Local assistance is not ready to accept connections. Your saved choices are unchanged.',
    'permission_denied': 'Local assistance socket permissions or ownership are invalid. Access was refused.',
    'session_affinity_unavailable': 'Local assistance is bound to a different graphical session. Start assistance in this session.',
    'timeout': 'Local assistance communication timed out. Your saved choices are unchanged.',
    'protocol_error': 'Local assistance protocol response was invalid. Your saved choices are unchanged.',
    'transport_error': 'Local assistance communication failed. Your saved choices are unchanged.',
}


def _classify_exception(exc: BaseException) -> tuple[str, bool, str]:
    if isinstance(exc, FileNotFoundError):
        cause = 'service_missing'
    elif isinstance(exc, ConnectionRefusedError):
        cause = 'connection_refused'
    elif isinstance(exc, PermissionError):
        cause = 'permission_denied'
    elif isinstance(exc, TimeoutError):
        cause = 'timeout'
    elif isinstance(exc, ProtocolError):
        cause = 'protocol_error'
    elif isinstance(exc, ValueError):
        cause = 'protocol_error'
    elif isinstance(exc, OSError):
        cause = 'transport_error'
    else:
        cause = 'transport_error'
    return cause, cause in RETRYABLE_CAUSES, _CAUSE_MESSAGES[cause]


def _classify_response(response: dict) -> tuple[str | None, bool, str]:
    error = response.get('error') if isinstance(response.get('error'), dict) else {}
    code = error.get('code')
    if code=='work_deadline':
        return 'timeout',True,'The local request timed out. Ask for a smaller step.'
    if code=='work_failed':
        return None,False,'Local assistance failed. Check the model, service and session with /doctor.'
    if code == 'receipt_unavailable':
        return None, False, RECEIPT_UNAVAILABLE_MESSAGE
    if code in KNOWN_APPLICATION_ERRORS:
        raw_msg = error.get('message')
        msg = raw_msg.strip() if isinstance(raw_msg, str) and raw_msg.strip() else KNOWN_APPLICATION_ERRORS[code]
        return None, False, msg
    if code == 'session_affinity_unavailable':
        cause = 'session_affinity_unavailable'
    elif code == 'connection_refused':
        cause = 'connection_refused'
    elif code in {'service_missing', 'service_unavailable', 'service_not_ready'}:
        cause = 'service_missing'
    elif code in {'permission_denied', 'foreign_uid', 'unsafe_socket'}:
        cause = 'permission_denied'
    elif code == 'timeout':
        cause = 'timeout'
    elif code in {'protocol_error', 'invalid_response', 'invalid_request', 'correlation_mismatch',
                  'response_too_large', 'incomplete_response'}:
        cause = 'protocol_error'
    else:
        state = response.get('state')
        if state == 'unavailable':
            cause = 'transport_error'
        else:
            cause = 'protocol_error'
    return cause, cause in RETRYABLE_CAUSES, _CAUSE_MESSAGES[cause]


from li.rc_sessions import Conversations

class CommandCenter(Conversations):
    """A thin per-window IPC client, with no model or filesystem scope owner."""

    def __init__(self, roots=(), state_dir=None, *, client=None):
        # Constructor paths are never authorization to search personal files.
        state = Path(state_dir) if state_dir is not None else Path(
            os.environ.get('XDG_STATE_HOME', str(Path.home()/'.local/state'))) / 'herizon'
        self.preferences = PreferencesStore(state)
        from li.haven_context import WorkingContext
        self._working = WorkingContext()
        self._stop_goal = threading.Event()
        self._memory_state = state
        self._history = HistoryStore(state)
        self.init_sessions()
        runtime = os.environ.get('XDG_RUNTIME_DIR')
        self.client = client or AssistanceClient(
            Path(runtime or '/run/user/'+str(getattr(os, 'getuid', lambda: -1)()))/'herizon',
            expected_session_token=expected_session_token_from_env(os.environ),
        )
        self._pending: set[str] = set()
        self._previews: dict[str,str] = {}
        self._lock = threading.RLock()
        self._closed = False

    def _context(self):
        return {'client': 'bubble', 'root_ids': list(self.preferences.load().root_ids), 'shell': 'none'}

    def _unavailable_status(self, cause: str = 'timeout') -> dict:
        prefs = self.preferences.load()
        values = asdict(prefs)
        values.update(
            service_state='unavailable',
            availability_cause=cause,
            retry_available=(cause in RETRYABLE_CAUSES),
            ai_enabled=False,
            message=_CAUSE_MESSAGES.get(cause, _CAUSE_MESSAGES['timeout']),
            network_required=False,
            heads={},
        )
        return values

    def _status_with_timeout(self, timeout: float | None = None):
        prefs = self.preferences.load()
        values = asdict(prefs)
        kwargs = {}
        if timeout is not None:
            kwargs['timeout'] = timeout
        try:
            response = self.client.request('status', {}, self._context(), **kwargs)
            if response.get('state') != 'complete':
                cause, retry_avail, msg = _classify_response(response)
                values.update(
                    service_state='unavailable',
                    availability_cause=cause,
                    retry_available=retry_avail,
                    ai_enabled=False,
                    message=msg,
                )
            else:
                values.update(response.get('payload', {}))
                values['service_state'] = 'available'
                values['availability_cause'] = None
                values['retry_available'] = False
                values['ai_enabled'] = bool(values['core_enabled'] and not values['privacy_paused'])
                values['message'] = 'Assistance paused' if not values['ai_enabled'] else 'Ready to help on this desktop'
        except (OSError, ValueError, ProtocolError) as exc:
            cause, retry_avail, msg = _classify_exception(exc)
            values.update(
                service_state='unavailable',
                availability_cause=cause,
                retry_available=retry_avail,
                ai_enabled=False,
                message=msg,
            )
        values['network_required'] = False
        values['heads'] = {}
        return values

    def status(self):
        return self._status_with_timeout(timeout=None)

    def recover_status(self):
        """Explicit Restore/Retry recovery; caller runs this in its background job.

        Normal status reads never launch services. Permission, affinity, protocol
        and timeout failures never justify taking over another session or work.
        """
        observed = self.status()
        if observed.get('availability_cause') in {'service_missing', 'connection_refused'}:
            import subprocess
            from li.assistance_session import recover_graphical_session
            try:
                recover_graphical_session()
            except (OSError, ValueError, subprocess.SubprocessError):
                return observed
            return self.retry_status()
        return observed

    def retry_status(self):
        """Explicitly invoked, bounded read-only recovery operation.

        Issues up to 3 status requests with fixed backoff and bounded per-attempt timeout,
        stopping immediately on available or non-retryable status. Target duration <= 1 second.
        """
        deadline = time.monotonic() + 0.9
        status = None
        for attempt in range(3):
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                break
            attempt_timeout = min(0.25, remaining)
            status = self._status_with_timeout(timeout=attempt_timeout)
            if status.get('service_state') == 'available' or not status.get('retry_available', False):
                return status
            if attempt < 2:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.05 * (attempt + 1), remaining))
        return status if status is not None else self._unavailable_status('timeout')

    def _observe(self, field, desired):
        deadline = time.monotonic() + 1
        while True:
            status = self.status()
            if status['service_state'] == 'unavailable' or status.get(field) == desired:
                return status
            if time.monotonic() >= deadline:
                status['settings_pending'] = True
                status['message'] = 'Choice saved; waiting for local assistance to apply it'
                return status
            time.sleep(.05)

    def set_chat_show(self, visible):
        self.preferences.set_chat_show(visible)
        return self._observe('chat_show', visible)

    def set_paused(self, paused):
        finish=self.begin_cancel() if paused else None
        try:
            self.preferences.set_privacy_paused(paused)
        finally:
            if finish is not None:
                with self._lock:
                    self._working.reset()
                    self._snapshot=None
                finish()
        return self._observe('privacy_paused', paused)

    def set_ai_enabled(self, enabled):
        finish=None if enabled else self.begin_cancel()
        try:
            self.preferences.set_core_enabled(enabled)
        finally:
            if finish is not None:
                with self._lock:
                    self._working.reset()
                    self._snapshot=None
                finish()
        return self._observe('core_enabled', enabled)

    def set_retain_conversations(self, retain):
        return self.preferences.set_retain_conversations(retain)

    def set_retain_receipts(self, retain):
        return self.preferences.set_retain_receipts(retain)

    def set_retention_choices(self, retain_conversations, retain_receipts):
        return self.preferences.set_retention_choices(retain_conversations, retain_receipts)

    @staticmethod
    def _failure(response):
        error = response.get('error') if isinstance(response.get('error'), dict) else {}
        error_code = error.get('code')
        messages = {'busy': 'Assistance is busy. Wait for the current work or cancel it.',
                    'cancelled': 'Request cancelled. Any action outcome is shown in its receipt.',
                    'unavailable': 'Assistance is paused or unavailable. Resume it in settings.',
                    'refused': 'This workflow needs a supported installed action and your explicit selection.'}
        state = response.get('state', 'error')
        if error_code == 'session_affinity_unavailable':
            cause = 'session_affinity_unavailable'
            msg = _CAUSE_MESSAGES[cause]
        elif error_code:
            cause, _, msg = _classify_response(response)
        elif state == 'unavailable':
            cause = None
            msg = messages['unavailable']
        else:
            cause = None
            msg = messages.get(state, 'Local assistance could not complete this request.')
        payload = response.get('payload') if isinstance(response.get('payload'), dict) else {}
        result = dict(payload)
        result.update(
            state=state,
            message=msg,
            actions=[],
            citations=[],
            heads={},
            availability_cause=cause,
            retry_available=(cause in RETRYABLE_CAUSES) if cause is not None else False,
        )
        return result

    def _operation(self, operation, payload):
        revision=getattr(self._stream,'revision',self._revision)
        interrupted={'state':'cancelled','message':'Cancelled. Check receipts for approved actions.','actions':[]}
        with self._lock:
            if revision!=self._revision:
                return interrupted
            if self._closed:
                return {'state': 'unavailable', 'message': 'This chat window is closed.', 'actions': []}
        try:
            response = self.client.request(operation, payload, self._context())
            request_id = response.get('request_id')
            if response['state'] == 'accepted':
                request_id = response['request_id']
                with self._lock:
                    self._pending.add(request_id)
                    cancelled = self._closed or revision!=self._revision
                try:
                    if cancelled:
                        self.client.cancel(request_id)
                    callback=getattr(self._stream,'callback',None)
                    # An older service may send a guess before the client has
                    # checked the name against the installed assistant profile.
                    if callback and operation=='explain':
                        from li.rc_dialogue import name_question
                        if name_question(payload.get('query')):callback=None
                    response = self.client.wait(request_id,on_delta=callback) if callback else self.client.wait(request_id)
                finally:
                    with self._lock:
                        self._pending.discard(request_id)
            if operation!='confirm' and (self._closed or revision!=self._revision):
                return interrupted
            result = response.get('payload', {}).get('result')
            if isinstance(result, dict) and response['state'] in {'complete', 'cancelled', 'error'}:
                if response['state']=='complete' and request_id:
                    with self._lock:
                        if operation!='confirm' and (self._closed or revision!=self._revision):
                            return interrupted
                        for action in result.get('actions',[]):
                            if isinstance(action,dict) and isinstance(action.get('id'),str):
                                if len(self._previews)>=256:
                                    self._previews.pop(next(iter(self._previews)))
                                self._previews[action['id']]=request_id
                return {**result, 'request_state': response['state'], 'request_id': request_id,
                        'receipt_id': response.get('payload', {}).get('receipt_id')}
            return {**self._failure(response),'request_id':request_id}
        except (OSError, ValueError, ProtocolError) as exc:
            cause, retry_avail, msg = _classify_exception(exc)
            return {
                'state': 'unavailable',
                'availability_cause': cause,
                'retry_available': retry_avail,
                'message': msg,
                'actions': [],
                'citations': [],
                'heads': {},
            }

    def _chat(self, text):
        from li.haven_goals import is_goal,run,reply
        if is_goal(text):
            self._stop_goal.clear()
            def generate(prompt):
                r=self._operation('explain',{'query':prompt,'draft':True})
                if r.get('actions') or r.get('request_state')!='complete':raise RuntimeError('Draft interrupted')
                return r.get('answer')
            try:answer=run(text,generate,self._stop_goal.is_set)
            except (OSError,ValueError,KeyError):answer='Could not access the private goal folder. Check available space and file ownership.'
            return reply(answer)
        from li.haven_context import private
        from li.haven_guard import guard
        from li.manual_qrag import explicit
        from li.rc_dialogue import dialogue, name_question, name_confirmation, PROFILE_NAME, simplify_request
        from li.rc_intent import opener
        with self._lock:
            from li.haven_memory import respond
            reply=guard(text)
            source='safety'
            if not reply and name_confirmation(text)=='assistant':
                return dict(state='advisory',request_state='complete',answer=PROFILE_NAME,
                            actions=[],citations=[],heads={'route':'product_identity'},message='Local assistant profile')
            ordinary=not (opener(text) or name_question(text))
            if not reply and ordinary:
                reply=respond(self._memory_state,self._working,text)
                source='memory'
                if not reply:
                    reply=self._working.recall(text)
                    source=getattr(self._working,'recall_source','memory')
            if not reply and ordinary and not explicit(text):
                from li.haven_security import answer as security_answer
                from li.haven_desktop_facts import answer as desktop_answer
                reply=desktop_answer(text)
                source='desktop_help'
                if not reply:
                    reply=security_answer(text)
                    source='security_help'
            if not reply and ordinary and not private(text) and not explicit(text):
                from li.haven_reference import answer as reference,guide
                from li.haven_writing import answer as writing
                from li.haven_tasks import answer as tasks
                for source,helper in (('task_help',tasks),('reference',reference),('writing',writing),('guide',guide)):
                    reply=helper(text)
                    if reply:break
            if reply:
                return dict(state='advisory',request_state='complete',answer=reply,actions=[],citations=[],heads={'route':'local_context','source':source},message='Local context')
            rows=[] if private(text) or explicit(text) else dialogue(text,self._working.export())
            if not rows and simplify_request(text):
                return dict(state='advisory',request_state='complete',
                            answer='What would you like me to explain more simply?',
                            actions=[],citations=[],heads={'route':'local_context'},message='Local context')
        payload={'query':text}
        if rows:payload['dialogue']=rows
        result=self._operation('explain',payload)
        if (result.get('heads') or {}).get('route')=='local_model' and not result.get('error'):
            # Never let a model rename the installed assistant. Clearly identify
            # verified metadata when the answer did not agree with it.
            import re
            from li.rc_dialogue import unverified_action
            if name_question(text) and not re.fullmatch(
                    r"(?i)(?:(?:i am|i'm|i’m|my name is|you can call me|call me) )?Herizon[.!]?",
                    (result.get('answer') or '').strip()):
                result.update(answer=PROFILE_NAME,message='Local assistant profile',
                              heads={'route':'product_identity'})
            if unverified_action(result.get('answer') or ''):
                result.update(answer='There is no verified action result. Check /goals or use /plan to review a change.',
                              heads={'route':'action_guard'})
        return result

    def history(self):
        try:
            if not self.preferences.load().retain_conversations:
                return []
            return [{'speaker':'You' if row['speaker']=='user' else 'Herizon','text':row['text']}
                    for row in self._history.load()]
        except (OSError,ValueError):
            # Empty history is a successful read.  None tells the UI it may
            # retry later without overwriting an unavailable saved transcript.
            return None

    def cancel_proposal(self, proposal_id):
        with self._lock:
            request_id=self._previews.pop(proposal_id,None)
        if request_id:
            self.client.cancel(request_id)
        return {'state':'cancelled','message':'Action review cancelled'}

    def execute(self, action_id):
        with self._lock:
            if self._previews.pop(action_id,None) is None:
                return dict(state='refused',message='Proposal missing or expired. Review a new plan.',error=True,code=4)
        result = self._operation('confirm', {'proposal_id': action_id})
        receipt = result.get('receipt')
        if isinstance(receipt, dict):
            state = receipt.get('state', 'uncertain')
            message = {'observed': 'The selected action was observed.',
                       'failed': 'The selected action failed. Inspect its receipt before trying again.',
                       'uncertain': 'The action outcome is uncertain. Inspect its receipt before trying again.'}.get(state, 'The action outcome is uncertain.')
            return {**result, 'state': state, 'message': message}
        return result

    def finish_project(self,key,approve=False):
        from li.rc_draft_store import finish
        with self._turn:
            prefs=self.preferences.load()
            return finish(self,key,approve is True and not self._closed and prefs.core_enabled and not prefs.privacy_paused)

    def begin_cancel(self):
        # Revoke local approvals synchronously, even if IPC needs a worker.
        from li.rc_goal import cancel
        # Signal immediately if a durable receipt is being reserved. Recheck
        # under the client lock in case the foreground session changed.
        review=self._document_review
        if review is not None:
            review.clear()
        with self._lock:
            self._revision+=1
            self._forget_pending=None
            cancel(self)
            pending=tuple(dict.fromkeys((*self._pending,*self._previews.values())))
            self._previews.clear()
            self._plans.clear()
            if self._document_review is not None:
                self._document_review.clear()
            noca_busy=self._noca_busy
        return lambda:self._finish_cancel(pending,noca_busy)

    def cancel_pending(self):
        return self.begin_cancel()()

    def _finish_cancel(self,pending,noca_busy):
        self.desktop.cancel()
        if noca_busy:
            from li.rc_noca import query
            query('cancel')
        failed = False
        for request_id in pending:
            try:
                response=self.client.cancel(request_id)
                if (not isinstance(response,dict) or response.get('state')!='complete' or
                        response.get('payload',{}).get('cancel_acknowledged') is not True):
                    failed=True
            except (OSError, ValueError, ProtocolError):
                failed = True
        return {'state': 'uncertain' if failed else 'cancelled',
                'message': 'Cancellation could not be acknowledged.' if failed else 'Cancellation acknowledged; action receipts remain authoritative.'}

    def close(self):
        # Revoke a reservation before waiting on the client lock held by it.
        review=self._document_review
        if review is not None:
            review.clear()
        with self._lock:
            self._closed = True
            self._working.reset()
        # A disconnected/hidden UI cannot stop the independent session service.
        # Cancel this client's own IDs asynchronously, without delaying Qt exit.
        threading.Thread(target=self.begin_cancel(), daemon=True, name='Herizon-client-close').start()
