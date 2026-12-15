import os
import re
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
pytest.importorskip('PySide6')
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QRect, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QPlainTextEdit, QPushButton,
    QToolButton, QVBoxLayout,
)

from li.desktop_bubble import DesktopBubble
from li.os_assistance_protocol import Proposal, TargetIdentity


def _contrast(foreground, background):
    alpha = foreground.alphaF()
    rgb = [round(alpha * f + (1 - alpha) * b)
           for f, b in zip(foreground.getRgb()[:3], background.getRgb()[:3])]
    def luminance(values):
        return sum(weight * (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
                   for weight, value in zip((0.2126, 0.7152, 0.0722), (v / 255 for v in values)))
    low, high = sorted((luminance(rgb), luminance(background.getRgb()[:3])))
    return (high + 0.05) / (low + 0.05)


class FakeController:
    def __init__(self, **overrides):
        self.state = dict(core_enabled=True, ai_enabled=True, privacy_paused=False,
                          chat_show=True, service_state='available', message='Ready to help on this desktop',
                          heads={'private_head_name': 'ready'},
                          retain_conversations=True, retain_receipts=True)
        self.state.update(overrides)
        self.calls = []
        self.request_threads = []
        self.request_gate = threading.Event()
        self.block_request = False
        self.close_gate = threading.Event()
        self.close_gate.set()
        self.service_running = True
        self.core_enabled = self.state['core_enabled']
        self.index_generation = 'index-17'
        self.roots = ('selected-root',)
        self.conversations = ['existing conversation']

    def status(self):
        self.calls.append(('status',))
        return dict(self.state)

    def request(self, text):
        self.request_threads.append(threading.get_ident())
        if self.block_request:
            self.request_gate.wait(1)
        return {'state': 'complete', 'message': 'Answered', 'answer': 'The desktop is ready.',
                'citations': ['local status'], 'heads': {'private_head_name': 'ready'}, 'actions': []}

    def set_chat_show(self, show):
        self.calls.append(('chat', bool(show)))
        self.state['chat_show'] = bool(show)
        return self.status()

    def set_paused(self, paused):
        self.calls.append(('paused', bool(paused)))
        self.state['privacy_paused'] = bool(paused)
        self.state['ai_enabled'] = self.state['core_enabled'] and not paused
        return self.status()

    def set_ai_enabled(self, enabled):
        self.calls.append(('core', bool(enabled)))
        self.state['core_enabled'] = bool(enabled)
        self.core_enabled = bool(enabled)
        self.state['ai_enabled'] = self.core_enabled and not self.state['privacy_paused']
        return self.status()

    def set_retain_conversations(self, retain):
        self.calls.append(('retain_conversations', bool(retain)))
        self.state['retain_conversations'] = bool(retain)
        return bool(retain)

    def set_retain_receipts(self, retain):
        self.calls.append(('retain_receipts', bool(retain)))
        self.state['retain_receipts'] = bool(retain)
        return bool(retain)

    def set_retention_choices(self, retain_conversations, retain_receipts):
        self.calls.append(('retention_choices', bool(retain_conversations), bool(retain_receipts)))
        self.state['retain_conversations'] = bool(retain_conversations)
        self.state['retain_receipts'] = bool(retain_receipts)
        return self.status()

    def cancel_pending(self):
        self.calls.append(('cancel',))
        self.request_gate.set()
        return {'state': 'cancelled'}

    def execute(self, proposal_id):
        self.calls.append(('execute', proposal_id))
        return {'state': 'observed', 'message': 'Action observed', 'receipt': {'state': 'observed'}}

    def close(self):
        self.calls.append(('close-client',))
        self.close_gate.wait(1)
        return {'state': 'cancelled'}


def _app():
    return QApplication.instance() or QApplication([])


def test_floating_bubble_focus_ring_contrasts_with_both_adjacent_style_colors():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        assert wait_for(lambda: not bubble._status_pending)
        style = bubble.bubble.styleSheet()
        normal_rule = re.search(r'QToolButton#floatingBubble\s*\{([^}]*)\}', style)
        focus_rule = re.search(r'QToolButton#floatingBubble:focus\s*\{([^}]*)\}', style)
        assert normal_rule and focus_rule, style

        def style_color(rule, property_name):
            pattern = (
                r'(?<![\w-])border\s*:\s*\d+px\s+solid\s+(#[0-9a-fA-F]{6})'
                if property_name == 'border'
                else rf'(?<![\w-]){property_name}\s*:\s*(#[0-9a-fA-F]{{6}})'
            )
            match = re.search(pattern, rule)
            assert match, (property_name, rule)
            color = QColor(match.group(1))
            assert color.isValid(), match.group(1)
            return color

        fill = style_color(normal_rule.group(1), 'background')
        normal_border = style_color(normal_rule.group(1), 'border')
        focus_ring = style_color(focus_rule.group(1), 'border')
        assert focus_ring != normal_border
        assert _contrast(focus_ring, fill) >= 3.0
        assert _contrast(focus_ring, normal_border) >= 3.0
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def wait_for(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    app = QApplication.instance()
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(.005)
    app.processEvents()
    return predicate()


def _mouse_event(widget, event_type, global_point, button, buttons):
    """Deliver a real QMouseEvent with explicit global coordinates.

    Direct widget delivery (not QTest) so the launcher drag sequence can move
    the top-level button deterministically offscreen and the release lands on
    the button exactly like it does when the button follows the cursor.
    """
    from PySide6.QtCore import QPointF
    local = QPointF(global_point.x() - widget.x(), global_point.y() - widget.y())
    event = QMouseEvent(event_type, local, QPointF(global_point), button, buttons,
                        Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def press_at(widget, point):
    _mouse_event(widget, QEvent.Type.MouseButtonPress, QPoint(*point),
                 Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)


def move_to(widget, point):
    _mouse_event(widget, QEvent.Type.MouseMove, QPoint(*point),
                 Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)


def release_at(widget, point):
    _mouse_event(widget, QEvent.Type.MouseButtonRelease, QPoint(*point),
                 Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)


def test_chat_visibility_and_pause_are_distinct_and_details_start_hidden():
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.chat_show_toggle.isChecked()
        assert not bubble.pause_toggle.isChecked()
        assert not bubble.details_toggle.isChecked()
        assert not bubble.heads_label.isVisible()
        bubble.chat_show_toggle.setChecked(False)
        assert wait_for(lambda: ('chat', False) in controller.calls)
        assert bubble.bubble.isHidden()
        assert controller.state['core_enabled'] is True
        assert controller.state['privacy_paused'] is False
        bubble.chat_show_toggle.setChecked(True)
        assert wait_for(lambda: ('chat', True) in controller.calls)
        bubble.pause_toggle.setChecked(True)
        assert wait_for(lambda: ('paused', True) in controller.calls)
        assert controller.state['chat_show'] is True
        assert controller.state['core_enabled'] is True
        assert controller.state['privacy_paused'] is True
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_hide_close_and_reopen_never_change_core_service_or_user_data():
    app = _app()
    controller = FakeController()
    original = (controller.service_running, controller.core_enabled, controller.index_generation,
                controller.roots, list(controller.conversations))
    bubble = DesktopBubble(controller)
    assert wait_for(lambda: not bubble._status_pending)
    bubble.toggle_panel()
    bubble._hide_panel()
    bubble.close()
    bubble.bubble.close()
    app.processEvents()
    assert not any(call[0] in {'paused', 'core', 'cancel'} for call in controller.calls)
    assert any(call[0] == 'close-client' for call in controller.calls)
    assert (controller.service_running, controller.core_enabled, controller.index_generation,
            controller.roots, controller.conversations) == original
    second = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not second._status_pending)
        assert controller.state['core_enabled'] is True
    finally:
        second.close()
        second.bubble.close()
        app.processEvents()


def test_close_is_fast_even_if_client_close_waits():
    app = _app()
    controller = FakeController()
    controller.close_gate.clear()
    bubble = DesktopBubble(controller)
    assert wait_for(lambda: not bubble._status_pending)
    started = time.monotonic()
    bubble.close()
    elapsed = time.monotonic() - started
    assert elapsed < .1
    assert ('close-client',) in controller.calls
    controller.close_gate.set()
    bubble.bubble.close()
    app.processEvents()


def test_pause_does_not_hide_chat_and_legacy_core_off_requires_explicit_enable():
    app = _app()
    controller = FakeController(core_enabled=False, ai_enabled=False)
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.chat_show_toggle.isChecked()
        assert not bubble.pause_toggle.isChecked()
        assert not bubble.entry.isEnabled()
        assert not any(call[0] == 'core' for call in controller.calls)
        bubble.pause_toggle.setChecked(True)
        assert wait_for(lambda: ('paused', True) in controller.calls)
        assert bubble.chat_show_toggle.isChecked()
        bubble.pause_toggle.setChecked(False)
        assert wait_for(lambda: ('paused', False) in controller.calls)
        assert controller.state['core_enabled'] is False
        assert not bubble.entry.isEnabled()
        bubble.enable_core_button.click()
        assert wait_for(lambda: ('core', True) in controller.calls)
        assert controller.state['core_enabled'] is True
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_typed_proposal_requires_assistance_chooser_confirmation(monkeypatch):
    app = _app()
    controller = FakeController()
    proposal = Proposal('proposal-1', 'open_terminal',
        TargetIdentity('desktop', 'session-1', 'Terminal', 'a' * 64),
        {'desktop_entry': 'herizon-terminal'}, 'b' * 64,
        'Open the terminal application', 'user', '2099-01-01T00:00:00Z')
    captured = []
    from li import assistance_chooser
    monkeypatch.setattr(assistance_chooser.AssistanceChooser, 'confirm',
                        lambda self, value: captured.append(value) or True)
    bubble = DesktopBubble(controller)
    try:
        bubble._show_actions([{'proposal': {
            'proposal_id': proposal.proposal_id, 'capability_id': proposal.capability_id,
            'target': {'kind': proposal.target.kind, 'stable_id': proposal.target.stable_id,
                       'display_name': proposal.target.display_name,
                       'identity_digest': proposal.target.identity_digest},
            'arguments': proposal.arguments, 'precondition_digest': proposal.precondition_digest,
            'effect_summary': proposal.effect_summary, 'privilege': proposal.privilege,
            'expires_at_utc': proposal.expires_at_utc}, 'label': 'Open Terminal'}])
        bubble.actions_layout.itemAt(0).widget().click()
        assert wait_for(lambda: ('execute', 'proposal-1') in controller.calls)
        assert captured == [proposal]
        assert not any('QMessageBox' in str(call) for call in controller.calls)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_cancelled_typed_proposal_never_executes(monkeypatch):
    app = _app()
    controller = FakeController()
    from li import assistance_chooser
    monkeypatch.setattr(assistance_chooser.AssistanceChooser, 'confirm', lambda self, proposal: False)
    bubble = DesktopBubble(controller)
    try:
        bubble._show_actions([{'proposal': {
            'proposal_id': 'p-1', 'capability_id': 'open_terminal',
            'target': {'kind': 'desktop', 'stable_id': 'session-1', 'display_name': 'Terminal',
                       'identity_digest': 'a' * 64},
            'arguments': {'desktop_entry': 'herizon-terminal'},
            'precondition_digest': 'b' * 64, 'effect_summary': 'Open terminal',
            'privilege': 'user', 'expires_at_utc': '2099-01-01T00:00:00Z'}, 'label': 'Do it'}])
        bubble.actions_layout.itemAt(0).widget().click()
        app.processEvents()
        # deleteLater() events need an active Qt event loop; flush them while
        # the owning bubble and its action layout are still alive.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not any(call[0] == 'execute' for call in controller.calls)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_settings_exposes_desktop_integration_without_changing_privacy(monkeypatch):
    from li import assistance_integration_ui
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller)
    calls = []
    errors = []
    class Dialog:
        def __init__(self, parent):
            assert isinstance(parent, QDialog)
        def exec(self):
            calls.append('opened')
        def deleteLater(self):
            calls.append('disposed')
    monkeypatch.setattr(assistance_integration_ui, 'IntegrationDialog', Dialog)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        def choose_settings():
            dialog = app.activeModalWidget()
            try:
                button = dialog.findChild(QPushButton, 'desktopIntegrationSettings')
                assert button is not None
                button.click()
            except BaseException as exc:
                errors.append(exc)
            finally:
                dialog.reject()
        QTimer.singleShot(0, choose_settings)
        bubble.privacy_button.click()
        if errors:
            raise errors[0]
        assert calls == ['opened', 'disposed']
        assert not any(call[0].startswith('retain_') for call in controller.calls)
    finally:
        bubble.close()
        bubble.bubble.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_privacy_dialog_escape_cancels_without_persisting_either_choice():
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)

        def cancel_dialog():
            dialog = app.activeModalWidget()
            assert dialog is not None
            conversations = dialog.findChild(QCheckBox, 'retainConversations')
            assert conversations is not None
            conversations.setChecked(False)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)

        QTimer.singleShot(0, cancel_dialog)
        bubble.privacy_button.click()
        assert not any(call[0].startswith('retain_') for call in controller.calls)
        assert controller.state['retain_conversations'] is True
        assert controller.state['retain_receipts'] is True
    finally:
        bubble.close()
        bubble.bubble.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_closed_privacy_dialog_is_disposed_while_bubble_remains_alive():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        assert wait_for(lambda: not bubble._status_pending)

        def dismiss_dialog():
            dialog = app.activeModalWidget()
            assert dialog is not None
            dialog.reject()

        QTimer.singleShot(20, dismiss_dialog)
        bubble.privacy_button.click()
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert bubble.findChildren(QDialog) == []
    finally:
        bubble.close()
        bubble.bubble.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_privacy_dialog_apply_disables_saved_history_and_hides_existing_transcript():
    app = _app()

    class HistoryController(FakeController):
        def history(self):
            return [{'speaker': 'You', 'text': 'old saved question'},
                    {'speaker': 'Herizon', 'text': 'old saved answer'}]

    controller = HistoryController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        assert 'old saved question' in bubble.transcript.toPlainText()

        def apply_without_retention():
            dialog = app.activeModalWidget()
            assert dialog is not None
            conversations = dialog.findChild(QCheckBox, 'retainConversations')
            receipts = dialog.findChild(QCheckBox, 'retainReceipts')
            assert conversations is not None and receipts is not None
            conversations.setChecked(False)
            receipts.setChecked(False)
            buttons = dialog.findChild(QDialogButtonBox)
            assert buttons is not None
            buttons.button(QDialogButtonBox.StandardButton.Apply).click()

        QTimer.singleShot(0, apply_without_retention)
        bubble.privacy_button.click()
        assert controller.calls[-2:] == [('retention_choices', False, False), ('status',)]
        assert not any(call[0] in {'request', 'execute', 'core', 'paused'} for call in controller.calls)
        assert bubble.transcript.toPlainText() == ''
        dialog_text = bubble._last_privacy_dialog_text
        assert 'unresolved' in dialog_text.casefold() and 'recovery' in dialog_text.casefold()
    finally:
        bubble.close()
        bubble.bubble.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_privacy_dialog_enter_applies_both_choices_from_initial_focus():
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        failsafes = []

        def press_enter_from_first_checkbox():
            dialog = app.activeModalWidget()
            assert dialog is not None
            failsafe = QTimer(dialog)
            failsafes.append(failsafe)
            failsafe.setSingleShot(True)
            failsafe.timeout.connect(dialog.reject)
            failsafe.start(500)
            conversations = dialog.findChild(QCheckBox, 'retainConversations')
            receipts = dialog.findChild(QCheckBox, 'retainReceipts')
            assert conversations is not None and receipts is not None
            initial_focus['is_conversations'] = dialog.focusWidget() is conversations
            conversations.setChecked(False)
            receipts.setChecked(False)
            QTest.keyClick(dialog, Qt.Key.Key_Return)

        initial_focus = {}
        QTimer.singleShot(20, press_enter_from_first_checkbox)
        bubble.privacy_button.click()
        if failsafes:
            failsafes[0].stop()
        assert initial_focus.get('is_conversations') is True
        assert controller.calls[-2:] == [('retention_choices', False, False), ('status',)]
        assert controller.state['retain_conversations'] is False
        assert controller.state['retain_receipts'] is False
    finally:
        bubble.close()
        bubble.bubble.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_privacy_save_failure_refreshes_choices_from_controller_status():
    app = _app()

    class FailingRetentionController(FakeController):
        def __init__(self):
            super().__init__(retain_conversations=False, retain_receipts=True)

        def set_retention_choices(self, retain_conversations, retain_receipts):
            self.calls.append(('retention_choices', bool(retain_conversations), bool(retain_receipts)))
            raise OSError('fixture persistence failure')

    controller = FailingRetentionController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        observed = {}

        def fail_apply():
            dialog = app.activeModalWidget()
            assert dialog is not None
            conversations = dialog.findChild(QCheckBox, 'retainConversations')
            receipts = dialog.findChild(QCheckBox, 'retainReceipts')
            assert conversations is not None and receipts is not None
            conversations.setChecked(True)
            receipts.setChecked(False)
            buttons = dialog.findChild(QDialogButtonBox)
            assert buttons is not None
            buttons.button(QDialogButtonBox.StandardButton.Apply).click()
            observed['conversations'] = conversations.isChecked()
            observed['receipts'] = receipts.isChecked()
            observed['message'] = bubble.state_label.text()
            observed['cached'] = (bubble._retain_conversations, bubble._retain_receipts)
            QTimer.singleShot(0, dialog.reject)

        QTimer.singleShot(0, fail_apply)
        bubble.privacy_button.click()
        assert observed == {
            'conversations': False,
            'receipts': True,
            'message': 'Privacy choices could not be saved (OSError)',
            'cached': (False, True),
        }
    finally:
        bubble.close()
        bubble.bubble.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_disabled_retention_does_not_render_stale_history_from_a_status_snapshot():
    app = _app()

    class StaleHistoryController(FakeController):
        def __init__(self):
            super().__init__(retain_conversations=False)

        def history(self):
            return [{'speaker': 'You', 'text': 'stale private conversation'}]

    bubble = DesktopBubble(StaleHistoryController())
    try:
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.transcript.toPlainText() == ''
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_unavailable_history_retries_when_panel_opens_and_renders_once():
    app = _app()

    class BusyHistoryController(FakeController):
        def __init__(self):
            super().__init__()
            self.history_calls = 0
            self.retry_entered = threading.Event()
            self.retry_release = threading.Event()

        def history(self):
            self.history_calls += 1
            if self.history_calls == 1:
                return None
            self.retry_entered.set()
            self.retry_release.wait(1)
            return [{'speaker': 'You', 'text': 'saved question'},
                    {'speaker': 'Herizon', 'text': 'saved answer'}]

    controller = BusyHistoryController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble._history_loaded is False
        assert bubble.transcript.toPlainText() == ''

        bubble.toggle_panel()
        assert controller.retry_entered.wait(1)
        assert bubble._status_pending is True
        bubble._hide_panel()
        bubble.toggle_panel()
        assert controller.history_calls == 2

        controller.retry_release.set()
        assert wait_for(lambda: not bubble._status_pending and bubble._history_loaded)
        transcript = bubble.transcript.toPlainText()
        assert transcript.count('saved question') == 1
        assert transcript.count('saved answer') == 1

        bubble._hide_panel()
        bubble.toggle_panel()
        assert controller.history_calls == 2
        assert bubble.transcript.toPlainText() == transcript
    finally:
        controller.retry_release.set()
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_opening_panel_during_initial_status_load_does_not_queue_duplicate():
    app = _app()

    class SlowStatusController(FakeController):
        def __init__(self):
            super().__init__()
            self.status_entered = threading.Event()
            self.status_release = threading.Event()
            self.history_calls = 0

        def status(self):
            value = super().status()
            self.status_entered.set()
            self.status_release.wait(1)
            return value

        def history(self):
            self.history_calls += 1
            return []

    controller = SlowStatusController()
    bubble = DesktopBubble(controller)
    try:
        assert controller.status_entered.wait(1)
        bubble.toggle_panel()
        bubble._hide_panel()
        bubble.toggle_panel()
        assert sum(call[0] == 'status' for call in controller.calls) == 1
        controller.status_release.set()
        assert wait_for(lambda: not bubble._status_pending)
        assert sum(call[0] == 'status' for call in controller.calls) == 1
        assert controller.history_calls == 1
    finally:
        controller.status_release.set()
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_open_during_pending_load_retries_once_if_saved_history_is_unavailable():
    app = _app()

    class InitiallyBusyHistoryController(FakeController):
        def __init__(self):
            super().__init__()
            self.status_entered = threading.Event()
            self.status_release = threading.Event()
            self.history_calls = 0

        def status(self):
            value = super().status()
            self.status_entered.set()
            self.status_release.wait(1)
            return value

        def history(self):
            self.history_calls += 1
            if self.history_calls == 1:
                return None
            return [{'speaker': 'You', 'text': 'recovered history'}]

    controller = InitiallyBusyHistoryController()
    bubble = DesktopBubble(controller)
    try:
        assert controller.status_entered.wait(1)
        bubble.toggle_panel()
        assert controller.history_calls == 0

        controller.status_release.set()
        assert wait_for(lambda: not bubble._status_pending and bubble._history_loaded)
        assert controller.history_calls == 2
        assert bubble.transcript.toPlainText().count('recovered history') == 1

        for _ in range(3):
            app.processEvents()
        assert controller.history_calls == 2
    finally:
        controller.status_release.set()
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_missing_proposal_fields_are_not_offered_as_actions():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        bubble._show_actions([{'id': 'proposal-1', 'label': 'Unsafe action',
                              'proposal': {'proposal_id': 'proposal-1'}}])
        assert bubble.actions_layout.count() == 0
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_answers_and_citations_render_without_exposing_heads_by_default():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        bubble._show_response({
            'message': '<img src=x onerror=alert(1)>',
            'answer': 'The desktop is ready.',
            'citations': [{'path': '/selected/guide.md', 'line_start': 4, 'line_end': 5,
                           'excerpt': 'Relevant passage.'}],
            'heads': {'private_head_name': 'ready'},
        })
        text = bubble.transcript.toPlainText()
        assert 'The desktop is ready.' in text
        assert '/selected/guide.md:4-5' in text
        assert 'private_head_name' not in text
        assert bubble.heads_label.isHidden()
        assert bubble.state_label.textFormat() == Qt.TextFormat.PlainText
        assert bubble.state_label.text() == '<img src=x onerror=alert(1)>'
        bubble.details_toggle.setChecked(True)
        assert 'private_head_name: ready' in bubble.heads_label.text()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_multiple_action_buttons_fit_narrow_panel_without_horizontal_clipping():
    app = _app()
    bubble = DesktopBubble(FakeController())
    bubble.resize(380, 560)
    actions = []
    for index in range(8):
        actions.append({'label': f'Open the validated desktop destination number {index + 1}',
            'proposal': {
                'proposal_id': f'p-{index}', 'capability_id': 'open_terminal',
                'target': {'kind': 'desktop', 'stable_id': 'session-1', 'display_name': 'Terminal',
                           'identity_digest': 'a' * 64},
                'arguments': {'desktop_entry': 'herizon-terminal'},
                'precondition_digest': 'b' * 64, 'effect_summary': 'Open the terminal application',
                'privilege': 'user', 'expires_at_utc': '2099-01-01T00:00:00Z'}})
    try:
        bubble.show()
        bubble._show_actions(actions)
        app.processEvents()
        assert isinstance(bubble.actions_layout, QVBoxLayout)
        assert bubble.actions_layout.count() == 8
        available_width = bubble.actions_frame.contentsRect().width()
        for index in range(bubble.actions_layout.count()):
            button = bubble.actions_layout.itemAt(index).widget()
            assert button.isVisible()
            assert button.width() <= available_width
            assert button.width() >= button.sizeHint().width()
            assert button.accessibleName().startswith('Review proposed action:')
            assert button.toolTip().startswith('Open the validated desktop destination')
            assert len(button.text()) <= 21
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_request_runs_off_ui_thread_and_renders_answer():
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.entry.setText('How is my desktop?')
        bubble._send()
        assert wait_for(lambda: 'The desktop is ready.' in bubble.transcript.toPlainText())
        assert controller.request_threads
        assert controller.request_threads[-1] != threading.get_ident()
        assert 'private_head_name' not in bubble.transcript.toPlainText()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_cancelled_late_reply_is_discarded_without_stopping_service():
    app = _app()
    controller = FakeController()
    controller.block_request = True
    controller.request_gate.clear()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.entry.setText('slow request')
        bubble._send()
        assert wait_for(lambda: bool(controller.request_threads))
        bubble.cancel_button.click()
        assert wait_for(lambda: ('cancel',) in controller.calls)
        assert wait_for(lambda: bubble._inflight_request is None)
        assert 'The desktop is ready.' not in bubble.transcript.toPlainText()
        assert controller.service_running
        assert controller.core_enabled
    finally:
        controller.request_gate.set()
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_keyboard_focus_remains_visible_on_message_and_send_controls():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.show()
        bubble.entry.setFocus(Qt.FocusReason.TabFocusReason)
        app.processEvents()
        assert app.focusWidget() is bubble.entry
        assert bubble.entry.accessibleName() == 'Message Herizon'
        assert bubble.send_button.accessibleName() == 'Send message'
        assert '#79d4d9' in bubble.styleSheet()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_floating_windows_follow_available_screen_changes(monkeypatch):
    app = _app()
    class Screen(QObject):
        availableGeometryChanged = Signal(object)
        geometryChanged = Signal(object)
        def __init__(self):
            super().__init__()
            self.area = QRect(0, 32, 1280, 768)
        def availableGeometry(self):
            return self.area
    screen = Screen()
    monkeypatch.setattr(QApplication, 'primaryScreen', staticmethod(lambda: screen))
    bubble = DesktopBubble(FakeController())
    try:
        before = bubble.bubble.pos()
        screen.area = QRect(0, 32, 1440, 868)
        screen.availableGeometryChanged.emit(screen.area)
        app.processEvents()
        assert bubble.bubble.x() == before.x() + 160
        assert bubble.bubble.y() == before.y() + 100
        replacement = Screen()
        monkeypatch.setattr(QApplication, 'primaryScreen', staticmethod(lambda: replacement))
        bubble._screen_changed(replacement)
        previous = bubble.bubble.pos()
        replacement.area = QRect(0, 32, 1280, 688)
        replacement.geometryChanged.emit(replacement.area)
        app.processEvents()
        assert bubble.bubble.pos() != previous
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_panel_relocates_when_secondary_screen_removed(monkeypatch, tmp_path):
    from li.desktop_position import ScreenRect, fully_contained
    app = _app()
    class Screen(QObject):
        availableGeometryChanged = Signal(object)
        geometryChanged = Signal(object)
        def __init__(self, area):
            super().__init__()
            self.area = area
        def availableGeometry(self):
            return self.area
    primary = Screen(QRect(0, 0, 1280, 720))
    secondary = Screen(QRect(1280, 0, 1280, 720))
    monkeypatch.setattr(QApplication, 'primaryScreen', staticmethod(lambda: primary))
    monkeypatch.setattr(QApplication, 'screens', staticmethod(lambda: [primary, secondary]))
    calls = []
    original_place = DesktopBubble._place_windows
    def counting(self, *args, **kwargs):
        calls.append(1)
        return original_place(self, *args, **kwargs)
    # Spy at class level BEFORE construction so the slot Qt connects and the
    # slot resubscription disconnects are the identical reference. Wrapping
    # the instance afterwards would disconnect the wrapper (a no-op) while
    # the original connected callback survives and also fires.
    monkeypatch.setattr(DesktopBubble, '_place_windows', counting)
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        # Both active screens are subscribed exactly once.
        assert len(bubble._subscribed_screens) == 2
        # Park the panel and the saved launcher spot on the secondary screen.
        bubble._screens = lambda: [ScreenRect(0, 0, 1280, 720), ScreenRect(1280, 0, 1280, 720)]
        bubble.toggle_panel()
        assert wait_for(bubble.isVisible)
        bubble.move(1400, 100)
        bubble._geometry.save(1400, 100)
        bubble._place_windows()
        # The secondary screen disappears while the primary is unchanged.
        monkeypatch.setattr(QApplication, 'screens', staticmethod(lambda: [primary]))
        bubble._screens = lambda: [ScreenRect(0, 0, 1280, 720)]
        bubble._topology_changed()
        app.processEvents()
        remaining = [ScreenRect(0, 0, 1280, 720)]
        assert fully_contained(bubble.x(), bubble.y(), bubble.width(), bubble.height(), remaining)
        # Private saved launcher coordinates are preserved, only display is clamped.
        assert bubble._geometry.load() == (1400, 100)
        # Repeated topology events keep exactly one subscription, with no
        # stale callback left on the removed screen.
        calls.clear()
        bubble._topology_changed()
        bubble._topology_changed()
        assert len(bubble._subscribed_screens) == 1
        calls.clear()
        primary.availableGeometryChanged.emit(primary.area)
        app.processEvents()
        assert len(calls) == 1
        before = len(calls)
        secondary.availableGeometryChanged.emit(secondary.area)
        app.processEvents()
        assert len(calls) == before
        # A deleted screen object must not break resubscription.
        secondary.deleteLater()
        app.processEvents()
        bubble._topology_changed()
        app.processEvents()
        assert len(bubble._subscribed_screens) == 1
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_drag_suppresses_chat_toggle_while_click_still_opens():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.isHidden()
        bubble.bubble._suppress_click = True
        bubble._launcher_activated()
        app.processEvents()
        assert bubble.isHidden()
        bubble._launcher_activated()
        assert wait_for(bubble.isVisible)
        bubble._launcher_activated()
        assert wait_for(bubble.isHidden)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_launcher_drag_position_survives_panel_toggles(tmp_path):
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        start = bubble.bubble.pos()
        bubble.move_launcher_by(60, 40)
        app.processEvents()
        moved = bubble.bubble.pos()
        assert (moved.x(), moved.y()) != (start.x(), start.y())
        assert bubble._geometry.load() == (moved.x(), moved.y())
        bubble.toggle_panel()
        assert wait_for(bubble.isVisible)
        assert (bubble.bubble.x(), bubble.bubble.y()) == (moved.x(), moved.y())
        bubble.toggle_panel()
        assert wait_for(bubble.isHidden)
        assert (bubble.bubble.x(), bubble.bubble.y()) == (moved.x(), moved.y())
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_launcher_keyboard_move_and_reset(tmp_path):
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.bubble.windowFlags() & Qt.WindowType.FramelessWindowHint
        assert bubble.bubble.accessibleName() == 'Open Herizon chat'
        assert bubble.bubble.isVisible()
        start = (bubble.bubble.x(), bubble.bubble.y())
        bubble.bubble.setFocus(Qt.FocusReason.OtherFocusReason)
        QTest.keyClick(bubble.bubble, Qt.Key.Key_Right)
        app.processEvents()
        assert bubble.bubble.x() != start[0]
        assert bubble._geometry.load() == (bubble.bubble.x(), bubble.bubble.y())
        bubble.reset_launcher_position()
        app.processEvents()
        assert bubble._geometry.load() is None
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_launcher_drag_never_touches_core_or_pause_state(tmp_path):
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller, state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.move_launcher_by(-30, -30)
        bubble.reset_launcher_position()
        app.processEvents()
        assert not any(call[0] in {'paused', 'core'} for call in controller.calls)
        assert controller.state['core_enabled'] is True
        assert controller.state['privacy_paused'] is False
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_panel_is_fully_contained_after_resize_while_launcher_persists(tmp_path):
    from li.desktop_position import ScreenRect, fully_contained
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble._screens = lambda: [ScreenRect(0, 0, 1280, 720)]
        bubble.toggle_panel()
        assert wait_for(bubble.isVisible)
        # Shove the panel so only a sliver remains, then shrink the screen.
        bubble.move(1200, 600)
        bubble._screens = lambda: [ScreenRect(0, 0, 800, 600)]
        bubble._place_windows()
        app.processEvents()
        assert fully_contained(bubble.x(), bubble.y(), bubble.width(), bubble.height(),
                               [ScreenRect(0, 0, 800, 600)])
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_panel_scroll_keeps_controls_reachable_on_small_screens(tmp_path):
    from PySide6.QtWidgets import QScrollArea
    from li.desktop_position import ScreenRect, fully_contained
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble._screens = lambda: [ScreenRect(0, 32, 200, 200)]
        bubble.toggle_panel()
        assert wait_for(bubble.isVisible)
        bubble._place_windows()
        app.processEvents()
        # The OUTER panel rectangle itself must fit: the fixed 400x440 widget
        # minimum must yield to the available screen, not just inner controls.
        assert fully_contained(bubble.x(), bubble.y(), bubble.width(), bubble.height(),
                               [ScreenRect(0, 32, 200, 200)])
        assert bubble.width() <= 200 and bubble.height() <= 200
        scroll = bubble.findChild(QScrollArea, 'panelScroll')
        assert scroll is not None and scroll.widgetResizable()
        assert bubble.entry.isVisibleTo(bubble)
        assert bubble.send_button.isVisibleTo(bubble)
        assert bubble.bubble.isVisible()
        # A larger screen again restores the normal usable minimum.
        bubble._screens = lambda: [ScreenRect(0, 0, 1280, 720)]
        bubble._place_windows()
        app.processEvents()
        assert (bubble.minimumWidth(), bubble.minimumHeight()) == (400, 440)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_transcript_separates_messages_with_blank_lines():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        bubble._append('You', 'first question')
        bubble._append('Herizon', 'first answer')
        text = bubble.transcript.toPlainText()
        assert 'You: first question' in text
        assert 'Herizon: first answer' in text
        assert 'first question\n\nHerizon' in text
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_controller_uses_unprivileged_xdg_state_and_no_implicit_roots(monkeypatch, tmp_path):
    from li import desktop_bubble, os_controller
    runtime = tmp_path / 'runtime'
    state = tmp_path / 'state'
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(runtime))
    monkeypatch.setenv('XDG_STATE_HOME', str(state))
    captured = {}
    class StubCommandCenter:
        def __init__(self, *, roots, state_dir):
            captured.update(roots=roots, state_dir=state_dir)
    monkeypatch.setattr(os_controller, 'CommandCenter', StubCommandCenter)
    desktop_bubble.create_controller()
    assert captured['roots'] == []
    assert captured['state_dir'] == state / 'herizon'
    assert not (tmp_path / 'Documents').exists()


