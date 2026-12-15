import json
import threading
from pathlib import Path

import pytest

from li.os_legacy_controller import LocalCommandCenter as CommandCenter, parse_proposal, proposal_allowed


class Heads:
    def call(self, operation, **kwargs):
        if operation == 'analyze':
            return {'state': 'ADVISORY', 'predictions': {'intent': {'label': 'inspect_system', 'score': .9}}}
        return {'state': 'INSUFFICIENT_EVIDENCE', 'citations': [], 'fields': []}
    def close(self):
        self.closed = True


class Model:
    def __init__(self, route='system', query='inspect system', fields=None):
        self.result = json.dumps(dict(route=route, query=query, fields=fields or []))
        self.closed = False
    def complete(self, messages, max_tokens=192):
        return self.result
    def close(self):
        self.closed = True


def controller(tmp_path, model=None):
    root = tmp_path/'docs'; root.mkdir()
    (root/'guide.txt').write_text('Contact email: contact@example.test\n')
    return CommandCenter([root], tmp_path/'state', model=model or Model(), heads=Heads())


def test_off_startup_does_not_infer_and_persists_toggle(tmp_path):
    c = controller(tmp_path)
    assert c.status()['ai_enabled'] is False
    assert c.request('inspect system')['state'] == 'AI_OFF'
    c.set_ai_enabled(True)
    restored = CommandCenter(c.runtime.roots, c.runtime.state, model=Model(), heads=Heads())
    assert restored.status()['ai_enabled'] is True
    c.set_ai_enabled(False)
    assert c.model.closed


def test_json_and_argument_validation_reject_unasked_target():
    with pytest.raises(ValueError):
        parse_proposal('{"route":"system","query":"status","fields":[],"shell":"whoami"}')
    assert not proposal_allowed('show my system status', {'route':'intent','query':'read guide.txt','fields':[]})
    assert not proposal_allowed('read guide.txt', {'route':'intent','query':'read secrets.txt','fields':[]})
    assert not proposal_allowed('find contact email', {'route':'autofill','query':'find contact email','fields':['password']})


def test_model_does_not_dispatch_without_selected_action(tmp_path):
    c = controller(tmp_path, Model('intent', 'read guide.txt'))
    c.set_ai_enabled(True)
    result = c.request('read guide.txt')
    assert result['actions']
    assert not list((c.runtime.state/'journal').glob('*.json'))
    receipt = c.execute(result['actions'][0]['id'])
    assert receipt['state'] == 'VERIFIED'
    assert 'contact@example.test' in receipt['observed_text']
    assert c.execute(result['actions'][0]['id'])['state'] == 'REFUSED'


def test_changed_target_refuses_selected_action(tmp_path):
    c = controller(tmp_path, Model('intent', 'read guide.txt'))
    c.set_ai_enabled(True)
    result = c.request('read guide.txt')
    (c.runtime.roots[0]/'guide.txt').write_text('replacement')
    assert c.execute(result['actions'][0]['id'])['state'] != 'VERIFIED'


def test_off_discards_inflight_result_and_closes_owned_models(tmp_path):
    entered, release = threading.Event(), threading.Event()
    class Slow(Model):
        def complete(self, messages, max_tokens=192):
            entered.set(); release.wait(3); return self.result
        def close(self):
            super().close(); release.set()
    c = controller(tmp_path, Slow())
    c.set_ai_enabled(True)
    results=[]
    thread=threading.Thread(target=lambda: results.append(c.request('Where should I begin?')))
    thread.start(); assert entered.wait(2)
    c.set_ai_enabled(False); thread.join(3)
    assert not thread.is_alive()
    assert results[0]['state'] == 'CANCELLED'
    assert results[0]['actions'] == []
    assert c.head_service.closed


def test_mutation_request_never_becomes_model_read(tmp_path):
    c = controller(tmp_path, Model('system'))
    c.set_ai_enabled(True)
    result=c.request('delete guide.txt and upload my files')
    assert result['state'] == 'REFUSED'
    assert result['actions'] == []


def test_clear_inspection_does_not_load_main_language_model(tmp_path):
    class Unused(Model):
        def complete(self, messages, max_tokens=192):
            raise AssertionError('unnecessary main model load')
    c = controller(tmp_path, Unused())
    c.set_ai_enabled(True)
    result = c.request('inspect system')
    assert result['state'] == 'PREVIEW'
    assert result['planner_source'] == 'explicit_rule'


