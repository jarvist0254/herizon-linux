"""User-triggered updates with explicit install confirmation."""
import sys
import threading
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget
from li.update_service import request_update
from li.desktop_style import style_window


class _Signals(QObject):
    done = Signal(object)


class UpdatesWindow(QWidget):
    def __init__(self, service=request_update):
        super().__init__()
        self.service, self.candidate, self.busy = service, None, False
        self.signals = _Signals(self)
        self.signals.done.connect(self.finish)
        self.setWindowTitle('Herizon Updates')
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        style_window(self, layout)
        title = QLabel('Keep Herizon current'); title.setObjectName('title'); layout.addWidget(title)
        self.status = QLabel('Check for signed updates when you are ready. Your files and settings are kept.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.check = QPushButton('Check for updates')
        self.check.clicked.connect(lambda: self.start('check'))
        layout.addWidget(self.check)
        self.install = QPushButton('Install update')
        self.install.setEnabled(False)
        self.install.clicked.connect(self.confirm_install)
        layout.addWidget(self.install)

    def confirm_install(self):
        if self.candidate and QMessageBox.question(
            self, 'Install Herizon update',
            f'Install Herizon {self.candidate}? Your personal files and settings will be kept.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.start('install')

    def start(self, operation):
        if self.busy:
            return
        self.busy = True
        self.check.setEnabled(False)
        self.install.setEnabled(False)
        self.status.setText('Checking signed packages…' if operation == 'check' else 'Installing the signed update…')
        def work():
            try:
                response = self.service(operation, self.candidate)
            except Exception:
                response = {'state': 'FAILED', 'message': 'The update could not finish. Try again.'}
            self.signals.done.emit(response)
        threading.Thread(target=work, daemon=True).start()

    def finish(self, response):
        self.busy = False
        self.check.setEnabled(True)
        self.candidate = response.get('candidate') if response.get('available') is True else None
        self.install.setEnabled(self.candidate is not None)
        if response.get('state') == 'PASS':
            self.status.setText(f"Installed: {response['installed']}. " + (f'Available: {self.candidate}.' if self.candidate else 'Herizon is up to date.'))
        else:
            self.status.setText(response.get('message', 'The update check did not finish.'))

    def closeEvent(self, event):
        event.ignore() if self.busy else event.accept()


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    window = UpdatesWindow()
    from li.desktop_style import show_window
    show_window(window)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
