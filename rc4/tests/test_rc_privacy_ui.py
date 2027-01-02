"""Offscreen controls use synthetic state and never connect to a live service."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

try:
    from PySide6.QtCore import QPoint, QRect, QTimer
    from PySide6.QtWidgets import QApplication, QCheckBox, QDialogButtonBox, QMessageBox, QPushButton, QScrollArea
    from li import onboarding_ui
    from li.onboarding_ui import OnboardingWindow
    from li.os_assistance_preferences import PreferencesStore
    from li.rc_privacy_ui import PrivacyRecordsDialog
    from li.desktop_bubble import DesktopBubble
except ImportError:
    QApplication = None


class FakeController:
    def __init__(self, preferences):
        self.preferences = preferences
        self.session_id = 'main'
        self.chats = {'main': [{'speaker': 'user', 'text': 'synthetic question'},
                               {'speaker': 'assistant', 'text': 'synthetic answer'}]}
        self.receipts = [{'name': 'sample.json', 'record': {'state': 'accounted'}, 'removable': True},
                         {'name': 'pending.json', 'record': {'state': 'pending'}, 'removable': False}]
    def status(self):
        p = self.preferences.load()
        return {'core_enabled': p.core_enabled, 'privacy_paused': p.privacy_paused,
                'chat_show': p.chat_show, 'retain_conversations': p.retain_conversations,
                'retain_receipts': p.retain_receipts, 'service_state': 'available'}
    recover_status = status
    def history(self):
        return []
    def set_chat_show(self, value):
        self.preferences.set_chat_show(value)
        return self.status()
    def set_paused(self, value):
        self.preferences.set_privacy_paused(value)
        return self.status()
    def set_ai_enabled(self, value):
        self.preferences.set_core_enabled(value)
        return self.status()
    def set_retention_choices(self, conversations, action_records):
        return self.preferences.set_retention_choices(conversations, action_records)
    def cancel_pending(self):
        return {'state':'cancelled'}
    def privacy_sessions(self):
        return list(self.chats)
    def privacy_inspect_chat(self, key):
        return list(self.chats[key])
    def privacy_delete_chat(self, key, snapshot):
        if self.chats[key] != snapshot:
            raise ValueError('changed')
        self.chats[key] = []
        return True
    def privacy_inspect_receipts(self):
        return list(self.receipts)
    def privacy_delete_receipts(self, snapshot):
        if snapshot != self.receipts:
            raise ValueError('changed')
        self.receipts = [r for r in self.receipts if not r['removable']]
        return {'removed': 1, 'preserved': len(self.receipts)}
    def close(self):
        pass


@unittest.skipIf(QApplication is None, 'PySide6 is not installed')
class PrivacyUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        environment = patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home),
                                 XDG_CONFIG_HOME=str(home / 'config'),
                                 XDG_STATE_HOME=str(home / 'xdg-state'),
                                 XDG_RUNTIME_DIR=str(home / 'runtime'))
        environment.start()
        self.addCleanup(environment.stop)
        self.state = home / 'state'
        self.prefs = PreferencesStore(self.state)

    def pump_until(self, predicate, seconds=2):
        import time
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            threading.Event().wait(.005)
        self.app.processEvents()
        self.assertTrue(predicate())

    def apply_settings(self, view, *, conversations=None, receipts=None):
        def choose():
            dialog = self.app.activeModalWidget()
            if conversations is not None:
                dialog.findChild(QCheckBox, 'retainConversations').setChecked(conversations)
            if receipts is not None:
                dialog.findChild(QCheckBox, 'retainReceipts').setChecked(receipts)
            buttons = dialog.findChild(QDialogButtonBox)
            buttons.button(QDialogButtonBox.StandardButton.Apply).click()
        QTimer.singleShot(0, choose)
        view._open_privacy_settings()

    def test_onboarding_disclosure_choices_survive_reopen(self):
        view = OnboardingWindow(lambda _request: {}, 'fixture', preferences=self.prefs)
        self.assertFalse(view.retain_conversations.isChecked())
        self.assertFalse(view.retain_receipts.isChecked())
        self.assertIn('does not', view.findChild(type(view.status), 'privacyDisclosure').text())
        view.retain_conversations.setChecked(True)
        view.retain_receipts.setChecked(True)
        other = OnboardingWindow(lambda _request: {}, 'fixture', preferences=PreferencesStore(self.state))
        self.assertTrue(other.retain_conversations.isChecked())
        self.assertTrue(other.retain_receipts.isChecked())
        view.close()
        other.close()

    def test_onboarding_retention_choices_visible_in_first_view(self):
        view = OnboardingWindow(lambda _request: {}, 'fixture', preferences=self.prefs)
        view.resize(680, 556)
        view.show()
        self.app.processEvents()
        viewport = view.setup_scroll.viewport()
        for control in (view.retain_conversations, view.retain_receipts):
            location = control.mapTo(viewport, QPoint(0, 0))
            # The checkbox stretches across the scrollable sheet; its visible
            # indicator and complete label must fit in the first viewport.
            self.assertTrue(viewport.rect().contains(QRect(location, control.sizeHint())), control.text())
        self.assertEqual(0, view.setup_scroll.horizontalScrollBar().maximum())
        view.resize(510, 556)
        self.app.processEvents()
        self.assertEqual(0, view.setup_scroll.horizontalScrollBar().maximum())
        self.assertIn('passwordless', view.findChild(type(view.status), 'installPasswordDisclosure').text())
        view.close()

    def test_onboarding_keeps_password_by_default_and_confirms_effects(self):
        requests = []
        def submit(request):
            requests.append(dict(request))
            return {'state': 'PASS'}
        view = OnboardingWindow(submit, 'fixture', preferences=self.prefs)
        self.assertFalse(view.change_password.isChecked())
        self.assertFalse(view.password.isEnabled())
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No) as confirm:
            view.submit()
        self.assertEqual([], requests)
        self.assertIn('root account', confirm.call_args.args[2])
        self.assertIn('will be kept', confirm.call_args.args[2])
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            view.submit()
        self.pump_until(lambda: view.completed)
        self.assertEqual([dict(username='fixture', require_password=True, password_mode='keep')], requests)
        view.close()

        view = OnboardingWindow(submit, 'fixture', preferences=self.prefs)
        view.change_password.setChecked(True)
        view.password.setText('synthetic')
        view.confirmation.setText('synthetic')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as confirm:
            view.submit()
        self.pump_until(lambda: view.completed)
        self.assertIn('will be changed', confirm.call_args.args[2])
        self.assertEqual('change', requests[-1]['password_mode'])
        self.assertEqual('synthetic', requests[-1]['confirmation'])
        self.assertEqual('', view.password.text())
        view.close()

    def test_onboarding_failed_save_and_reload_restore_last_confirmed_choices(self):
        view = OnboardingWindow(lambda _request: {}, 'fixture', preferences=self.prefs)
        with patch.object(self.prefs, 'load', side_effect=TimeoutError()), \
             patch.object(self.prefs, 'set_chat_show', side_effect=TimeoutError()), \
             patch.object(self.prefs, 'set_privacy_paused', side_effect=TimeoutError()), \
             patch.object(self.prefs, 'set_retain_conversations', side_effect=TimeoutError()), \
             patch.object(self.prefs, 'set_retain_receipts', side_effect=TimeoutError()):
            view.chat_show.setChecked(False)
            view.pause_assistance.setChecked(True)
            view.retain_conversations.setChecked(True)
            view.retain_receipts.setChecked(True)
        self.assertTrue(view.chat_show.isChecked())
        self.assertFalse(view.pause_assistance.isChecked())
        self.assertFalse(view.retain_conversations.isChecked())
        self.assertFalse(view.retain_receipts.isChecked())
        view.close()

    def test_onboarding_refreshes_all_choices_after_concurrent_change(self):
        view = OnboardingWindow(lambda _request: {}, 'fixture', preferences=self.prefs)
        view.folder_checks['Documents'].setChecked(True)
        self.assertTrue(view.add_selected_folders.isEnabled())
        self.prefs.set_privacy_paused(True)
        self.prefs.set_retain_receipts(True)
        self.prefs.set_chat_show(False)
        view.retain_conversations.setChecked(True)
        self.assertTrue(view.pause_assistance.isChecked())
        self.assertTrue(view.retain_receipts.isChecked())
        self.assertFalse(view.chat_show.isChecked())
        self.assertFalse(view.add_selected_folders.isEnabled())
        view.close()

    def test_onboarding_preserves_recovery_warning_and_disables_completed_password_edit(self):
        view = OnboardingWindow(lambda _request: {}, 'fixture', preferences=self.prefs)
        view.change_password.setChecked(True)
        view.password.setText('synthetic')
        warning = 'Account setup failed; recovery is pending. Keep this desktop session open and retry setup.'
        view._finished({'state':'FAILED', 'message':warning})
        self.assertEqual(warning, view.status.text())
        view._finished({'state':'PASS'})
        self.assertFalse(view.change_password.isChecked())
        self.assertFalse(view.change_password.isEnabled())
        self.assertFalse(view.password.isEnabled())
        self.assertEqual('', view.password.text())
        view.close()

    def test_onboarding_helper_fallback_and_unexpected_json(self):
        from types import SimpleNamespace
        with patch.object(onboarding_ui.subprocess, 'run', side_effect=[FileNotFoundError(),
                    SimpleNamespace(returncode=0, stdout='{"state":"PASS"}')]) as run:
            self.assertEqual('PASS', onboarding_ui.submit_setup({'username':'fixture'})['state'])
        self.assertEqual('/usr/bin/pkexec', run.call_args_list[1].args[0][0])
        with patch.object(onboarding_ui.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=1, stdout='null')):
            self.assertEqual('FAILED', onboarding_ui.submit_setup({'username':'fixture'})['state'])
        warning = 'Account setup failed; recovery is pending. Keep this desktop session open and retry setup.'
        with patch.object(onboarding_ui.subprocess, 'run', return_value=SimpleNamespace(
                returncode=1, stdout=__import__('json').dumps({'state':'FAILED', 'message':warning}))) as run:
            self.assertEqual(warning, onboarding_ui.submit_setup({'username':'fixture'})['message'])
        self.assertEqual(1, run.call_count)

    def test_onboarding_ignores_empty_or_relative_state_home(self):
        home = self.state.parent
        for value in ('', 'relative/state'):
            with self.subTest(value=value), patch.dict(os.environ, XDG_STATE_HOME=value), \
                 patch.object(Path, 'home', return_value=home):
                self.assertEqual(home/'.local/state/herizon', onboarding_ui._state_directory())

    def test_inspection_cancel_then_delete_keeps_pending(self):
        controller = FakeController(self.prefs)
        view = PrivacyRecordsDialog(controller)
        self.assertIn('synthetic question', view.chat_view.toPlainText())
        self.assertIn('pending.json', view.receipt_view.toPlainText())
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
            view.delete_chat()
            view.delete_receipts()
        self.assertEqual(2, len(controller.chats['main']))
        self.assertEqual(2, len(controller.receipts))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            view.delete_chat()
            view.delete_receipts()
        self.assertTrue(view.current_chat_deleted)
        self.assertEqual([], controller.chats['main'])
        self.assertEqual('pending.json', controller.receipts[0]['name'])
        self.assertIn('1 protected', view.status.text())
        view.close()

    def test_partial_receipt_deletion_and_failed_refresh_never_claim_nothing_deleted(self):
        controller = FakeController(self.prefs)
        view = PrivacyRecordsDialog(controller)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes), \
             patch.object(controller, 'privacy_delete_receipts', side_effect=OSError('synthetic failure')), \
             patch.object(controller, 'privacy_inspect_receipts', side_effect=OSError('synthetic failure')):
            view.delete_receipts()
        self.assertIn('some records may have been deleted', view.status.text())
        self.assertNotIn('nothing was deleted', view.receipt_view.toPlainText().lower())
        view.refresh_receipts()
        self.assertEqual('', view.status.text())
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes), \
             patch.object(controller, 'privacy_inspect_receipts', side_effect=OSError('synthetic failure')):
            view.delete_receipts()
        self.assertIn('Deleted 1', view.status.text())
        self.assertIn('Refresh failed', view.status.text())
        self.assertNotIn('nothing was deleted', view.receipt_view.toPlainText().lower())
        view.refresh_receipts()
        self.assertEqual('', view.status.text())
        view.close()

    def test_hidden_bubble_can_be_restored_and_panel_reopened(self):
        self.prefs.set_chat_show(False)
        controller = FakeController(self.prefs)
        view = DesktopBubble(controller, state_dir=self.state)
        self.app.processEvents()
        self.assertFalse(view.bubble.isVisible())
        view.restore_chat()
        self.app.processEvents()
        self.assertTrue(view.isVisible())
        self.assertTrue(view.bubble.isVisible())
        # A status request started before the explicit restore may finish late.
        stale = controller.status()
        stale['chat_show'] = False
        view._job_done(0, 'initialize', stale, None)
        self.assertTrue(view.bubble.isVisible())
        self.assertTrue(view.chat_show_toggle.isChecked())
        view.toggle_panel()
        self.assertFalse(view.isVisible())
        view.toggle_panel()
        self.assertTrue(view.isVisible())
        view._shutdown_client()
        self.app.processEvents()

    def test_settings_keeps_privacy_controls_reachable(self):
        controller = FakeController(self.prefs)
        view = DesktopBubble(controller, state_dir=self.state)
        observed = {}
        def inspect_dialog():
            dialog = self.app.activeModalWidget()
            observed['scroll'] = dialog.findChild(QScrollArea) is not None
            button = dialog.findChild(QPushButton, 'privacySavedData')
            observed['saved_data'] = button is not None and button.isEnabled()
            dialog.reject()
        QTimer.singleShot(0, inspect_dialog)
        view._open_privacy_settings()
        self.assertEqual({'scroll': True, 'saved_data': True}, observed)
        view._shutdown_client()
        self.app.processEvents()

    def test_later_visibility_choice_wins_if_earlier_write_is_slow(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        class SlowController(FakeController):
            def set_chat_show(self, value):
                if not value:
                    started.set()
                    if not release.wait(2):
                        raise TimeoutError('synthetic write did not release')
                result = super().set_chat_show(value)
                if value:
                    finished.set()
                return result
        view = DesktopBubble(SlowController(self.prefs), state_dir=self.state)
        view.chat_show_toggle.setChecked(False)
        self.assertTrue(started.wait(2))
        view.chat_show_toggle.setChecked(True)
        release.set()
        self.assertTrue(finished.wait(2))
        self.app.processEvents()
        self.assertTrue(self.prefs.load().chat_show)
        self.assertTrue(view.bubble.isVisible())
        view._shutdown_client()
        self.app.processEvents()

    def test_restore_ignores_later_probe_that_read_before_visibility_save(self):
        self.prefs.set_chat_show(False)
        write_started, write_release = threading.Event(), threading.Event()
        read_started, read_release = threading.Event(), threading.Event()
        class RaceController(FakeController):
            def set_chat_show(self, value):
                write_started.set()
                if not write_release.wait(2):
                    raise TimeoutError('synthetic visibility write')
                return super().set_chat_show(value)
            def recover_status(self):
                stale = self.status()
                read_started.set()
                if not read_release.wait(2):
                    raise TimeoutError('synthetic status read')
                return stale
        view = DesktopBubble(RaceController(self.prefs), state_dir=self.state)
        self.pump_until(lambda: not view._status_pending)
        view.restore_chat()
        self.assertTrue(write_started.wait(2))
        self.assertTrue(read_started.wait(2))
        write_release.set()
        self.pump_until(lambda: 'chat_show' not in view._pending_preferences)
        read_release.set()
        self.pump_until(lambda: not view._status_pending)
        self.assertTrue(view.chat_show_toggle.isChecked())
        self.assertTrue(view.bubble.isVisible())
        self.assertTrue(self.prefs.load().chat_show)
        view._shutdown_client()
        self.app.processEvents()

    def test_pause_writes_are_ordered_and_stale_status_cannot_resume(self):
        first_started, first_release = threading.Event(), threading.Event()
        class SlowPause(FakeController):
            def set_paused(self, value):
                if value and not first_release.is_set():
                    first_started.set()
                    if not first_release.wait(2):
                        raise TimeoutError('synthetic pause write')
                return super().set_paused(value)
        view = DesktopBubble(SlowPause(self.prefs), state_dir=self.state)
        self.pump_until(lambda: not view._status_pending)
        view.pause_toggle.setChecked(True)
        self.assertTrue(first_started.wait(2))
        stale_job = view._next_job + 100
        view._job_epochs[stale_job] = (dict(view._preference_epochs), view._history_epoch)
        stale = view.controller.status()
        view.pause_toggle.setChecked(False)
        first_release.set()
        self.pump_until(lambda: 'privacy_paused' not in view._pending_preferences)
        view._job_done(stale_job, 'initialize', {**stale, 'privacy_paused':True}, None)
        self.assertFalse(view.pause_toggle.isChecked())
        self.assertFalse(self.prefs.load().privacy_paused)
        self.assertFalse(view._privacy_paused)
        view._shutdown_client()
        self.app.processEvents()

    def test_late_status_cannot_undo_completed_pause(self):
        started, release = threading.Event(), threading.Event()
        class SlowPause(FakeController):
            def set_paused(self, value):
                started.set()
                if not release.wait(2):
                    raise TimeoutError('synthetic pause write')
                return super().set_paused(value)
        view = DesktopBubble(SlowPause(self.prefs), state_dir=self.state)
        self.pump_until(lambda: not view._status_pending)
        view.pause_toggle.setChecked(True)
        self.assertTrue(started.wait(2))
        stale_job = view._next_job + 100
        view._job_epochs[stale_job] = (dict(view._preference_epochs), view._history_epoch)
        stale = view.controller.status()
        release.set()
        self.pump_until(lambda: 'privacy_paused' not in view._pending_preferences)
        view._job_done(stale_job, 'initialize', stale, None)
        self.assertTrue(view.pause_toggle.isChecked())
        self.assertTrue(view._privacy_paused)
        self.assertFalse(view._enabled)
        self.assertFalse(view._offline_help())
        view._shutdown_client()
        self.app.processEvents()

    def test_stale_history_cannot_return_after_disabling_or_deleting(self):
        self.prefs.set_retain_conversations(True)
        controller = FakeController(self.prefs)
        view = DesktopBubble(controller, state_dir=self.state)
        self.pump_until(lambda: not view._status_pending)
        view._append('You', 'old synthetic history')
        view._history_loaded = True
        stale_job = view._next_job + 100
        view._job_epochs[stale_job] = (dict(view._preference_epochs), view._history_epoch)
        stale = {**controller.status(), 'conversation':[{'speaker':'You', 'text':'old synthetic history'}]}
        self.apply_settings(view, conversations=False)
        self.assertFalse(view._retain_conversations)
        self.assertNotIn('old synthetic history', view.transcript.toPlainText())
        view._job_done(stale_job, 'initialize', stale, None)
        self.assertNotIn('old synthetic history', view.transcript.toPlainText())
        self.assertFalse(view._retain_conversations)

        self.apply_settings(view, conversations=True)
        self._app_flush_if_pending(view)
        view._append('You', 'deleted synthetic history')
        stale_job = view._next_job + 100
        view._job_epochs[stale_job] = (dict(view._preference_epochs), view._history_epoch)
        stale = {**controller.status(), 'conversation':[{'speaker':'You', 'text':'deleted synthetic history'}]}
        dialog = type('FakeDialog', (), {'current_chat_deleted':True, 'exec':lambda self:None,
                                         'deleteLater':lambda self:None})()
        with patch('li.rc_privacy_ui.PrivacyRecordsDialog', return_value=dialog):
            view._open_privacy_records(None)
        view._job_done(stale_job, 'initialize', stale, None)
        self.assertNotIn('deleted synthetic history', view.transcript.toPlainText())
        view._shutdown_client()
        self.app.processEvents()

    def _app_flush_if_pending(self, view):
        if view._status_pending:
            self.pump_until(lambda: not view._status_pending)

    def test_receipt_only_setting_preserves_live_or_loaded_transcript(self):
        controller = FakeController(self.prefs)
        view = DesktopBubble(controller, state_dir=self.state)
        self.pump_until(lambda: not view._status_pending)
        view._append('You', 'live synthetic text')
        self.apply_settings(view, receipts=True)
        self.assertEqual(1, view.transcript.toPlainText().count('live synthetic text'))
        self.apply_settings(view, conversations=True)
        self._app_flush_if_pending(view)
        view.transcript.clear()
        view._append('You', 'saved synthetic text')
        view._history_loaded = True
        self.apply_settings(view, receipts=False)
        view.toggle_panel()
        view.toggle_panel()
        self.app.processEvents()
        self.assertEqual(1, view.transcript.toPlainText().count('saved synthetic text'))
        view._shutdown_client()
        self.app.processEvents()

    def test_deletion_invalidates_inflight_history_before_dialog_closes(self):
        self.prefs.set_retain_conversations(True)
        controller = FakeController(self.prefs)
        view = DesktopBubble(controller, state_dir=self.state)
        self.pump_until(lambda: not view._status_pending)
        view._append('You', 'deleted synthetic history')
        stale_job = view._next_job + 100
        view._job_epochs[stale_job] = (dict(view._preference_epochs), view._history_epoch)
        stale = {**controller.status(), 'conversation':[{'speaker':'You', 'text':'deleted synthetic history'}]}
        observed = []
        def during_dialog():
            dialog = self.app.activeModalWidget()
            try:
                dialog.delete_chat()
                view._job_done(stale_job, 'initialize', stale, None)
                observed.append(view.transcript.toPlainText())
            finally:
                dialog.accept()
        QTimer.singleShot(0, during_dialog)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            view._open_privacy_records(None)
        self.assertEqual(1, len(observed))
        self.assertNotIn('deleted synthetic history', observed[0])
        view._shutdown_client()
        self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
