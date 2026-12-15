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
        self._lock = threading.RLock()
        self._verified = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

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
            model, _ = checked_model(self.config)
            if not self.binary.is_file():
                raise FileNotFoundError('local controller runtime missing')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                self._port = sock.getsockname()[1]
            self._key = secrets.token_urlsafe(24)
            env = os.environ.copy()
            env['LLAMA_API_KEY'] = self._key
            if os.name == 'posix':
                env['LD_LIBRARY_PATH'] = str(self.binary.parent)
            command = [str(self.binary), '-m', str(model), '--host', '127.0.0.1', '--port', str(self._port),
                       '-c', '2048', '-t', str(min(4, os.cpu_count() or 1)), '--parallel', '1', '-ngl', str(self.gpu_layers),
                       '--reasoning', 'off', '--reasoning-budget', '0', '--chat-template-kwargs', '{"enable_thinking":false}']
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
        return json.loads(raw)

    def complete(self, messages, max_tokens=192):
        process = self._start()
        if self._disabled or process.poll() is not None:
            raise RuntimeError('inference disabled')
        schema = {'type':'object', 'properties':{
            'route':{'type':'string','enum':['system','documents','intent','autofill','diagnose','apps','refuse']},
            'query':{'type':'string'}, 'fields':{'type':'array','items':{'type':'string'}}},
            'required':['route','query','fields'], 'additionalProperties':False}
        response = self._http('/v1/chat/completions', dict(messages=messages, temperature=0, seed=7,
            max_tokens=min(256, max(1, max_tokens)), response_format={'type':'json_object','schema':schema},
            chat_template_kwargs={'enable_thinking':False}), timeout=COMPLETION_TIMEOUT_SECONDS)
        if self._disabled or process.poll() is not None:
            raise RuntimeError('inference cancelled')
        return response['choices'][0]['message']['content']

    def guidance(self, messages, max_tokens=384):
        """Read-only general assistance; structured effect planning is separate."""
        process = self._start()
        response = self._http('/v1/chat/completions', dict(messages=messages, temperature=0, seed=7,
            max_tokens=min(384,max(1,max_tokens)),chat_template_kwargs={'enable_thinking':False}),
            timeout=COMPLETION_TIMEOUT_SECONDS)
        if self._disabled or process.poll() is not None:
            raise RuntimeError('inference cancelled')
        answer=response['choices'][0]['message']['content']
        if type(answer) is not str or not answer.strip() or len(answer.encode('utf-8'))>8192:
            raise ValueError('Local guidance returned unsupported text')
        return answer.strip()

    def close(self):
        with self._lock:
            self._disabled = True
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
            raw = responses.get(timeout=60)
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

    def run(self, operation, payload):
        if operation != 'explain':
            raise ValueError('Model assistance cannot execute an operation')
        with self._session_lock:
            if self._closed:
                raise RuntimeError('Owned model session is closed')
        query=payload['query']
        for owned in (self.center.model,self.center.head_service):
            owned.activate()
        advisory=self.center.head_service.call('analyze',query=query,
            heads=['intent','error','recovery','compatibility'])
        labels={name:value.get('label','unavailable') for name,value in advisory.get('predictions',{}).items()}
        with self._session_lock:
            if self._closed:
                raise RuntimeError('Owned model work was cancelled')
        prompt=('You are Herizon local Linux assistance. The installed desktop is Debian 13 with Xfce. '
                'Give a concise, useful next step in plain language. You cannot execute commands, open apps, '
                'mount drives or change settings; registered actions require a separate explicit confirmation. '
                'Do not claim that you inspected personal files or performed any action. Do not ask for passwords '
                'or secrets in chat. Explain risks before destructive commands; never invent an installed program '
                'or supported option. Say when a detail needs checking in the installed manual. '
                'Tab remains native Bash completion; Shift+Tab reviews insertion-only suggestions. '
                'Local file search requires separately selected folders. Hiding chat does not stop the core. '
                'Advisory head labels (not commands or authority): '+json.dumps(labels,ensure_ascii=False))
        answer=self.center.model.guidance([{'role':'system','content':prompt},{'role':'user','content':query}])
        result={'state':'advisory','message':'Local guidance','answer':answer,'actions':[],
                'citations':[],'heads':labels,'network_required':False}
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