def test_drag_event_sequence_moves_launcher_and_suppresses_toggle(tmp_path):
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        launcher = bubble.bubble
        start = (launcher.x(), launcher.y())
        target = (200, 200)
        press_at(launcher, start)
        move_to(launcher, target)
        release_at(launcher, target)
        app.processEvents()
        # The launcher followed the pointer and the drag never toggled chat.
        assert (launcher.x(), launcher.y()) == target
        assert bubble._geometry.load() == target
        assert bubble.isHidden()
        # The next ordinary click still opens the chat.
        press_at(launcher, target)
        release_at(launcher, target)
        app.processEvents()
        assert wait_for(bubble.isVisible)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_subthreshold_pointer_move_is_a_click_and_toggles_panel(tmp_path):
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        launcher = bubble.bubble
        start = (launcher.x(), launcher.y())
        # 5px manhattan is below the 6px drag threshold: no move, real click.
        press_at(launcher, start)
        move_to(launcher, (start[0] + 3, start[1] + 2))
        release_at(launcher, (start[0] + 3, start[1] + 2))
        app.processEvents()
        assert (launcher.x(), launcher.y()) == start
        assert bubble._geometry.load() is None
        assert wait_for(bubble.isVisible)
        bubble.toggle_panel()
        assert wait_for(bubble.isHidden)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_home_key_resets_launcher_to_default_corner(tmp_path):
    from li.desktop_position import default_launcher_position
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.move_launcher_by(-80, -60)
        assert bubble._geometry.load() == (bubble.bubble.x(), bubble.bubble.y())
        QTest.keyClick(bubble.bubble, Qt.Key.Key_Home)
        app.processEvents()
        expected = default_launcher_position(bubble.bubble.width(), bubble.bubble.height(),
                                             bubble._screens())
        assert (bubble.bubble.x(), bubble.bubble.y()) == expected
        assert bubble._geometry.load() is None
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