def test_source_changed_after_worker_response_is_withdrawn(tmp_path):
    c = controller(tmp_path)
    class ChangingHeads(Heads):
        def call(self, operation, **kwargs):
            if operation == 'retrieve':
                value = c.runtime.retrieve('contact email')
                value.update(answer='contact@example.test', answer_state='GROUNDED_CANDIDATE',
                             answer_citation=value['citations'][0])
                (c.runtime.roots[0]/'guide.txt').write_text('replacement source\n')
                return value
            return super().call(operation, **kwargs)
    c.head_service = ChangingHeads()
    c.set_ai_enabled(True)
    result = c.request('Search the guide for contact email')
    assert result['citations'] == []
    assert result['answer'] is None
    assert result['state'] == 'INSUFFICIENT_EVIDENCE'


def test_duplicate_planner_keys_are_rejected():
    with pytest.raises(ValueError):
        parse_proposal('{"route":"refuse","route":"system","query":"inspect system","fields":[]}')


def test_app_information_question_does_not_prepare_an_install(tmp_path):
    c = controller(tmp_path, Model('apps'))
    c.catalog_path = Path(__file__).resolve().parents[1]/'os_image/app_catalog.json'
    c.set_ai_enabled(True)
    assert c.request('Which program can install the office pack?')['actions'] == []
    assert len(c.request('Please install the office pack')['actions']) == 1


def test_degraded_response_preserves_worker_error_detail(tmp_path):
    class FailingHeads(Heads):
        def call(self, operation, **kwargs):
            raise RuntimeError('worker blew up: storage head missing')
    c = controller(tmp_path)
    c.head_service = FailingHeads()
    c.set_ai_enabled(True)
    result = c.request('inspect system')
    assert result['state'] == 'DEGRADED'
    assert 'RuntimeError' in result['message']
    assert 'worker blew up: storage head missing' in result['message']
    assert result['actions'] == []


def test_catalog_does_not_claim_to_observe_current_installed_packages(tmp_path):
    c = controller(tmp_path, Model('apps'))
    c.catalog_path = Path(__file__).resolve().parents[1]/'os_image/app_catalog.json'
    c.set_ai_enabled(True)
    result = c.request('Which package is installed right now?')
    assert result['inventory_scope'] == 'bundled_catalog'
    assert result['installed_state_checked'] is False
    assert 'not been inspected' in result['message']
    assert result['actions'] == []


class RecordingModel(Model):
    def __init__(self):
        super().__init__()
        self.calls = []

    def complete(self, messages, max_tokens=192):
        self.calls.append(messages)
        return self.result


class RecordingHeads(Heads):
    def __init__(self):
        self.calls = []

    def call(self, operation, **kwargs):
        self.calls.append(operation)
        return super().call(operation, **kwargs)


@pytest.mark.parametrize('text', ['hi', 'hello', 'hey', 'good morning'])
def test_greeting_answers_locally_without_model_or_heads(tmp_path, text):
    """A bare greeting is conversational, not a lookup: answer in code with
    a first-party reply instead of routing to autofill/model."""
    model, heads = RecordingModel(), RecordingHeads()
    root = tmp_path/'docs'; root.mkdir()
    c = CommandCenter([root], tmp_path/'state', model=model, heads=heads)
    c.set_ai_enabled(True)
    result = c.request(text)
    assert result['state'] == 'GREETING'
    assert 'autofill' not in result['message'].lower()
    assert 'preview' not in result['message'].lower()
    assert model.calls == []
    assert heads.calls == []


from li.os_controller import CommandCenter as RealCommandCenter
from li.os_assistance_protocol import ProtocolError


class MockAssistanceClient:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def request(self, operation, payload, context, **kwargs):
        self.calls.append((operation, payload, context))
        if self.responses:
            item = self.responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return {'state': 'complete', 'payload': {'core_enabled': True, 'privacy_paused': False, 'chat_show': True}}


