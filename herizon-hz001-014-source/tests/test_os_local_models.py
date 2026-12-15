import hashlib
import json

import pytest

from li.os_local_models import HeadService, LocalControllerModel, checked_model
from li.os_runtime import OfflineRuntime


def test_controller_asset_rejects_escape_and_hash_mismatch(tmp_path):
    outside=tmp_path/'outside.gguf'; outside.write_bytes(b'GGUF test')
    root=tmp_path/'assets'; root.mkdir()
    manifest=root/'controller.json'
    manifest.write_text(json.dumps({'file':'../outside.gguf','sha256':hashlib.sha256(outside.read_bytes()).hexdigest()}))
    with pytest.raises(ValueError): checked_model(manifest)
    (root/'model.gguf').write_bytes(b'GGUF test')
    manifest.write_text(json.dumps({'file':'model.gguf','sha256':'0'*64}))
    with pytest.raises(ValueError): checked_model(manifest)


def test_absent_main_model_is_lazy(tmp_path):
    model=LocalControllerModel(tmp_path/'absent.json')
    assert model.process is None
    model.close()
    with pytest.raises(RuntimeError): model.complete([])


def test_head_service_closes_only_its_owned_child(tmp_path):
    root=tmp_path/'docs'; root.mkdir()
    runtime=OfflineRuntime([root],tmp_path/'state')
    service=HeadService(runtime,tmp_path/'absent.json')
    service.activate()
    response=service.call('analyze',query='inspect system',heads=['intent'])
    assert response['state'] == 'DEGRADED'
    process=service.process
    assert process.poll() is None
    service.close()
    assert process.poll() is not None
    assert service.process is None


def test_head_worker_can_analyze_without_granting_any_document_root(tmp_path):
    runtime = OfflineRuntime([], tmp_path / 'state')
    service = HeadService(runtime, tmp_path / 'absent.json')
    service.activate()
    try:
        response = service.call('analyze', query='How do I connect to WiFi?', heads=['intent'])
        assert response['state'] == 'DEGRADED'
        assert runtime.roots == ()
        assert service.process.poll() is None
    finally:
        service.close()


def test_head_worker_starts_without_ambient_pythonpath_or_cwd(tmp_path, monkeypatch):
    """Guest launchers (systemd acceptance) run with an alien CWD and no
    PYTHONPATH; `python -m` then cannot find li and the worker dies silent
    (EOF -> 'head response unavailable'). The service must carry its own path."""
    from li import os_local_models
    real_popen = os_local_models._popen

    def alien_popen(command, **kwargs):
        kwargs['cwd'] = str(tmp_path)  # no `li` package here: guest-like CWD
        return real_popen(command, **kwargs)

    monkeypatch.setattr(os_local_models, '_popen', alien_popen)
    monkeypatch.delenv('PYTHONPATH', raising=False)
    root = tmp_path/'docs'; root.mkdir()
    service = HeadService(OfflineRuntime([root], tmp_path/'state'), tmp_path/'absent.json')
    service.activate()
    try:
        response = service.call('analyze', query='inspect system', heads=['intent'])
    finally:
        service.close()
    assert response['state'] == 'DEGRADED'


def test_timed_out_head_worker_is_stopped_before_next_request(tmp_path, monkeypatch):
    import io
    import queue
    from li import os_local_models
    root=tmp_path/'docs'; root.mkdir()
    service=HeadService(OfflineRuntime([root],tmp_path/'state'),tmp_path/'absent.json')
    class Worker:
        stdin = io.StringIO()
        stopped = False
    process = Worker()
    class TimedOut:
        def get(self, **kwargs):
            raise queue.Empty()
    service.process = process
    monkeypatch.setattr(service, '_start', lambda: (process, TimedOut()))
    monkeypatch.setattr(os_local_models, '_terminate', lambda p: setattr(p, 'stopped', True))
    with pytest.raises(RuntimeError):
        service.call('analyze', query='first request')
    assert process.stopped
    assert service.process is None


def test_wrong_head_request_id_cannot_be_released_as_current_result(tmp_path, monkeypatch):
    import io
    import queue
    from li import os_local_models
    root=tmp_path/'docs'; root.mkdir()
    service=HeadService(OfflineRuntime([root],tmp_path/'state'),tmp_path/'absent.json')
    class Worker:
        stdin = io.StringIO()
        stopped = False
    process = Worker()
    response = queue.Queue()
    response.put(json.dumps({'request_id':'previous-request', 'result':{'state':'ADVISORY'}}))
    service.process = process
    service.activate()
    monkeypatch.setattr(service, '_start', lambda: (process, response))
    monkeypatch.setattr(os_local_models, '_terminate', lambda p: setattr(p, 'stopped', True))
    with pytest.raises(RuntimeError):
        service.call('analyze', query='second request')
    assert process.stopped


