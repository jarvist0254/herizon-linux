from pathlib import Path

import pytest

from li.os_assistance_preferences import PreferencesStore
from li.os_controller import CommandCenter


class Client:
    def __init__(self):
        self.calls = []
        self.cancelled = []

    def request(self, operation, payload, context, **kwargs):
        self.calls.append((operation, payload, context))
        if operation == 'status':
            return {'state': 'complete', 'payload': {'core_enabled': True, 'privacy_paused': False, 'chat_show': True, 'root_ids': []}}
        return {'state': 'accepted', 'request_id': 'work-1'}

    def wait(self, request_id, **kwargs):
        return {'state': 'complete', 'payload': {'result': {'state': 'AVAILABLE', 'message': 'Ready', 'answer': 'Herizon local answer', 'actions': []}}}

    def cancel(self, request_id, **kwargs):
        self.cancelled.append(request_id)
        return {'state': 'complete', 'payload': {'cancel_acknowledged': True}}


def test_desktop_facade_cannot_construct_inference_or_grant_constructor_roots(tmp_path, monkeypatch):
    from li import os_local_models, os_runtime
    def forbidden(*args, **kwargs):
        raise AssertionError('A desktop client constructed an inference owner')
    monkeypatch.setattr(os_local_models.LocalControllerModel, '__init__', forbidden)
    monkeypatch.setattr(os_runtime.OfflineRuntime, '__init__', forbidden)
    client = Client()
    center = CommandCenter([tmp_path/'Documents'], tmp_path/'state', client=client)
    assert center.status()['ai_enabled'] is True
    assert center.request('tell me about this os')['answer'] == 'Herizon local answer'
    assert client.calls[-1] == ('explain', {'query': 'tell me about this os'}, {'client': 'bubble', 'root_ids': [], 'shell': 'none'})
    assert not hasattr(center, 'model')


def test_desktop_facade_defers_busy_preferences_until_status_call(tmp_path, monkeypatch):
    import li.os_controller as os_controller

    class BusyPreferences:
        def __init__(self, state_dir):
            self.state_dir = state_dir
            self.loads = 0

        def load(self):
            self.loads += 1
            raise TimeoutError('preference lock is busy')

    prefs = BusyPreferences(tmp_path / 'state')
    monkeypatch.setattr(os_controller, 'PreferencesStore', lambda state: prefs)
    center = os_controller.CommandCenter([], tmp_path / 'state', client=Client())
    assert prefs.loads == 0
    with pytest.raises(TimeoutError, match='lock is busy'):
        center.status()
    assert prefs.loads == 1


def test_history_reports_transient_read_failure_as_unavailable_not_empty(tmp_path, monkeypatch):
    center = CommandCenter([], tmp_path / 'state', client=Client())

    def busy_read():
        raise TimeoutError('history lock is busy')

    monkeypatch.setattr(center._history, 'load', busy_read)
    assert center.history() is None


def test_visibility_and_privacy_pause_are_independent_settings(tmp_path):
    client = Client()
    center = CommandCenter([], tmp_path/'state', client=client)
    center.set_chat_show(False)
    prefs = PreferencesStore(tmp_path/'state').load()
    assert prefs.chat_show is False and prefs.core_enabled is True and prefs.privacy_paused is False
    center.set_paused(True)
    prefs = PreferencesStore(tmp_path/'state').load()
    assert prefs.chat_show is False and prefs.core_enabled is True and prefs.privacy_paused is True
    center.close()
    assert PreferencesStore(tmp_path/'state').load() == prefs


def test_unavailable_service_keeps_saved_choices_and_returns_useful_status(tmp_path):
    class Missing(Client):
        def request(self, *args, **kwargs):
            raise FileNotFoundError('Socket missing')
    center = CommandCenter([], tmp_path/'state', client=Missing())
    before = PreferencesStore(tmp_path/'state').load()
    status = center.status()
    assert status['service_state'] == 'unavailable'
    assert status['core_enabled'] is True and status['chat_show'] is True
    assert status['ai_enabled'] is False
    assert PreferencesStore(tmp_path/'state').load() == before


def test_execute_uses_only_typed_confirm_and_returns_receipt(tmp_path):
    class ReceiptClient(Client):
        def wait(self, *args, **kwargs):
            return {'state': 'complete', 'payload': {'result': {'receipt': {'state': 'observed', 'after': {'window': 'Terminal'}}}}}
    client = ReceiptClient()
    center = CommandCenter([], tmp_path/'state', client=client)
    result = center.execute('proposal-1')
    assert client.calls[-1][0:2] == ('confirm', {'proposal_id': 'proposal-1'})
    assert result['state'] == 'observed' and result['receipt']['after']['window'] == 'Terminal'


def test_completed_chat_survives_close_hide_and_reopen(tmp_path):
    center=CommandCenter([],tmp_path/'state',client=Client())
    center.request('tell me about this os')
    center.set_chat_show(False)
    center.close()
    reopened=CommandCenter([],tmp_path/'state',client=Client())
    assert reopened.history()==[{'speaker':'You','text':'tell me about this os'},
                                {'speaker':'Herizon','text':'Herizon local answer'}]