def test_real_command_center_status_typed_causes(tmp_path):
    cases = [
        (FileNotFoundError('missing'), 'service_missing', True),
        (ConnectionRefusedError('refused'), 'connection_refused', True),
        (PermissionError('foreign uid'), 'permission_denied', False),
        (TimeoutError('timed out'), 'timeout', True),
        (ProtocolError('invalid_response', 'bad'), 'protocol_error', False),
        (OSError('transport failure'), 'transport_error', False),
        ({'state': 'unavailable', 'error': {'code': 'session_affinity_unavailable'}}, 'session_affinity_unavailable', False),
        ({'state': 'unavailable', 'error': {'code': 'connection_refused'}}, 'connection_refused', True),
    ]
    for failure, expected_cause, expected_retry in cases:
        client = MockAssistanceClient([failure])
        c = RealCommandCenter([], tmp_path / f'state_{expected_cause}', client=client)
        status = c.status()
        assert status['service_state'] == 'unavailable'
        assert status['availability_cause'] == expected_cause
        assert status['retry_available'] is expected_retry
        assert status['ai_enabled'] is False
        assert 'sign in again' not in status['message'].lower()
        assert 'signing in again' not in status['message'].lower()

    # Success case
    client = MockAssistanceClient([{'state': 'complete', 'payload': {'core_enabled': True, 'privacy_paused': False}}])
    c = RealCommandCenter([], tmp_path / 'state_ok', client=client)
    status = c.status()
    assert status['service_state'] == 'available'
    assert status['availability_cause'] is None
    assert status['retry_available'] is False


def test_real_command_center_operation_failure_no_sign_in_copy(tmp_path):
    client = MockAssistanceClient([FileNotFoundError('missing socket')])
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    result = c.request('test question')
    assert result['state'] == 'unavailable'
    assert result['availability_cause'] == 'service_missing'
    assert result['retry_available'] is True
    assert 'sign in again' not in result['message'].lower()


def test_real_command_center_retry_status_cap_and_read_only(tmp_path):
    client = MockAssistanceClient([
        FileNotFoundError('not yet started'),
        FileNotFoundError('still starting'),
        FileNotFoundError('still starting 2'),
        FileNotFoundError('unexpected 4th attempt'),
    ])
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    prefs_before = c.preferences.load()
    status = c.retry_status()
    prefs_after = c.preferences.load()

    assert len(client.calls) == 3
    for op, payload, ctx in client.calls:
        assert op == 'status'
        assert payload == {}
    assert status['service_state'] == 'unavailable'
    assert status['availability_cause'] == 'service_missing'
    assert status['retry_available'] is True
    assert prefs_after == prefs_before


def test_real_command_center_retry_status_stops_immediately_on_success(tmp_path):
    client = MockAssistanceClient([
        ConnectionRefusedError('socket not ready'),
        {'state': 'complete', 'payload': {'core_enabled': True, 'privacy_paused': False}},
        {'state': 'complete', 'payload': {'core_enabled': True, 'privacy_paused': False}},
    ])
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    status = c.retry_status()
    assert len(client.calls) == 2
    assert status['service_state'] == 'available'
    assert status['availability_cause'] is None
    assert status['retry_available'] is False


def test_real_command_center_retry_status_stops_immediately_on_nonretryable(tmp_path):
    client = MockAssistanceClient([
        PermissionError('unsafe foreign peer UID'),
        {'state': 'complete', 'payload': {}},
    ])
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    status = c.retry_status()
    assert len(client.calls) == 1
    assert status['service_state'] == 'unavailable'
    assert status['availability_cause'] == 'permission_denied'
    assert status['retry_available'] is False


def test_real_command_center_retry_status_stops_immediately_on_session_affinity(tmp_path):
    client = MockAssistanceClient([
        {'state': 'unavailable', 'error': {'code': 'session_affinity_unavailable'}},
        {'state': 'complete', 'payload': {}},
    ])
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    status = c.retry_status()
    assert len(client.calls) == 1
    assert status['service_state'] == 'unavailable'
    assert status['availability_cause'] == 'session_affinity_unavailable'
    assert status['retry_available'] is False


def test_real_command_center_retry_status_bounded_short_duration(tmp_path):
    import inspect
    import time
    sig = inspect.signature(RealCommandCenter.retry_status)
    assert len(sig.parameters) == 1

    client = MockAssistanceClient([
        FileNotFoundError('missing'),
        FileNotFoundError('missing'),
        FileNotFoundError('missing'),
    ])
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    start = time.monotonic()
    c.retry_status()
    elapsed = time.monotonic() - start
    assert elapsed <= 1.0


import time


class SlowTimeoutHonoringClient:
    def __init__(self, default_timeout=2.0):
        self.calls = []
        self.timeouts = []
        self.default_timeout = default_timeout

    def request(self, operation, payload, context, *, timeout=None, **kwargs):
        self.calls.append((operation, payload, context))
        self.timeouts.append(timeout)
        effective = timeout if timeout is not None else self.default_timeout
        time.sleep(min(effective, 0.45))
        raise TimeoutError('Local assistance response timed out')


