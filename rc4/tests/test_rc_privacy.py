"""Synthetic, isolated privacy state tests; no live user home or service."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from li.assistance_history import HistoryStore
from li.assistance_receipts import ReceiptStore
from li.os_assistance_preferences import PreferencesStore
from li.os_assistance_service import AssistanceService
from li.os_controller import CommandCenter
from test_dialogue import Transport


class PrivacyState(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.state = self.home / 'state' / 'herizon'
        env = patch.dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.home / 'state'),
                         XDG_CONFIG_HOME=str(self.home / 'config'), XDG_RUNTIME_DIR=str(self.home / 'runtime'))
        env.start()
        self.addCleanup(env.stop)
        self.client = CommandCenter(state_dir=self.state, client=Transport())

    def fresh_client(self):
        return CommandCenter(state_dir=self.state, client=Transport())

    def test_inspection_before_first_status_keeps_opt_in_defaults(self):
        self.assertEqual(['main'], self.client.privacy_sessions())
        self.assertEqual([], self.client.privacy_inspect_receipts())
        prefs = self.fresh_client().preferences.load()
        self.assertFalse(prefs.retain_conversations)
        self.assertFalse(prefs.retain_receipts)

    def test_default_changed_choices_pause_and_restart(self):
        prefs = self.client.preferences.load()
        self.assertFalse(prefs.retain_conversations)
        self.assertFalse(prefs.retain_receipts)
        self.assertFalse(self.client.request('How does a water wheel turn?').get('error'))
        self.assertEqual(self.client.privacy_inspect_chat('main'), [])
        self.client.preferences.set_retention_choices(True, True)
        self.assertFalse(self.client.request('How does a bicycle wheel turn?').get('error'))
        saved = self.client.privacy_inspect_chat('main')
        self.assertEqual(saved[0]['text'], 'How does a bicycle wheel turn?')
        self.client.preferences.set_privacy_paused(True)
        paused = self.client.request('How does a windmill turn?')
        self.assertTrue(paused.get('error'))
        self.assertEqual(saved, self.client.privacy_inspect_chat('main'))
        self.client.preferences.set_privacy_paused(False)
        self.client.preferences.set_retention_choices(False, False)
        self.assertFalse(self.client.request('How does a fan turn?').get('error'))
        self.assertEqual(saved, self.client.privacy_inspect_chat('main'))
        restarted = self.fresh_client()
        self.assertFalse(restarted.preferences.load().retain_conversations)
        self.assertFalse(restarted.preferences.load().retain_receipts)
        self.assertEqual([], restarted.history())
        self.assertEqual(saved, restarted.privacy_inspect_chat('main'))

    def test_v1_v2_and_missing_preferences_preserve_upgrades(self):
        self.state.mkdir(parents=True, mode=0o700)
        pref = self.state / 'assistance-preferences.json'
        v1 = {'schema_version': 1, 'revision': 7, 'core_enabled': True,
              'chat_show': False, 'privacy_paused': False, 'root_ids': []}
        pref.write_text(json.dumps(v1), encoding='utf-8')
        pref.chmod(0o600)
        migrated = PreferencesStore(self.state).load()
        self.assertTrue(migrated.retain_conversations)
        self.assertTrue(migrated.retain_receipts)
        self.assertFalse(migrated.chat_show)
        self.assertEqual(json.loads(pref.read_text())['schema_version'], 2)
        PreferencesStore(self.state).set_retention_choices(False, True)
        persisted = PreferencesStore(self.state).load()
        self.assertFalse(persisted.retain_conversations)
        self.assertTrue(persisted.retain_receipts)
        pref.unlink()
        HistoryStore(self.state).append_exchange('Synthetic legacy question', 'Synthetic legacy answer')
        legacy = PreferencesStore(self.state).load()
        self.assertTrue(legacy.retain_conversations)
        self.assertTrue(legacy.retain_receipts)
        self.assertEqual('Synthetic legacy question', HistoryStore(self.state).load()[0]['text'])

    def test_delete_one_reviewed_chat_after_disabling_retention(self):
        self.client.preferences.set_retention_choices(True, False)
        self.client.request('Describe a bicycle wheel.')
        old = self.client.privacy_inspect_chat('main')
        draft_link = self.state / 'python-drafts.json'
        draft_link.write_text('synthetic-draft-link', encoding='utf-8')
        draft_link.chmod(0o600)
        self.client.request('/new')
        other = self.client.session_id
        self.client.request('Describe a water wheel.')
        other_rows = self.client.privacy_inspect_chat(other)
        self.client.preferences.set_retain_conversations(False)
        self.assertIn(other, self.client.privacy_sessions())
        self.assertEqual(old, self.client.privacy_inspect_chat('main'))
        self.assertTrue(self.client.privacy_delete_chat('main', old))
        restarted = self.fresh_client()
        self.assertEqual([], restarted.privacy_inspect_chat('main'))
        self.assertEqual(other_rows, restarted.privacy_inspect_chat(other))
        self.assertEqual('synthetic-draft-link', draft_link.read_text())

    def test_changed_chat_snapshot_and_busy_turn_do_not_delete(self):
        self.client.preferences.load()
        store = HistoryStore(self.state)
        store.append_exchange('First synthetic question', 'First synthetic answer')
        old = self.client.privacy_inspect_chat('main')
        store.append_exchange('Second synthetic question', 'Second synthetic answer')
        with self.assertRaises(ValueError):
            self.client.privacy_delete_chat('main', old)
        self.assertEqual(4, len(store.load()))
        with self.client._turn:
            with self.assertRaises(BlockingIOError):
                self.client.privacy_delete_chat('main', store.load())
        self.assertEqual(4, len(store.load()))

    def test_missing_chat_file_does_not_clear_working_memory(self):
        self.client.preferences.load()
        self.client._working.remember('Synthetic context question', 'Synthetic context answer')
        snapshot = self.client._snapshot = ['unchanged synthetic snapshot']
        with patch.object(self.client._working, 'reset', wraps=self.client._working.reset) as reset:
            self.assertFalse(self.client.privacy_delete_chat('main', []))
        reset.assert_not_called()
        self.assertIs(snapshot, self.client._snapshot)

    def test_action_receipts_pending_opt_out_and_restart(self):
        service = AssistanceService(self.home / 'runtime', self.state, model_factory=lambda: None)
        self.assertFalse(service._prefs.retain_receipts)
        def job(request):
            return SimpleNamespace(envelope=SimpleNamespace(request_id=request, payload={'proposal_id': request+'-p'}),
                                   effect_proposal_id=None)
        pending = job('pending')
        service._write_effect_receipt(pending)
        self.assertTrue(pending.receipt_retained)
        done = job('done')
        service._write_effect_receipt(done)
        service._write_effect_receipt(done, {'state': 'observed', 'receipt': {'state': 'observed'}})
        self.assertFalse(done.receipt_retained)
        uncertain = job('uncertain')
        uncertain_result = {'state':'uncertain', 'receipt':{'state':'uncertain'}}
        service._write_effect_receipt(uncertain)
        service._write_effect_receipt(uncertain, uncertain_result)
        service._write_effect_receipt(uncertain, uncertain_result)  # idempotent retry
        mismatch = job('mismatch')
        service._write_effect_receipt(mismatch)
        service._write_effect_receipt(mismatch, {'state':'observed', 'receipt':{'state':'failed'}})
        self.assertTrue(uncertain.receipt_retained)
        self.assertTrue(mismatch.receipt_retained)
        self.assertEqual({'pending.json', 'uncertain.json', 'mismatch.json'},
                         {row['name'] for row in self.fresh_client().privacy_inspect_receipts()})
        service.preferences.set_retain_receipts(True)
        service._apply_preferences()
        stored = job('stored')
        service._write_effect_receipt(stored)
        service._write_effect_receipt(stored, {'state': 'observed', 'receipt': {'state': 'observed'}})
        self.assertTrue(stored.receipt_retained)
        self.assertEqual({'pending.json', 'uncertain.json', 'mismatch.json', 'stored.json'},
                         {row['name'] for row in self.fresh_client().privacy_inspect_receipts()})

    def test_protected_receipts_survive_capacity_pruning_and_restart(self):
        from li import assistance_receipts as module
        self.client.preferences.load()
        with patch.object(module, '_MAX_RECORDS', 3):
            store = ReceiptStore(self.state)
            store.reserve('uncertain', 'u')
            store.account('uncertain', 'u', {'state':'uncertain', 'receipt':{'state':'uncertain'}}, retain=False)
            store.reserve('mismatch', 'm')
            store.account('mismatch', 'm', {'state':'failed', 'receipt':{'state':'observed'}}, retain=False)
            store.reserve('complete', 'c')
            store.account('complete', 'c', {'state':'observed', 'receipt':{'state':'observed'}}, retain=True)
            ReceiptStore(self.state).reserve('pending', 'p')
            self.assertEqual({'uncertain.json', 'mismatch.json', 'pending.json'},
                             {row['name'] for row in self.fresh_client().privacy_inspect_receipts()})
            with self.assertRaises(ValueError):
                ReceiptStore(self.state).reserve('overflow', 'o')

    def test_receipt_deletion_review_race_and_protected_outcomes(self):
        self.client.preferences.load()
        store = ReceiptStore(self.state)
        for key in ('observed', 'uncertain', 'pending', 'cancelled'):
            store.reserve(key, key+'-proposal')
        store.account('observed', 'observed-proposal',
                      {'state': 'observed', 'receipt': {'state': 'observed'}})
        store.account('uncertain', 'uncertain-proposal',
                      {'state': 'uncertain', 'receipt': {'state': 'uncertain'}})
        store.cancel_before_dispatch('cancelled', 'cancelled-proposal')
        old = self.client.privacy_inspect_receipts()
        store.reserve('new', 'new-proposal')
        with self.assertRaises(ValueError):
            self.client.privacy_delete_receipts(old)
        reviewed = self.client.privacy_inspect_receipts()
        result = self.client.privacy_delete_receipts(reviewed)
        self.assertEqual({'removed': 2, 'preserved': 3}, result)
        restarted = self.fresh_client()
        self.assertEqual({'pending.json', 'uncertain.json', 'new.json'},
                         {row['name'] for row in restarted.privacy_inspect_receipts()})

    def test_unrecognized_receipt_fails_closed(self):
        self.client.preferences.load()
        store = ReceiptStore(self.state)
        store.reserve('known', 'known-proposal')
        store.account('known', 'known-proposal', {'state': 'observed', 'receipt': {'state': 'observed'}})
        reviewed = self.client.privacy_inspect_receipts()
        bad = self.state / 'receipts' / 'unknown.json'
        bad.write_text('{}', encoding='utf-8')
        bad.chmod(0o600)
        with self.assertRaises(ValueError):
            self.client.privacy_delete_receipts(reviewed)
        self.assertTrue((self.state / 'receipts' / 'known.json').is_file())
        self.assertEqual('{}', bad.read_text())


if __name__ == '__main__':
    unittest.main()
