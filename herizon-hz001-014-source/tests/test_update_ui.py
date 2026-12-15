import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QMessageBox


def test_update_window_does_not_check_or_install_on_open_or_close():
    from li.update_ui import UpdatesWindow
    app = QApplication.instance() or QApplication([])
    calls = []
    ui = UpdatesWindow(lambda *args: calls.append(args))
    ui.show(); app.processEvents(); ui.close()
    assert not ui.install.isEnabled()
    assert calls == []


def test_declining_install_preserves_state(monkeypatch):
    from li.update_ui import UpdatesWindow
    app = QApplication.instance() or QApplication([])
    calls = []
    ui = UpdatesWindow(lambda *args: calls.append(args))
    ui.finish({'state': 'PASS', 'installed': '1.2.0', 'candidate': '1.2.1', 'available': True})
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.No)
    ui.confirm_install()
    assert calls == []
    assert ui.candidate == '1.2.1'
    ui.close()


def test_update_confirmation_enter_defaults_to_decline():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from li.update_ui import UpdatesWindow
    app = QApplication.instance() or QApplication([])
    calls, defaults = [], []

    def service(*args):
        calls.append(args)
        return {'state': 'PASS', 'installed': '1.2.1', 'available': False}

    ui = UpdatesWindow(service)
    ui.finish({'state': 'PASS', 'installed': '1.2.0', 'candidate': '1.2.1', 'available': True})

    def press_enter():
        dialog = app.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        defaults.append(dialog.standardButton(dialog.defaultButton()))
        QTest.keyClick(dialog, Qt.Key.Key_Return)

    QTimer.singleShot(50, press_enter)
    ui.confirm_install()
    QTest.qWait(10)
    ui.close()
    assert defaults == [QMessageBox.StandardButton.No]
    assert calls == []
