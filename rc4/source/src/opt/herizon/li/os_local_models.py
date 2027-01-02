"""Owned local inference processes; no downloads or remote inference endpoints."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
from li import adaptive
from li import qwen_runtime as _qwen
import time
import urllib.request
from pathlib import Path


# Chat completion budget for the local controller server. Cold in-guest first
# inference measured ~30 s warm and longer cold; the bubble offers Cancel, so
# waiting past the old 30 s default beats a spurious timeout wall.
COMPLETION_TIMEOUT_SECONDS = 120


def checked_model(config):
    config = Path(config).resolve(strict=True)
    data = json.loads(config.read_text())
    relative = data['file']
    if not isinstance(relative, str) or Path(relative).is_absolute() or any(p in {'', '.', '..'} for p in relative.replace('\\', '/').split('/')):
        raise ValueError('invalid controller model path')
    model = (config.parent/relative).resolve(strict=True)
    if not model.is_relative_to(config.parent) or not model.is_file():
        raise ValueError('controller model outside owned assets')
    digest = hashlib.sha256()
    with model.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != data['sha256']:
        raise ValueError('controller model hash mismatch')
    return model, data


def _terminate(process):
    stopped = process is None
    try:
        if process and process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass  # The child exited between poll and terminate.
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                process.wait(timeout=4)
        stopped = True
    finally:
        if stopped:
            _close_worker_pipes(process)


def _popen(command, **kwargs):
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(command, **kwargs)


def _close_worker_pipes(process):
    if process is None:
        return
    for name in ('stdin', 'stdout'):
        stream = getattr(process, name, None)
        if stream is not None:
            try:
                stream.close()
            except (OSError, ValueError):
                pass


class _TrackedWorker:
    """Observe owned child exits with one blocking waiter per live process."""

    def _init_worker_tracking(self, kind):
        self._worker_kind = kind
        self._worker_event_sink = None
        self._worker_stops = {}
        self._worker_close_reason = 'session_closed'
        self._worker_close_idle_seconds = None
        self._worker_close_idle_reason = None
        self._last_worker_exit = None
        self._worker_tracking_error = False
        self._retiring_process = None

    def _finish_retiring(self):
        """Finish a prior failed teardown before a worker can be reused."""
        process = self._retiring_process
        if process is not None:
            _terminate(process)
            if self.process is process:
                self.process = None
            self._retiring_process = None

    def _note_worker_stop(self, process, reason, *, idle_seconds=None, idle_reason=None):
        # A process already observed dead is not reclassified as an intended stop.
        with self._lock:
            if process is None:
                return
            try:
                if process.poll() is not None:
                    return
                info = {'reason': reason}
                if type(idle_seconds) is int:
                    info['idle_seconds'] = idle_seconds
                if idle_reason in ('adaptive', 'session idle limit'):
                    info['idle_reason'] = idle_reason
                self._worker_stops[process] = info
            except Exception:
                # Diagnostics must never prevent the actual stop request.
                self._worker_tracking_error = True

    def _watch_worker(self, process):
        def wait_for_exit():
            try:
                code = process.wait()
            except Exception:
                self._worker_tracking_error = True
                return
            observed_monotonic = int(time.monotonic() * 1000)
            observed_unix = int(time.time() * 1000)
            with self._lock:
                requested = self._worker_stops.pop(process, None)
                event = {'worker': self._worker_kind,
                         'classification': 'stop_requested' if requested else 'unexpected_exit',
                         'reason': requested['reason'] if requested else 'no_stop_requested',
                         'exit_code': code if type(code) is int else None,
                         'observed_at_monotonic_ms': observed_monotonic,
                         'observed_at_unix_ms': observed_unix}
                if requested:
                    event.update({key: requested[key] for key in ('idle_seconds', 'idle_reason') if key in requested})
                self._last_worker_exit = event
                sink = self._worker_event_sink
            if callable(sink):
                try:
                    sink(event)
                except Exception:
                    pass
        try:
            threading.Thread(target=wait_for_exit, daemon=True,
                             name='Herizon-' + self._worker_kind + '-exit').start()
        except (OSError, RuntimeError):
            # Failure to start diagnostics must not change worker operation.
            self._worker_tracking_error = True


class LocalControllerModel(_TrackedWorker):
    def __init__(self, config=None, *, binary=None, gpu_layers=0):
        self.config = Path(config or '/opt/herizon/controller/controller.json')
        self.binary = Path(binary or '/opt/herizon/llama/llama-server')
        self.gpu_layers = int(gpu_layers)
        self.process = None
        self._disabled = True
        self._busy = 0
        self._idle_stop = None
        self._lock = threading.RLock()
        self._init_worker_tracking('controller')
        self._verified = None
        self._qwen_serial = threading.Lock()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _qwen.NoRedirect())

    def activate(self):
        with self._lock:
            self._disabled = False

    def _start(self):
        with self._lock:
            if self._disabled:
                raise RuntimeError('inference disabled')
            self._finish_retiring()
            if self.process and self.process.poll() is None:
                return self.process
            # Reverify after each process restart; do not cache stale asset hashes.
            try:
                model, _ = checked_model(self.config)
                if not self.binary.is_file() or not os.access(self.binary,os.X_OK):
                    raise FileNotFoundError()
            except (OSError,ValueError,TypeError,KeyError):
                raise _qwen.LocalReplyError(_qwen.ASSET_ERROR) from None
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                self._port = sock.getsockname()[1]
            self._key = secrets.token_urlsafe(24)
            env = {k: v for k, v in os.environ.items() if not k.startswith('LLAMA_')}
            env['LLAMA_API_KEY'] = self._key
            if os.name == 'posix':
                env['LD_LIBRARY_PATH'] = str(self.binary.parent)
            command = [str(self.binary), '-m', str(model), '--host', '127.0.0.1', '--port', str(self._port),
                       '-c', '4096', '-t', str(adaptive.controller_threads()), '--parallel', '1', '-ngl', str(self.gpu_layers),
                       '--reasoning', 'off', '--reasoning-budget', '0', '--chat-template-kwargs', '{"enable_thinking":false}']
            # Limit prompt processing as well as decoding under the existing adaptive policy.
            command.extend(['--threads-batch', command[command.index('-t')+1], '--poll', '0',
                            '--poll-batch', '0', '--cache-ram', '0', '--no-context-shift', '--no-webui'])
            self.process = _popen(command, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            process = self.process
            self._watch_worker(process)
        deadline = time.monotonic()+60
        while time.monotonic() < deadline:
            if process.poll() is not None or self._disabled:
                raise RuntimeError('local model startup cancelled or failed')
            try:
                self._http('/health', timeout=1)
                return process
            except (OSError, ValueError):
                time.sleep(.1)
        # Retire this failed start without disabling a still-live session.
        _qwen._retire(self, process, _terminate)
        raise TimeoutError('local controller startup deadline')

    def _http(self, path, data=None, timeout=30):
        request = urllib.request.Request(f'http://127.0.0.1:{self._port}{path}',
                    data=json.dumps(data).encode() if data is not None else None,
                    headers={'Content-Type':'application/json', 'Authorization':'Bearer '+self._key})
        with self._opener.open(request, timeout=timeout) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError('local controller response exceeds bound')
        return _qwen.decode_wire(raw)

    @adaptive.managed(_terminate)
    def complete(self, messages, max_tokens=192):
        schema = {'type':'object', 'properties':{
            'route':{'type':'string','enum':['system','documents','intent','autofill','diagnose','apps','refuse']},
            'query':{'type':'string'}, 'fields':{'type':'array','items':{'type':'string'}}},
            'required':['route','query','fields'], 'additionalProperties':False}
        return _qwen.generate(self, messages, max_tokens, COMPLETION_TIMEOUT_SECONDS, _terminate, schema=schema)

    @adaptive.managed(_terminate)
    def guidance(self, messages, max_tokens=384, *, passage_count=None):
        """Read-only general assistance or constrained manual selection."""
        generated = _qwen.generate(self, messages, max_tokens, COMPLETION_TIMEOUT_SECONDS, _terminate,
                                   passage_count=passage_count)
        return _qwen.checked_guidance(messages, generated, passage_count)

    @adaptive.managed(_terminate)
    def _qwen_count(self, text):
        return _qwen.count_tokens(self, text)

    def close(self):
        with self._lock:
            self._disabled = True
            adaptive.cancel(self)
            process = self.process if self.process is not None else self._retiring_process
            if self._retiring_process is not None and self._retiring_process is not process:
                raise RuntimeError('Multiple owned workers require cleanup')
            self._retiring_process = process
            self._note_worker_stop(process, self._worker_close_reason,
                                   idle_seconds=self._worker_close_idle_seconds,
                                   idle_reason=self._worker_close_idle_reason)
        _terminate(process)
        with self._lock:
            if self.process is process:self.process = None
            if self._retiring_process is process:self._retiring_process = None


class HeadService(_TrackedWorker):
    """Torch stays outside the desktop process and exits completely when AI is off."""
    def __init__(self, runtime, registry=None, route_head_manifest=None):
        self.runtime = runtime
        self.registry = Path(registry or '/opt/herizon/models/registry.json')
        self.route_head_manifest = Path(route_head_manifest or '/opt/herizon/controller/route-head/manifest.json')
        self.process = None
        self._disabled = True
        self._busy = 0
        self._idle_stop = None
        self._lock = threading.RLock()
        self._init_worker_tracking('heads')
        self._responses = None
        self._call_lock = threading.Lock()

    def activate(self):
        with self._lock:
            self._disabled = False

    def _start(self):
        with self._lock:
            if self._disabled:
                raise RuntimeError('head inference disabled')
            self._finish_retiring()
            if self.process and self.process.poll() is None:
                return self.process, self._responses
            if self.process is not None:
                _close_worker_pipes(self.process)
                self.process, self._responses = None, None
            command = [sys.executable, '-u', '-m', 'li.os_head_worker', '--state', str(self.runtime.state), '--registry', str(self.registry)]
            if self.route_head_manifest.is_file():
                command += ['--route-head', str(self.route_head_manifest)]
            for root in self.runtime.roots:
                command += ['--root', str(root)]
            env = os.environ.copy()
            env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', TOKENIZERS_PARALLELISM='false', OMP_NUM_THREADS='2', MKL_NUM_THREADS='2')
            # The worker is a fresh interpreter that must import li and torch
            # without ambient help: `python -m` only adds the child CWD, and
            # guest launchers (systemd acceptance, desktop autostart) run with
            # an alien CWD and no PYTHONPATH. Derive both entries from this
            # file's location so the child works from any CWD or environment.
            package_root = Path(__file__).resolve().parent.parent
            worker_path = [str(package_root)]
            bundled_python = package_root / 'python'
            if bundled_python.is_dir():
                worker_path.append(str(bundled_python))
            ambient = env.get('PYTHONPATH', '')
            if ambient:
                worker_path.append(ambient)
            env['PYTHONPATH'] = os.pathsep.join(worker_path)
            process = _popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
            responses = queue.Queue()
            self.process, self._responses = process, responses
            self._watch_worker(process)
            def read():
                try:
                    while True:
                        line = process.stdout.readline(2_097_153)
                        if not line:
                            break
                        responses.put(line)
                finally:
                    responses.put(None)
            threading.Thread(target=read, daemon=True, name='Herizon-head-output').start()
            return process, responses

    @adaptive.managed(_terminate)
    def call(self, operation, **values):
        with self._call_lock:
            return self._call(operation, **values)

    def _call(self, operation, **values):
        process, responses = self._start()
        request_id = secrets.token_hex(16)
        request = json.dumps(dict(operation=operation, request_id=request_id, **values))+'\n'
        if len(request) > 16384:
            raise ValueError('head request exceeds bound')
        raw = None
        try:
            process.stdin.write(request)
            process.stdin.flush()
            raw = responses.get(timeout=90)
            if not raw or len(raw) > 2_097_152 or self._disabled:
                raise RuntimeError('head response unavailable or cancelled')
            envelope = json.loads(raw)
            if not isinstance(envelope, dict) or envelope.get('request_id') != request_id or not isinstance(envelope.get('result'), dict):
                raise RuntimeError('head response correlation mismatch')
            response = envelope['result']
            if response.get('worker_error'):
                raise RuntimeError(response['worker_error'])
            return response
        except (OSError, queue.Empty, ValueError, TypeError, RuntimeError) as exc:
            if not isinstance(exc, queue.Empty) and not self._disabled:
                try:
                    # EOF/broken pipe can precede the waiter's reaping. Allow a
                    # naturally exiting worker to be observed before stopping it.
                    process.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    pass
            self.close(reason='request_failure')  # No timed-out/late response can reach the next request.
            cause = (type(exc).__name__ + ': ' + str(exc)).strip()[:200]
            raise RuntimeError('head request failed or cancelled (' + cause + ')') from exc

    def close(self, reason=None):
        with self._lock:
            self._disabled = True
            adaptive.cancel(self)
            process = self.process if self.process is not None else self._retiring_process
            if self._retiring_process is not None and self._retiring_process is not process:
                raise RuntimeError('Multiple owned workers require cleanup')
            self._retiring_process = process
            self._note_worker_stop(process, reason or self._worker_close_reason,
                                   idle_seconds=self._worker_close_idle_seconds if reason is None else None,
                                   idle_reason=self._worker_close_idle_reason if reason is None else None)
        _terminate(process)
        with self._lock:
            if self.process is process:self.process = None
            if self._retiring_process is process:self._retiring_process = None


class OwnedAssistanceModelSession:
    """The session core's sole owner of existing controller/head lifecycle.

    Legacy desktop choices are read before this facade is created. Enablement
    here is in memory only: preferences and admission belong to the service.
    Typed effects have separate registered adapters, never model-generated argv.
    """
    def __init__(self, state_dir, roots=()):
        from li.os_assistance_preferences import PreferencesStore
        from li.os_legacy_controller import LocalCommandCenter
        self.preferences = PreferencesStore(Path(state_dir))
        self.preferences.load()
        self.center = LocalCommandCenter(roots, state_dir)
        self.center._enabled = True
        self._closed = False
        self._teardown_complete = False
        self._session_lock = threading.RLock()

    def worker_running(self):
        for worker in (self.center.model, self.center.head_service):
            with worker._lock:
                for proc in (worker.process, worker._retiring_process):
                    if proc is not None:
                        try:
                            if proc.poll() is None:return True
                        except Exception:
                            return True  # Unknown ownership is not an idle worker.
        return False

    def set_worker_event_sink(self, sink):
        for worker in (self.center.model, self.center.head_service):
            with worker._lock:
                worker._worker_event_sink = sink

    def worker_tracking_state(self):
        return ('unavailable' if any(worker._worker_tracking_error for worker in
                (self.center.model, self.center.head_service)) else 'active')

    def set_worker_stop_reason(self, reason, *, idle_seconds=None, idle_reason=None):
        for worker in (self.center.model, self.center.head_service):
            with worker._lock:
                worker._worker_close_reason = reason
                worker._worker_close_idle_seconds = idle_seconds
                worker._worker_close_idle_reason = idle_reason

    def run(self, operation, payload):
        if operation != 'explain':
            raise ValueError('Model assistance cannot execute an operation')
        with self._session_lock:
            if self._closed:
                raise RuntimeError('Owned model session is closed')
        query=payload['query']
        from li.haven_guard import stored_credential_warning
        warning=stored_credential_warning(query)
        if warning:
            return dict(state='advisory',message='Local desktop help',answer=warning,
                        actions=[],citations=[],heads={},network_required=False)
        from li.rc_dialogue import service_help
        if payload.get('draft') is True:
            from li.haven_guard import private_outbound
            from li.rc_artifact import checked_task
            if private_outbound(checked_task(query) if query.startswith('Python source: ') else query):
                raise ValueError('Sensitive request')
            with self._session_lock:
                if self._closed:raise RuntimeError('Owned model work was cancelled')
                self.center.model.activate()
            plan=query.startswith('Planning question: ')
            instruction=('Offer specific, practical advice in two sentences. Do not claim any work has been done. Do not ask for secrets.' if plan else 'Write only the requested draft section. Never claim to have run commands. Do not ask for secrets. Return plain source without code fences for code.')
            source=query.startswith('Python source: ')
            if source:instruction=_qwen.SOURCE_PROMPT
            answer=self.center.model.guidance([dict(role='system',content=instruction),dict(role='user',content=query)],
                                              max_tokens=_qwen.SOURCE_BUDGET if source else 128 if plan else 384)
            with self._session_lock:
                if self._closed:raise RuntimeError('Session closed')
            return dict(state='advisory',message='Private draft',answer=answer,actions=[],citations=[],
                        heads={'route':'draft'},usage=getattr(self.center.model,'_last_usage',{}),network_required=False)
        if 'observed' not in payload:
            from li.topics import guidance
            reply=guidance(query)
            if reply is not None:return reply
            direct=service_help(query)
            if direct:
                return {'state':'advisory','message':'Local desktop help','answer':direct,'actions':[],
                        'citations':[],'heads':{},'network_required':False}
        if 'observed' in payload:
            # Native measurements need the selected heads/generator, not a
            # second general controller process or latent factual guidance.
            with self._session_lock:
                if self._closed:raise RuntimeError('Owned model work was cancelled')
                self.center.head_service.activate()
            result = self.center.head_service.call('observe', query=query, observed=payload['observed'])
            with self._session_lock:
                if self._closed:
                    raise RuntimeError('Owned model work was cancelled')
            return result
        with self._session_lock:
            if self._closed:raise RuntimeError('Owned model work was cancelled')
            self.center.model.activate()
        from li.manual_qrag import retrieve,explicit,select
        citations=[]
        # Predictions are model inputs. An error requires an observed failure.
        details={'route':'manual' if explicit(query) else 'local_model'}
        if not explicit(query):
            import re
            if re.search(r'\b(network|wifi|wi-fi|ethernet|connectivity|dns)\b',query,re.I):
                details['intent']='network_help'
            if re.search(r'\b(wine|proton)\b',query,re.I):
                details['compatibility']='wine_proton'
        if explicit(query):
            passages=retrieve(query)
            answer,citations=select(query,passages,self.center.model)
        else:
            from li.haven_context import assemble
            from li.haven_guard import general,review
            from li.haven_reference import uncertainty
            # Avoid running the OS inventory and manual search for a general conversation.
            from li.rc_dialogue import (name_question,prompt_for,repeated,echoed_request,unverified_action,
                                        casual_statement,observation_receipt,unrequested_offer)
            from li.rc_intent import opener
            chat=general(query) or name_question(query) or opener(query)
            observation=chat and casual_statement(query)
            if chat:
                prompt=prompt_for(query,_qwen.CHAT)
            else:
                # Only OS grounding consumes classifier labels. Ordinary chat
                # and explicit manual lookup never need the task-head worker.
                from li.herizon_grounding import build_grounded_system_prompt
                with self._session_lock:
                    if self._closed:raise RuntimeError('Owned model work was cancelled')
                    self.center.head_service.activate()
                advisory=self.center.head_service.call('analyze',query=query,
                    heads=['intent','error','recovery','compatibility'])
                labels={name:value.get('label','unavailable') for name,value in advisory.get('predictions',{}).items()}
                details['consulted']={k:v for k,v in labels.items() if k in ('intent','error','recovery','compatibility')
                                      and isinstance(v,str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}',v)}
                with self._session_lock:
                    if self._closed:raise RuntimeError('Owned model work was cancelled')
                prompt=build_grounded_system_prompt(query,labels,retrieve(query))
            messages=assemble(self.center.model,prompt,query,payload.get('dialogue',[]))
            try:
                def approved_partial(text, usage=None):
                    # Suppress uncertain identity, receipt and duplicate prefixes.
                    if not messages:return
                    if (not name_question(query) and not unverified_action(text)
                            and not echoed_request(query,text,prefix=True)
                            and not (observation and unrequested_offer(text,prefix=True))
                            and not any(m['role']=='assistant' and m['content'].startswith(text) for m in messages)
                            and review(query,text)==text and uncertainty(query,text,len(messages)>2)==text):
                        self._rc_publish(text,usage)
                    elif usage:self._rc_publish('',usage)
                self.center.model._rc_publish=approved_partial if getattr(self,'_rc_publish',None) else None
                try:
                    def needs_receipt(value):
                        return (observation and messages and value not in _qwen.NOT_HISTORY
                                and (echoed_request(query,value) or unrequested_offer(value))
                                and not unverified_action(value) and review(query,value)==value)
                    answer=self.center.model.guidance(messages) if messages else _qwen.SHORTEN
                    details['generated']=bool(messages and answer not in _qwen.NOT_HISTORY)
                    if messages and not needs_receipt(answer) and (echoed_request(query,answer) or repeated(query,answer,messages)):
                        # Retry only an otherwise successful advisory decode. No
                        # tools or side effects can be retried here.
                        original=messages
                        if echoed_request(query,answer):
                            prompt+='\nAnswer the question in your own words. If unclear, ask for the missing information.'
                        messages=assemble(self.center.model,prompt,query,[])
                        answer=self.center.model.guidance(messages) if messages else _qwen.SHORTEN
                        if not needs_receipt(answer) and (echoed_request(query,answer) or repeated(query,answer,original)):
                            return dict(state='error',error=True,code=3,retry_available=True,
                                        message='Repeated model response',
                                        answer='The local model repeated text instead of answering. Rephrase the question or try /new.',
                                        heads={'route':'local_model'},actions=[],citations=[])
                    if needs_receipt(answer):
                        answer=observation_receipt(query)
                        details['route']='observation_ack'
                finally:
                    self.center.model._rc_publish=None
            except _qwen.LocalReplyError as error:
                return dict(state='error', error=True,code=3,retry_available=True,
                            message='Local model unavailable', answer=str(error)+' Check /doctor and retry.',
                            heads={'route':'local_model','error':'local_reply'},actions=[],citations=[])
            if unverified_action(answer):
                answer='I have no verified action result for that. Use /goals for scripts, /desktop for apps or /plan for a supported action.'
                details['route']='action_guard'
            checked=review(query,answer)
            if checked!=answer:
                details['route']='policy_guard'
                answer=checked
            else:
                filtered=uncertainty(query,answer,bool(messages and len(messages)>2))
                if filtered!=answer:details['route']='uncertainty'
                answer=filtered
            # The verified manual selector is the only source of manual citations.
        result={'state':'advisory','message':'Local guidance','answer':answer,'actions':[],
                'citations':citations,'heads':details,'network_required':False}
        with self._session_lock:
            if self._closed:
                raise RuntimeError('Owned model work was cancelled')
        return result

    def cancel(self, request_id):
        self.close()

    def close(self):
        with self._session_lock:
            if self._closed and self._teardown_complete:
                return
            self._closed = True
            # A failed teardown remains retryable while all activations stay
            # blocked. Serialize concurrent close calls through this lock.
            self.center.cancel_pending()
            self._teardown_complete = True