def test_completion_http_timeout_is_honored():
    """The inference HTTP budget must reach the socket: a slow local server
    trips a short timeout and answers a generous one."""
    import threading
    import time
    import urllib.request
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from li import os_local_models

    class Slow(BaseHTTPRequestHandler):
        def do_POST(self):
            time.sleep(0.5)
            try:
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Slow)
    threading.Thread(target=server.serve_forever,
                     kwargs={'poll_interval': 0.05}, daemon=True).start()
    try:
        model = os_local_models.LocalControllerModel.__new__(
            os_local_models.LocalControllerModel)
        model._port = server.server_port
        model._key = 'test'
        model._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
        with pytest.raises(TimeoutError):
            model._http('/v1/chat/completions', {'x': 1}, timeout=0.1)
        assert model._http('/v1/chat/completions', {'x': 1}, timeout=5) == {}
    finally:
        server.shutdown()
        server.server_close()


def test_default_completion_budget_covers_cold_guest_inference():
    """Cold in-guest first inference measured ~30 s warm and more cold; the
    default chat completion budget must clear that with margin."""
    from li import os_local_models
    assert os_local_models.COMPLETION_TIMEOUT_SECONDS >= 90


def test_owned_session_preserves_legacy_choice_and_never_exposes_untyped_execution(tmp_path):
    from li.os_local_models import OwnedAssistanceModelSession
    from li.os_assistance_preferences import PreferencesStore
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    legacy = state / 'desktop-settings.json'
    legacy.write_bytes(b'{"ai_enabled":false}')
    legacy.chmod(0o600)
    session = OwnedAssistanceModelSession(state)
    try:
        assert session.center.status()['ai_enabled'] is True  # Admission is owned by service preferences.
        assert PreferencesStore(state).load().core_enabled is False
        assert legacy.read_bytes() == b'{"ai_enabled":false}'
        with pytest.raises(ValueError):
            session.run('confirm', {'command':'touch forbidden'})
        assert session.center.model.process is None
        assert session.center.head_service.process is None
    finally:
        session.close()


def test_owned_session_answers_workflows_without_legacy_console_routing_or_actions(tmp_path):
    from li.os_local_models import OwnedAssistanceModelSession
    session=OwnedAssistanceModelSession(tmp_path/'state')
    messages=[]
    class Model:
        def activate(self): pass
        def guidance(self, value):
            messages.extend(value)
            return 'Open the network menu, choose your Wi-Fi network, then enter its password.'
    class Heads:
        def activate(self): pass
        def call(self, operation, **kwargs):
            assert operation=='analyze'
            return {'predictions':{'intent':{'label':'network-help'}}}
    session.center.model=Model()
    session.center.head_service=Heads()
    session.center.request=lambda *_:pytest.fail('General assistance entered the old console route')
    result=session.run('explain',{'query':'How do I connect to Wi-Fi?'})
    assert 'network menu' in result['answer'] and result['actions']==[]
    assert result['heads']=={'intent':'network-help'}
    assert 'How do I connect to Wi-Fi?'==messages[-1]['content']
    assert 'cannot execute' in messages[0]['content']


def test_production_controller_exposes_bounded_plain_guidance_without_effect_plan(monkeypatch):
    from li.os_local_models import LocalControllerModel
    from types import SimpleNamespace
    model = LocalControllerModel()
    model.activate()
    process = SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(model, '_start', lambda: process)
    calls = []
    def http(path, data, timeout):
        calls.append((path, data, timeout))
        return {'choices': [{'message': {'content': '  Check the network menu first.  '}}]}
    monkeypatch.setattr(model, '_http', http)
    answer = model.guidance([{'role': 'user', 'content': 'How do I connect?'}], max_tokens=9999)
    assert answer == 'Check the network menu first.'
    assert calls[0][0] == '/v1/chat/completions'
    assert calls[0][1]['max_tokens'] == 384
    assert 'response_format' not in calls[0][1]
    assert calls[0][1]['chat_template_kwargs'] == {'enable_thinking': False}