@pytest.mark.parametrize('key,delta', [
    (Qt.Key.Key_Left, (-10, 0)),
    (Qt.Key.Key_Right, (10, 0)),
    (Qt.Key.Key_Up, (0, -10)),
    (Qt.Key.Key_Down, (0, 10)),
])
def test_launcher_arrow_keys_move_and_persist(tmp_path, key, delta):
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        start = (bubble.bubble.x(), bubble.bubble.y())
        QTest.keyClick(bubble.bubble, key)
        app.processEvents()
        assert (bubble.bubble.x(), bubble.bubble.y()) == (start[0] + delta[0], start[1] + delta[1])
        assert bubble._geometry.load() == (start[0] + delta[0], start[1] + delta[1])
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_launcher_shift_arrow_steps_further(tmp_path):
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        start = (bubble.bubble.x(), bubble.bubble.y())
        QTest.keyClick(bubble.bubble, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        app.processEvents()
        assert (bubble.bubble.x(), bubble.bubble.y()) == (start[0] + 20, start[1])
        assert bubble._geometry.load() == (start[0] + 20, start[1])
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_send_ignores_empty_and_whitespace_only_text():
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.entry.setText('')
        bubble._send()
        bubble.entry.setText('   \t  ')
        bubble._send()
        assert controller.request_threads == []
        assert bubble.transcript.toPlainText() == ''
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_long_request_text_is_capped_and_rendered():
    app = _app()

    class CaptureRequestController(FakeController):
        def __init__(self):
            super().__init__()
            self.requested = []

        def request(self, text):
            self.requested.append(text)
            return super().request(text)

    controller = CaptureRequestController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.entry.setText('x' * 5000)
        assert len(bubble.entry.text()) == 4000
        bubble._send()
        assert wait_for(lambda: bool(controller.requested))
        assert controller.requested == ['x' * 4000]
        assert wait_for(lambda: 'The desktop is ready.' in bubble.transcript.toPlainText())
        assert 'x' * 4000 in bubble.transcript.toPlainText()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_long_answer_wraps_and_keeps_controls_reachable():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.resize(430, 590)
        bubble.show()
        app.processEvents()
        long_answer = 'word ' * 1200
        bubble._show_response({'answer': long_answer, 'message': 'Ready'})
        app.processEvents()
        text = bubble.transcript.toPlainText()
        assert text.count('word') == 1200
        assert bubble.transcript.lineWrapMode() == QPlainTextEdit.LineWrapMode.WidgetWidth
        assert not bubble.transcript.horizontalScrollBar().isVisible()
        assert bubble.entry.isVisibleTo(bubble)
        assert bubble.send_button.isVisibleTo(bubble)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_concurrent_send_actions_start_only_one_request():
    app = _app()
    controller = FakeController()
    controller.block_request = True
    controller.request_gate.clear()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.entry.setText('burst')
        bubble.send_button.click()
        # A second click while the first request is still in flight must not
        # start a duplicate request (the entry was cleared on send; refill it
        # so the empty-text guard cannot mask the in-flight guard).
        bubble.entry.setText('burst')
        bubble.send_button.click()
        bubble.entry.setText('burst')
        bubble._send()
        assert len(controller.request_threads) == 1
        assert not bubble.send_button.isVisibleTo(bubble)
        assert bubble.cancel_button.isVisibleTo(bubble)
        controller.request_gate.set()
        assert wait_for(lambda: 'The desktop is ready.' in bubble.transcript.toPlainText())
        assert bubble.transcript.toPlainText().count('The desktop is ready.') == 1
    finally:
        controller.request_gate.set()
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_hide_window_button_keeps_launcher_reachable_and_core_untouched(tmp_path):
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller, state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.toggle_panel()
        assert wait_for(bubble.isVisible)
        assert bubble.bubble.isVisible()
        bubble.move_launcher_by(30, 0)
        moved = (bubble.bubble.x(), bubble.bubble.y())
        hide_button = next(button for button in bubble.findChildren(QToolButton)
                           if button.accessibleName() == 'Hide Herizon chat window')
        hide_button.click()
        app.processEvents()
        assert bubble.isHidden()
        # Hiding the chat never touches core/pause and leaves the launcher
        # exactly where it was, ready to reopen the chat.
        assert bubble.bubble.isVisible()
        assert (bubble.bubble.x(), bubble.bubble.y()) == moved
        assert not any(call[0] in {'paused', 'core', 'cancel'} for call in controller.calls)
        bubble._launcher_activated()
        assert wait_for(bubble.isVisible)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


@pytest.mark.parametrize('screen_width,screen_height', [(1280, 720), (1440, 900)])
def test_panel_and_launcher_geometry_at_reference_resolutions(tmp_path, screen_width, screen_height):
    from li.desktop_position import ScreenRect, fully_contained, is_visible
    app = _app()
    bubble = DesktopBubble(FakeController(), state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        screens = [ScreenRect(0, 0, screen_width, screen_height)]
        bubble._screens = lambda: screens
        bubble.toggle_panel()
        assert wait_for(bubble.isVisible)
        app.processEvents()
        # The whole panel fits the work area, with the input row and actions
        # reachable. (Horizontal sheet minimums depend on font metrics, which
        # the offscreen fallback font inflates; a zero horizontal scrollbar
        # range is therefore NOT judged here — that is a visual-score claim.)
        assert fully_contained(bubble.x(), bubble.y(), bubble.width(), bubble.height(), screens)
        assert bubble.width() <= screen_width and bubble.height() <= screen_height
        assert bubble.entry.isVisibleTo(bubble)
        assert bubble.send_button.isVisibleTo(bubble)
        assert bubble.transcript.height() >= bubble.transcript.minimumHeight()
        actions = []
        for index in range(6):
            actions.append({'label': f'Open the validated desktop destination number {index + 1}',
                            'proposal': {
                                'proposal_id': f'p-{index}', 'capability_id': 'open_terminal',
                                'target': {'kind': 'desktop', 'stable_id': 'session-1',
                                           'display_name': 'Terminal', 'identity_digest': 'a' * 64},
                                'arguments': {'desktop_entry': 'herizon-terminal'},
                                'precondition_digest': 'b' * 64,
                                'effect_summary': 'Open the terminal application',
                                'privilege': 'user', 'expires_at_utc': '2099-01-01T00:00:00Z'}})
        bubble._show_actions(actions)
        app.processEvents()
        available_width = bubble.actions_frame.contentsRect().width()
        for index in range(bubble.actions_layout.count()):
            button = bubble.actions_layout.itemAt(index).widget()
            assert button.isVisible()
            assert button.width() <= available_width
        # The launcher stays in view of the same work area.
        assert bubble.bubble.isVisible()
        assert is_visible(bubble.bubble.x(), bubble.bubble.y(),
                          bubble.bubble.width(), bubble.bubble.height(), screens)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


@pytest.mark.parametrize('panel_width,panel_height', [(400, 440), (430, 590)])
@pytest.mark.parametrize('screen_width,screen_height', [(1280, 720), (1440, 900)])
def test_chat_panel_controls_fit_narrow_width_with_noto_sans_and_active_cancel(
        tmp_path, panel_width, panel_height, screen_width, screen_height):
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QWidget
    from li.desktop_position import ScreenRect, fully_contained

    app = _app()
    previous_font = app.font()
    app.setFont(QFont('Noto Sans', 14))
    controller = FakeController()
    controller.block_request = True
    controller.request_gate.clear()
    bubble = DesktopBubble(controller, state_dir=tmp_path / 'state')
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble._screens = lambda: [ScreenRect(0, 0, screen_width, screen_height)]
        bubble.resize(panel_width, panel_height)
        bubble.show()
        bubble._place_windows()
        app.processEvents()

        assert bubble.width() == panel_width
        assert fully_contained(bubble.x(), bubble.y(), bubble.width(), bubble.height(),
                               [ScreenRect(0, 0, screen_width, screen_height)])
        assert bubble._panel_scroll.viewport().width() < panel_width
        assert bubble._panel_scroll.horizontalScrollBar().maximum() == 0
        viewport = bubble._panel_scroll.viewport()

        def intersects_viewport(control):
            point = control.mapTo(viewport, QPoint(0, 0))
            return viewport.rect().intersects(QRect(point, control.size()))

        bubble._panel_scroll.verticalScrollBar().setValue(0)
        app.processEvents()
        header_controls = []
        for accessible_name in (
                'Herizon privacy and desktop settings',
                'Show technical details',
                'Hide Herizon chat window',
                'Show chat bubble',
                'Pause local assistance'):
            control = next(child for child in bubble.findChildren(QWidget)
                           if child.accessibleName() == accessible_name)
            assert control.isVisibleTo(bubble), accessible_name
            header_controls.append(control)
        assert all(intersects_viewport(control) for control in header_controls)

        bubble._panel_scroll.verticalScrollBar().setValue(
            bubble._panel_scroll.verticalScrollBar().maximum())
        app.processEvents()
        assert intersects_viewport(bubble.entry)
        assert intersects_viewport(bubble.send_button)
        bubble.entry.setText('active request')
        bubble.send_button.click()
        assert wait_for(lambda: bubble.cancel_button.isVisibleTo(bubble))
        assert bubble._panel_scroll.horizontalScrollBar().maximum() == 0
        assert bubble.cancel_button.isVisibleTo(bubble)
        assert intersects_viewport(bubble.cancel_button)
        assert bubble.chat_show_toggle.isChecked()
        assert not bubble.pause_toggle.isChecked()
        bubble.cancel_button.click()
        assert wait_for(lambda: ('cancel',) in controller.calls)
        assert not any(call[0] in {'paused', 'core'} for call in controller.calls)
    finally:
        controller.request_gate.set()
        bubble.close()
        bubble.bubble.close()
        app.processEvents()
        app.setFont(previous_font)


def test_failed_chat_show_save_reverts_toggle_even_if_status_refresh_fails():
    app = _app()

    class FailingChatController(FakeController):
        def __init__(self):
            super().__init__()
            self.status_failures = 0

        def set_chat_show(self, show):
            self.calls.append(('chat', bool(show)))
            raise TimeoutError('fixture chat save failure')

        def status(self):
            self.calls.append(('status',))
            if self.status_failures:
                self.status_failures -= 1
                raise TimeoutError('fixture status failure')
            return dict(self.state)

    controller = FailingChatController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        # The attempted save fails, and so does the follow-up status refresh;
        # the toggle must still come back to the persisted-confirmed value.
        controller.status_failures = 1
        bubble.chat_show_toggle.setChecked(False)
        assert wait_for(lambda: bubble.chat_show_toggle.isChecked())
        assert controller.state['chat_show'] is True
        assert bubble._chat_show is True
        assert bubble.bubble.isVisible()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_failed_pause_save_reverts_toggle_even_if_status_refresh_fails():
    app = _app()

    class FailingPauseController(FakeController):
        def __init__(self):
            super().__init__()
            self.status_failures = 0

        def set_paused(self, paused):
            self.calls.append(('paused', bool(paused)))
            raise TimeoutError('fixture pause save failure')

        def status(self):
            self.calls.append(('status',))
            if self.status_failures:
                self.status_failures -= 1
                raise TimeoutError('fixture status failure')
            return dict(self.state)

    controller = FailingPauseController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        controller.status_failures = 1
        bubble.pause_toggle.setChecked(True)
        assert wait_for(lambda: not bubble.pause_toggle.isChecked())
        assert controller.state['privacy_paused'] is False
        assert bubble._privacy_paused is False
        assert bubble._core_enabled is True
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_failed_choice_save_keeps_working_toggle_path_after_recovery():
    app = _app()

    class OnceFailingChatController(FakeController):
        def __init__(self):
            super().__init__()
            self.failures_left = 1

        def set_chat_show(self, show):
            self.calls.append(('chat', bool(show)))
            if self.failures_left:
                self.failures_left -= 1
                raise TimeoutError('fixture chat save failure')
            return super().set_chat_show(show)

    controller = OnceFailingChatController()
    bubble = DesktopBubble(controller)
    try:
        assert wait_for(lambda: not bubble._status_pending)
        bubble.chat_show_toggle.setChecked(False)
        assert wait_for(lambda: bubble.chat_show_toggle.isChecked())
        assert controller.state['chat_show'] is True
        # The next attempt succeeds and the toggle reflects the saved value.
        bubble.chat_show_toggle.setChecked(False)
        assert wait_for(lambda: ('chat', False) in controller.calls
                        and controller.state['chat_show'] is False)
        assert not bubble.chat_show_toggle.isChecked()
        assert bubble.bubble.isHidden()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_chat_window_controls_expose_clear_accessible_names():
    app = _app()
    bubble = DesktopBubble(FakeController())
    try:
        assert wait_for(lambda: not bubble._status_pending)
        expected = {
            bubble.bubble: 'Open Herizon chat',
            bubble.privacy_button: 'Herizon privacy and desktop settings',
            bubble.details_toggle: 'Show technical details',
            bubble.chat_show_toggle: 'Show chat bubble',
            bubble.pause_toggle: 'Pause local assistance',
            bubble.transcript: 'Conversation with Herizon',
            bubble.entry: 'Message Herizon',
            bubble.send_button: 'Send message',
            bubble.cancel_button: 'Cancel request',
        }
        for widget, name in expected.items():
            assert widget.accessibleName() == name, widget
        hide_button = next(button for button in bubble.findChildren(QToolButton)
                           if button.accessibleName() == 'Hide Herizon chat window')
        assert hide_button.toolTip()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


@pytest.mark.parametrize('screen_size', [(1280, 720), (1440, 900)])
def test_a_failed_request_stays_readable_and_the_panel_stays_usable(monkeypatch, screen_size):
    """An error reply must be fully reachable, not clipped, and must not wedge the UI."""
    from li.desktop_position import ScreenRect, fully_contained
    width, height = screen_size
    app = _app()

    class ExplodingController(FakeController):
        def request(self, text):
            self.request_threads.append(threading.get_ident())
            raise RuntimeError('the local model lane is busy: ' + 'detail ' * 400)

    controller = ExplodingController()
    bubble = DesktopBubble(controller)
    try:
        screens = [ScreenRect(0, 0, width, height)]
        monkeypatch.setattr(bubble, '_screens', lambda: screens)
        assert wait_for(lambda: not bubble._status_pending)
        bubble.toggle_panel()
        assert wait_for(bubble.isVisible)
        app.processEvents()

        bubble.entry.setText('ask something that fails')
        bubble._send()
        assert wait_for(lambda: 'Request failed' in bubble.state_label.text())
        app.processEvents()

        message = bubble.state_label.text()
        assert message.startswith('Request failed: ')
        transcript = bubble.transcript.toPlainText()
        assert 'Request failed: the local model lane is busy' in transcript, \
            'the error must also be in the record'
        assert transcript.count('detail') >= 400, 'a long error must not be cut off'
        # Readable: plain text, wrapped, and the whole text is reachable by scrolling.
        assert bubble.state_label.textFormat() == Qt.TextFormat.PlainText
        assert bubble.state_label.wordWrap()
        assert bubble.transcript.isReadOnly()
        assert bubble.transcript.verticalScrollBar().maximum() > 0
        assert bubble.transcript.lineWrapMode() == QPlainTextEdit.LineWrapMode.WidgetWidth
        # Responsive and on-screen at this work area.
        assert fully_contained(bubble.x(), bubble.y(), bubble.width(), bubble.height(), screens)
        assert bubble.width() <= width and bubble.height() <= height
        assert wait_for(lambda: bubble.entry.isEnabled() and bubble.send_button.isEnabled())
        assert bubble.send_button.isVisible() and bubble.cancel_button.isHidden()
        assert bubble._active_request is None and bubble._inflight_request is None
        # A second gesture still works after the failure: hide then reopen.
        bubble._launcher_activated()
        assert wait_for(bubble.isHidden)
        bubble._launcher_activated()
        assert wait_for(bubble.isVisible)
        assert bubble.bubble.isVisible()
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


@pytest.mark.parametrize('screen_size', [(1280, 720), (1440, 900)])
def test_assistance_unavailable_at_startup_stays_readable_and_reachable(monkeypatch, screen_size):
    """Status failing at open must say so honestly without hiding the launcher."""
    from li.desktop_position import ScreenRect, fully_contained
    width, height = screen_size
    app = _app()

    class UnavailableController(FakeController):
        def __init__(self):
            super().__init__()
            self.status_failures = 1

        def status(self):
            self.calls.append(('status',))
            if self.status_failures:
                self.status_failures -= 1
                raise OSError('session socket is not listening')
            return dict(self.state)

    controller = UnavailableController()
    bubble = DesktopBubble(controller)
    try:
        screens = [ScreenRect(0, 0, width, height)]
        monkeypatch.setattr(bubble, '_screens', lambda: screens)
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.state_label.text() == ('Local assistance is unavailable. '
                                             'Your saved choices are unchanged.')
        assert bubble.state_label.textFormat() == Qt.TextFormat.PlainText
        assert bubble.state_label.wordWrap()
        assert bubble._enabled is False
        assert not bubble.entry.isEnabled() and not bubble.send_button.isEnabled()
        # The launcher is still there and the window still opens on request.
        assert bubble.bubble.isVisible()
        bubble._launcher_activated()
        assert wait_for(bubble.isVisible)
        app.processEvents()
        bubble._place_windows()
        assert fully_contained(bubble.x(), bubble.y(), bubble.width(), bubble.height(), screens)
        assert bubble.width() <= width and bubble.height() <= height
        assert bubble.entry.isVisibleTo(bubble)
        # Recovery path: a later successful status re-enables sending.
        assert bubble._queue_initialize()
        assert wait_for(lambda: bubble._enabled and bubble.entry.isEnabled())
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


@pytest.mark.parametrize('area', [QRect(0, 32, 1280, 720), QRect(0, 32, 1440, 900)])
def test_style_window_applies_shared_chrome_and_centers_in_the_available_area(area):
    """Secondary Herizon windows must fit the work area, not the whole desktop."""
    from PySide6.QtWidgets import QLabel, QWidget
    from li.desktop_position import ScreenRect, fully_contained
    from li.desktop_style import STYLE, show_window, style_window
    app = _app()

    class Screen(QObject):
        def __init__(self, rect):
            super().__init__()
            self.rect = rect

        def availableGeometry(self):
            return self.rect

    window = QWidget()
    layout = QVBoxLayout(window)
    body = QLabel("Review before continuing")
    body.setMinimumSize(520, 400)
    layout.addWidget(body)
    window.screen = lambda: Screen(area)
    try:
        style_window(window, layout)
        assert window.styleSheet() == STYLE
        margins = layout.contentsMargins()
        assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (24, 22, 24, 22)
        assert layout.spacing() == 12

        show_window(window)
        app.processEvents()
        assert window.isVisible()
        center = window.frameGeometry().center()
        # Centred on the *available* work area (Qt integer rounding plus the
        # synthetic offscreen frame margin allow a couple of pixels).
        expected = QPoint(area.x() + area.width() // 2, area.y() + area.height() // 2)
        assert (center - expected).manhattanLength() <= 4, (center, expected)
        # And not on the full desktop: with a panel strip at y=32 the window
        # must sit lower than a naive whole-screen centring would put it.
        whole_desktop = QRect(0, 0, area.width(), area.height() + area.y())
        assert center.y() > whole_desktop.center().y(), (center, whole_desktop)
        assert window.y() >= area.y()
        screens = [ScreenRect(area.x(), area.y(), area.width(), area.height())]
        assert fully_contained(window.x(), window.y(), window.width(), window.height(), screens)
    finally:
        window.close()
        app.processEvents()


def test_show_window_without_a_screen_still_shows_the_window():
    from PySide6.QtWidgets import QWidget
    from li.desktop_style import show_window, style_window
    app = _app()
    window = QWidget()
    style_window(window, QVBoxLayout(window))
    window.screen = lambda: None
    try:
        show_window(window)
        app.processEvents()
        assert window.isVisible()
    finally:
        window.close()
        app.processEvents()


def test_retry_button_metadata_and_keyboard_focus():
    app = _app()
    controller = FakeController()
    bubble = DesktopBubble(controller)
    try:
        assert hasattr(bubble, 'retry_button')
        assert isinstance(bubble.retry_button, QPushButton)
        name = bubble.retry_button.accessibleName()
        assert name and 'retry' in name.lower()
        desc = bubble.retry_button.accessibleDescription()
        assert desc and len(desc) > 0
        policy = bubble.retry_button.focusPolicy()
        assert bool(policy & Qt.FocusPolicy.TabFocus) or policy == Qt.FocusPolicy.StrongFocus
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_retry_button_visibility_for_retryable_and_nonretryable_causes():
    app = _app()
    controller_ok = FakeController(service_state='available', retry_available=False)
    bubble_ok = DesktopBubble(controller_ok)
    try:
        bubble_ok.show()
        assert wait_for(lambda: not bubble_ok._status_pending)
        assert bubble_ok.retry_button.isHidden()
        assert not bubble_ok.retry_button.isVisible()
    finally:
        bubble_ok.close()
        bubble_ok.bubble.close()
        app.processEvents()

    controller_retryable = FakeController(
        service_state='unavailable',
        ai_enabled=False,
        availability_cause='service_missing',
        retry_available=True,
    )
    bubble_retryable = DesktopBubble(controller_retryable)
    try:
        bubble_retryable.show()
        assert wait_for(lambda: not bubble_retryable._status_pending)
        assert not bubble_retryable.retry_button.isHidden()
        assert bubble_retryable.retry_button.isVisible()
    finally:
        bubble_retryable.close()
        bubble_retryable.bubble.close()
        app.processEvents()

    controller_perm = FakeController(
        service_state='unavailable',
        ai_enabled=False,
        availability_cause='permission_denied',
        retry_available=False,
    )
    bubble_perm = DesktopBubble(controller_perm)
    try:
        bubble_perm.show()
        assert wait_for(lambda: not bubble_perm._status_pending)
        assert bubble_perm.retry_button.isHidden()
        assert not bubble_perm.retry_button.isVisible()
    finally:
        bubble_perm.close()
        bubble_perm.bubble.close()
        app.processEvents()

    controller_affinity = FakeController(
        service_state='unavailable',
        ai_enabled=False,
        availability_cause='session_affinity_unavailable',
        retry_available=False,
    )
    bubble_affinity = DesktopBubble(controller_affinity)
    try:
        bubble_affinity.show()
        assert wait_for(lambda: not bubble_affinity._status_pending)
        assert bubble_affinity.retry_button.isHidden()
        assert not bubble_affinity.retry_button.isVisible()
    finally:
        bubble_affinity.close()
        bubble_affinity.bubble.close()
        app.processEvents()


def test_retry_button_async_click_invokes_retry_status_and_applies_result():
    app = _app()
    class RecoveringController(FakeController):
        def __init__(self):
            super().__init__(service_state='unavailable', ai_enabled=False,
                             availability_cause='service_missing', retry_available=True)
            self.retry_called = 0

        def retry_status(self):
            self.calls.append(('retry_status',))
            self.retry_called += 1
            self.state.update(service_state='available', ai_enabled=True,
                              availability_cause=None, retry_available=False,
                              message='Ready to help on this desktop')
            return dict(self.state)

    ctrl = RecoveringController()
    bubble = DesktopBubble(ctrl)
    try:
        bubble.show()
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.retry_button.isVisible()
        assert ctrl.retry_called == 0

        bubble.retry_button.click()
        assert wait_for(lambda: ctrl.retry_called == 1)
        assert wait_for(lambda: bubble.retry_button.isHidden())
        assert 'ready' in bubble.state_label.text().lower()
        for call in ctrl.calls:
            assert call[0] in {'status', 'retry_status'}
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_retry_button_does_not_replay_effects_or_call_resume():
    app = _app()
    class StrictController(FakeController):
        def __init__(self):
            super().__init__(service_state='unavailable', ai_enabled=False,
                             availability_cause='service_missing', retry_available=True)

        def retry_status(self):
            self.calls.append(('retry_status',))
            return dict(self.state)

        def request(self, text):
            self.calls.append(('request', text))
            return super().request(text)

        def execute(self, proposal_id):
            self.calls.append(('execute', proposal_id))
            return super().execute(proposal_id)

    ctrl = StrictController()
    bubble = DesktopBubble(ctrl)
    try:
        bubble.show()
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.retry_button.isVisible()
        bubble.retry_button.click()
        assert wait_for(lambda: ('retry_status',) in ctrl.calls)
        assert not any(call[0] in {'request', 'execute', 'core'} for call in ctrl.calls)
    finally:
        bubble.close()
        bubble.bubble.close()
        app.processEvents()


def test_close_while_retry_running_safety():
    app = _app()
    retry_started = threading.Event()
    retry_gate = threading.Event()

    class SlowRetryController(FakeController):
        def __init__(self):
            super().__init__(service_state='unavailable', ai_enabled=False,
                             availability_cause='service_missing', retry_available=True)

        def retry_status(self):
            self.calls.append(('retry_status',))
            retry_started.set()
            retry_gate.wait(2)
            return dict(self.state)

    ctrl = SlowRetryController()
    bubble = DesktopBubble(ctrl)
    try:
        bubble.show()
        assert wait_for(lambda: not bubble._status_pending)
        assert bubble.retry_button.isVisible()
        bubble.retry_button.click()
        assert retry_started.wait(2)
        bubble.close()
        bubble.bubble.close()
        app.processEvents()
        retry_gate.set()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.01)
    finally:
        retry_gate.set()
        bubble.close()
        bubble.bubble.close()
        app.processEvents()
