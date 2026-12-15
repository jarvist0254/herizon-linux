"""Settings previews never change a user's files until explicit Apply."""
import os
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
pytest.importorskip('PySide6')
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from li.assistance_integration_ui import IntegrationDialog

APP = QApplication.instance() or QApplication([])


class Manager:
    def __init__(self):
        self.calls = []
        self.fail_apply = False

    def preview(self, kind, enable=True):
        self.calls.append(('preview', kind, enable))
        return SimpleNamespace(kind=kind, enable=enable, noop=False,
                               addition='Reviewed vendor integration line')

    def apply(self, plan):
        self.calls.append(('apply', plan.kind, plan.enable))
        if self.fail_apply:
            raise RuntimeError('fixture stale file')
        return SimpleNamespace(changed=True)


@pytest.fixture
def window():
    manager = Manager()
    dialog = IntegrationDialog(manager=manager)
    dialog.show()
    APP.processEvents()
    yield dialog, manager
    dialog.close()
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_preview_leaves_files_unchanged_and_names_the_selected_change(window):
    dialog, manager = window
    dialog.preview_buttons['bash'].click()
    assert manager.calls == [('preview', 'bash', True)]
    assert 'Shift+Tab' in dialog.preview_text.toPlainText()
    assert 'Reviewed vendor integration line' in dialog.preview_text.toPlainText()
    assert dialog.apply_button.isEnabled()
    assert not dialog.apply_button.isDefault()
    assert dialog.cancel_button.isDefault()


def test_enter_and_escape_cancel_preview_without_applying(window):
    dialog, manager = window
    dialog.preview_buttons['gtk'].click()
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    APP.processEvents()
    assert manager.calls == [('preview', 'gtk', True)]
    assert not dialog.isVisible()
    dialog.show()
    dialog.preview_buttons['bash'].click()
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert not any(call[0] == 'apply' for call in manager.calls)


def test_explicit_apply_uses_only_the_reviewed_plan_then_requires_new_preview(window):
    dialog, manager = window
    dialog.preview_buttons['bash'].click()
    dialog.apply_button.click()
    assert manager.calls == [('preview', 'bash', True), ('apply', 'bash', True)]
    assert not dialog.apply_button.isEnabled()
    assert 'saved' in dialog.status.text().lower()


def test_restore_is_separate_preview_and_explicit_apply(window):
    dialog, manager = window
    dialog.restore_buttons['gtk'].click()
    assert manager.calls == [('preview', 'gtk', False)]
    assert 'restore' in dialog.preview_text.toPlainText().lower()
    dialog.apply_button.click()
    assert manager.calls[-1] == ('apply', 'gtk', False)


def test_stale_apply_does_not_claim_success_or_retry(window):
    dialog, manager = window
    manager.fail_apply = True
    dialog.preview_buttons['gtk'].click()
    dialog.apply_button.click()
    assert manager.calls.count(('apply', 'gtk', True)) == 1
    assert 'could not' in dialog.status.text().lower()
    assert not dialog.apply_button.isEnabled()


def test_default_manager_failure_keeps_settings_dialog_usable(monkeypatch):
    import li.assistance_integration_ui as module
    monkeypatch.setattr(module, '_default_manager', lambda: (_ for _ in ()).throw(RuntimeError('fixture')))
    dialog = IntegrationDialog()
    try:
        assert 'unavailable' in dialog.status.text().lower()
        assert all(not button.isEnabled() for button in dialog.preview_buttons.values())
        assert dialog.cancel_button.isEnabled()
    finally:
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