def test_disabled_conversation_retention_skips_history_read_and_write_without_deleting_old_bytes(tmp_path):
    state = tmp_path / 'state'
    center = CommandCenter([], state, client=Client())
    center.request('first retained question')
    history_path = state / 'assistance-history.json'
    previous = history_path.read_bytes()
    center.set_retain_conversations(False)

    def forbidden_load():
        raise AssertionError('Disabled retention must not read stale persisted history')

    center._history.load = forbidden_load
    assert center.history() == []
    center.request('do not retain this question')
    assert history_path.read_bytes() == previous


def test_cancel_reviewed_preview_cancels_its_completed_request_not_an_effect(tmp_path):
    class PreviewClient(Client):
        def wait(self,*args,**kwargs):
            return {'state':'complete','payload':{'result':{'actions':[{'id':'proposal-1'}],'message':'Review'}}}
    client=PreviewClient()
    center=CommandCenter([],tmp_path/'state',client=client)
    center.request('open terminal')
    center.cancel_proposal('proposal-1')
    assert client.cancelled==['work-1']


@pytest.mark.parametrize('state,facing', [
    ('busy', 'Assistance is busy'),
    ('cancelled', 'Request cancelled'),
    ('unavailable', 'paused or unavailable'),
    ('refused', 'needs a supported installed action'),
])
def test_each_failure_state_gets_its_own_plain_language_feedback(tmp_path, state, facing):
    """The window never echoes an internal state code as the answer."""
    class Failing(Client):
        def wait(self, request_id, **kwargs):
            return {'state': state, 'error': {}}

    result = CommandCenter([], tmp_path / 'state', client=Failing()).request('open the terminal')

    assert result['state'] == state
    assert facing in result['message']
    assert result['actions'] == [] and result['citations'] == [] and result['heads'] == {}
    assert 'answer' not in result


def test_cancel_without_an_acknowledgement_is_reported_uncertain_not_done(tmp_path):
    class Deaf(Client):
        def wait(self, request_id, **kwargs):
            return {'state': 'complete', 'payload': {'result': {'actions': [{'id': 'proposal-1'}],
                                                                'message': 'Review'}}}

        def cancel(self, request_id, **kwargs):
            raise OSError('fixture acknowledgement lost')

    center = CommandCenter([], tmp_path / 'state', client=Deaf())
    center.request('open terminal')
    uncertain = center.cancel_pending()
    center.close()

    assert uncertain['state'] == 'uncertain'
    assert 'could not be acknowledged' in uncertain['message']

    plain = CommandCenter([], tmp_path / 'state' / 'plain', client=Client())
    plain.request('open terminal')
    acknowledged = plain.cancel_pending()
    plain.close()

    assert acknowledged['state'] == 'cancelled'
    assert 'receipts remain authoritative' in acknowledged['message']


def test_chat_visibility_choice_the_service_has_not_applied_is_reported_pending(tmp_path):
    """A saved-but-unapplied choice is never shown as already in effect."""
    center = CommandCenter([], tmp_path / 'state', client=Client())

    status = center.set_chat_show(False)

    assert status['settings_pending'] is True
    assert 'waiting' in status['message']
    assert status['chat_show'] is True
    assert PreferencesStore(tmp_path / 'state').load().chat_show is False
    center.close()


def test_showing_the_chat_never_re_enables_a_disabled_or_paused_core(tmp_path):
    class StoreBacked(Client):
        def __init__(self, store):
            self.store = store
            self.cancelled = []

        def request(self, operation, payload, context, **kwargs):
            if operation == 'status':
                prefs = self.store.load()
                return {'state': 'complete', 'payload': {
                    'core_enabled': prefs.core_enabled, 'privacy_paused': prefs.privacy_paused,
                    'chat_show': prefs.chat_show, 'root_ids': list(prefs.root_ids)}}
            return {'state': 'accepted', 'request_id': 'work-1'}

        def wait(self, request_id, **kwargs):
            return {'state': 'complete', 'payload': {'result': {'state': 'AVAILABLE', 'message': 'Ready',
                                                                'answer': '', 'actions': []}}}

    state = tmp_path / 'state'
    store = PreferencesStore(state)
    store.set_core_enabled(False)
    store.set_privacy_paused(True)
    center = CommandCenter([], state, client=StoreBacked(store))

    assert center.status()['ai_enabled'] is False
    resumed_view = center.set_chat_show(True)
    persisted = store.load()

    assert 'settings_pending' not in resumed_view
    assert (persisted.chat_show, persisted.core_enabled, persisted.privacy_paused) == (True, False, True)
    assert resumed_view['ai_enabled'] is False and resumed_view['core_enabled'] is False
    assert center.request('open terminal').get('answer', '') == ''
    assert (state / 'assistance-history.json').exists() is False
    center.close()
