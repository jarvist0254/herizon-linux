from li.os_assistance_preferences import PreferencesStore

def test_chat_visibility_pause_and_core_are_independent(tmp_path):
    store = PreferencesStore(tmp_path / 'state')
    defaults = store.load()
    assert (defaults.core_enabled, defaults.chat_show, defaults.privacy_paused) == (True, True, False)
    hidden = store.set_chat_show(False)
    assert (hidden.core_enabled, hidden.chat_show, hidden.privacy_paused, hidden.root_ids) == (True, False, False, ())
    paused = store.set_privacy_paused(True)
    assert (paused.core_enabled, paused.chat_show, paused.privacy_paused) == (True, False, True)
    legacy_off = store.set_core_enabled(False)
    assert (legacy_off.core_enabled, legacy_off.chat_show, legacy_off.privacy_paused) == (False, False, True)
    resumed_privacy = store.set_privacy_paused(False)
    assert (resumed_privacy.core_enabled, resumed_privacy.chat_show, resumed_privacy.privacy_paused) == (False, False, False)
    receipts_off = store.set_retain_receipts(False)
    assert receipts_off.retain_receipts is False and receipts_off.retain_conversations is True


def test_privacy_pause_then_resume_round_trips_only_its_own_field(tmp_path):
    """Pausing and resuming assistance is one reversible control over one field."""
    import json
    state = tmp_path / 'state'
    store = PreferencesStore(state)
    defaults = store.load()
    store.set_chat_show(False)
    store.set_retain_conversations(False)
    store.set_retain_receipts(False)
    store.set_root_ids(('docs-a', 'media-b'))
    path = state / 'assistance-preferences.json'
    before = json.loads(path.read_text())

    paused = store.set_privacy_paused(True)
    resumed = store.set_privacy_paused(False)
    after = json.loads(path.read_text())

    assert paused.privacy_paused is True and resumed.privacy_paused is False
    assert {key: value for key, value in after.items() if key != 'revision'} == \
           {key: value for key, value in before.items() if key != 'revision'}
    assert after['revision'] == before['revision'] + 2
    assert resumed.core_enabled is defaults.core_enabled is True
    assert resumed.chat_show is False and resumed.root_ids == ('docs-a', 'media-b')
    assert resumed.retain_conversations is False and resumed.retain_receipts is False