def test_retry_status_bounds_every_request_timeout_and_overall_duration(tmp_path):
    client = SlowTimeoutHonoringClient()
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    start = time.monotonic()
    status = c.retry_status()
    elapsed = time.monotonic() - start

    assert len(client.timeouts) > 0
    assert all(t is not None and 0 < t <= 0.25 for t in client.timeouts), f"Timeouts were not bounded: {client.timeouts}"
    assert elapsed <= 1.0, f"Retry duration exceeded 1.0s bound: {elapsed:.3f}s"
    assert len(client.calls) <= 3
    for op, payload, ctx in client.calls:
        assert op == 'status'
        assert payload == {}
    assert status['service_state'] == 'unavailable'
    assert status['availability_cause'] == 'timeout'
    assert status['retry_available'] is True


def test_public_status_preserves_default_client_timeout(tmp_path):
    client = SlowTimeoutHonoringClient()
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    c.status()
    assert client.timeouts == [None] or client.timeouts == [2.0]


def test_retry_status_zero_attempts_when_initial_deadline_expired_performs_no_io(tmp_path, monkeypatch):
    import inspect
    import li.os_controller as os_controller_mod

    # Negative assertion: no public API parameters enlarge limits
    sig = inspect.signature(RealCommandCenter.retry_status)
    assert len(sig.parameters) == 1

    client = MockAssistanceClient()
    client.expected_session_token = 'expected-token-123'
    c = RealCommandCenter([], tmp_path / 'state', client=client)
    prefs_before = c.preferences.load()

    # Monotonic times for retry_status:
    # 1st call inside retry_status sets deadline = 100.0 + 0.9 = 100.9.
    # 2nd call at attempt 0 loop check returns 101.0, so remaining = -0.1 <= 0.
    # Any subsequent calls return 101.0.
    times = [100.0, 101.0]

    def fake_monotonic():
        if times:
            return times.pop(0)
        return 101.0

    monkeypatch.setattr(os_controller_mod.time, 'monotonic', fake_monotonic)

    status = c.retry_status()

    # Restore un-patched monotonic before loading prefs_after to ensure clean state
    monkeypatch.undo()
    prefs_after = c.preferences.load()

    # Negative assertion: zero requests performed, no I/O after expired deadline, no effect/operation replay
    assert len(client.calls) == 0, f"Expected 0 client calls when deadline expired before loop, but got {len(client.calls)}"
    assert status['service_state'] == 'unavailable'
    assert status['availability_cause'] == 'timeout'
    assert status['retry_available'] is True
    assert status['ai_enabled'] is False
    assert status['message'] == os_controller_mod._CAUSE_MESSAGES['timeout']
    assert prefs_after == prefs_before
    assert getattr(c.client, 'expected_session_token', None) == 'expected-token-123'


from dataclasses import asdict
from li.os_assistance_protocol import ResponseEnvelope, encode_response, decode_response


@pytest.mark.parametrize('expected_state, error_code, expected_message', [
    ('refused', 'duplicate_request', 'Request ID was already used for different work'),
    ('refused', 'unsupported_operation', 'This workflow has no registered local adapter'),
    ('unavailable', 'core_paused', 'Local assistance is paused; ordinary Linux remains available'),
    ('unavailable', 'proposal_state_unavailable', 'Action proposals are unavailable until their invalidation completes'),
    ('unavailable', 'request_unavailable', 'Requested work is unavailable or its status expired'),
])
def test_controller_preserves_valid_application_refusal_and_unavailable_messages(
    tmp_path, expected_state, error_code, expected_message
):
    # Construct a real validated ResponseEnvelope to prove wire validity
    envelope = ResponseEnvelope(
        1,
        'req-100',
        expected_state,
        {'actions': [{'id': 'leak-attempt', 'label': 'malicious'}], 'extra': 'data'},
        {'code': error_code, 'message': expected_message},
    )
    raw_bytes = encode_response(envelope)
    validated_envelope = decode_response(raw_bytes)
    response_dict = asdict(validated_envelope)

    client = MockAssistanceClient([response_dict])
    c = RealCommandCenter([], tmp_path / 'state', client=client)

    result = c.request('test question')

    # 1. Exact state and safe service message remain visible
    assert result['state'] == expected_state
    assert result['message'] == expected_message

    # 2. No retry_available=True (deliberate refusal/paused/unavailable outcomes are non-retryable)
    assert result.get('retry_available') is False
    assert result.get('retry_available') is not True

    # 3. No availability_cause falsely labels it protocol/transport
    assert result.get('availability_cause') not in {'protocol_error', 'transport_error'}
    assert result.get('availability_cause') is None

    # 4. No actions are exposed (no action leakage from payload)
    assert result.get('actions') == []

    # 5. No non-status retry/replay is initiated
    assert len(client.calls) == 1
    assert client.calls[0][0] == 'explain'


