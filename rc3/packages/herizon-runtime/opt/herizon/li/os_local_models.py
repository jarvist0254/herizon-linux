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
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=4)


def _popen(command, **kwargs):
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(command, **kwargs)


class LocalControllerModel:
    def __init__(self, config=None, *, binary=None, gpu_layers=0):
        self.config = Path(config or '/opt/herizon/controller/controller.json')
        self.binary = Path(binary or '/opt/herizon/llama/llama-server')
        self.gpu_layers = int(gpu_layers)
        self.process = None
        self._disabled = True
        self._busy = 0
        self._idle_stop = None
        self._lock = threading.RLock()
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
                       '-c', '4096', '-t', str(adaptive.snapshot()['controller_threads']), '--parallel', '1', '-ngl', str(self.gpu_layers),
                       '--reasoning', 'off', '--reasoning-budget', '0', '--chat-template-kwargs', '{"enable_thinking":false}']
            # Limit prompt processing as well as decoding under the existing adaptive policy.
            command.extend(['--threads-batch', command[command.index('-t')+1], '--poll', '0',
                            '--poll-batch', '0', '--cache-ram', '0', '--no-context-shift', '--no-webui'])
            self.process = _popen(command, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            process = self.process
        deadline = time.monotonic()+60
        while time.monotonic() < deadline:
            if process.poll() is not None or self._disabled:
                raise RuntimeError('local model startup cancelled or failed')
            try:
                self._http('/health', timeout=1)
                return process
            except (OSError, ValueError):
                time.sleep(.1)
        self.close()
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
            process, self.process = self.process, None
        _terminate(process)


class HeadService:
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
        self._responses = None
        self._call_lock = threading.Lock()

    def activate(self):
        with self._lock:
            self._disabled = False

    def _start(self):
        with self._lock:
            if self._disabled:
                raise RuntimeError('head inference disabled')
            if self.process and self.process.poll() is None:
                return self.process, self._responses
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
            self.close()  # No timed-out/late response can reach the next request.
            cause = (type(exc).__name__ + ': ' + str(exc)).strip()[:200]
            raise RuntimeError('head request failed or cancelled (' + cause + ')') from exc

    def close(self):
        with self._lock:
            self._disabled = True
            adaptive.cancel(self)
            process, self.process = self.process, None
        _terminate(process)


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
        self._session_lock = threading.RLock()

    def worker_running(self):
        proc=getattr(self.center.model,'process',None)
        return proc is not None and proc.poll() is None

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
            answer=uncertainty(query,answer,bool(messages and len(messages)>2)) if checked==answer else checked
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
            if self._closed:
                return
            self._closed = True
        self.center.cancel_pending()