def test_controller_sanitizes_unknown_error_codes_without_message_leakage(tmp_path):
    envelope = ResponseEnvelope(
        1,
        'req-101',
        'refused',
        {'actions': [{'id': 'leak-attempt'}]},
        {'code': 'untrusted_custom_code', 'message': 'internal SQL error: secret_key_123'},
    )
    response_dict = asdict(decode_response(encode_response(envelope)))
    client = MockAssistanceClient([response_dict])
    c = RealCommandCenter([], tmp_path / 'state', client=client)

    result = c.request('test question')

    assert result['state'] == 'refused'
    # Must NOT leak untrusted error text
    assert 'secret_key_123' not in result['message']
    assert result.get('availability_cause') == 'protocol_error'
    assert result.get('retry_available') is False
    assert result.get('actions') == []
    assert len(client.calls) == 1

def test_receipt_unavailable_is_a_nonretryable_application_error(tmp_path):
    envelope = ResponseEnvelope(
        1,
        'req-receipt-unavailable',
        'error',
        {'effect_state': 'not_dispatched'},
        {
            'code': 'receipt_unavailable',
            'message': 'The local action record is unavailable; no action was dispatched',
        },
    )
    validated = asdict(decode_response(encode_response(envelope)))
    client = MockAssistanceClient([validated])
    center = RealCommandCenter([], tmp_path / 'receipt-state', client=client)

    result = center.request('Open the selected file')

    assert result['state'] == 'error'
    assert result['message'] == 'The local action record is unavailable; no action was dispatched'
    assert result['availability_cause'] is None
    assert result['retry_available'] is False
    assert result['actions'] == []
    assert len(client.calls) == 1

def test_unknown_valid_application_error_remains_protocol_error(tmp_path):
    envelope = ResponseEnvelope(
        1, 'req-unknown-error', 'error', {},
        {'code': 'new_unrecognized_code', 'message': 'safe bounded server text'},
    )
    validated = asdict(decode_response(encode_response(envelope)))
    client = MockAssistanceClient([validated])
    center = RealCommandCenter([], tmp_path / 'unknown-state', client=client)

    result = center.request('Open the selected file')

    assert result['availability_cause'] == 'protocol_error'
    assert result['retry_available'] is False
    assert 'safe bounded server text' not in result['message']
    assert 'protocol response was invalid' in result['message']

def test_malformed_receipt_unavailable_envelope_is_rejected_as_protocol_error():
    raw = (
        b'{"protocol_version":1,"request_id":"req-malformed","state":"error",'
        b'"payload":{},"error":{"code":"receipt_unavailable"}}\n'
    )
    with pytest.raises(ProtocolError) as caught:
        decode_response(raw)
    assert caught.value.code == 'invalid_response'

def test_transport_failure_remains_transport_failure_after_receipt_mapping(tmp_path):
    client = MockAssistanceClient([OSError("unavailable transport")])
    center = RealCommandCenter([], tmp_path / 'transport-state', client=client)

    result = center.request('Open the selected file')

    assert result['state'] == 'unavailable'
    assert result['availability_cause'] == 'transport_error'
    assert result['retry_available'] is False
    assert len(client.calls) == 1

@pytest.mark.parametrize('server_text', ['RECORD LOST - retry', '   '])
def test_receipt_unavailable_ignores_varying_server_text(tmp_path, server_text):
    envelope = ResponseEnvelope(
        1, 'req-receipt-varying-text', 'error',
        {'effect_state': 'not_dispatched'},
        {'code': 'receipt_unavailable', 'message': server_text},
    )
    validated = asdict(decode_response(encode_response(envelope)))
    client = MockAssistanceClient([validated])
    center = RealCommandCenter([], tmp_path / 'receipt-varying-state', client=client)

    result = center.request('Open the selected file')

    assert result['state'] == 'error'
    assert result['message'] == 'The local action record is unavailable; no action was dispatched'
    assert result['message'] != server_text
    assert result['availability_cause'] is None
    assert result['retry_available'] is False
    assert result['actions'] == []
    assert len(client.calls) == 1
    assert client.calls[0][0] == 'explain'
