"""User-triggered updates with explicit install confirmation and notification pause controls.

Opening or closing this window never checks or installs (the baseline assertions in
``tests/test_update_ui.py``), the install confirmation still defaults to decline, and pausing
suppresses notifications only - manual check and confirmed install keep working while paused.
"""
import sys
import threading
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)
from li.update_service import request_update
from li import update_notifications
from li.desktop_style import style_window


class _Signals(QObject):
    done = Signal(object)


PRESET_LABELS = (('1 hour', '1h'), ('8 hours', '8h'), ('24 hours', '24h'), ('7 days', '7d'), ('30 days', '30d'))
MAX_CUSTOM_MINUTES = 43200


def _remaining_text(seconds):
    seconds = int(seconds)
    if seconds >= 86400:
        return f'{seconds // 86400} day(s)'
    if seconds >= 3600:
        return f'{seconds // 3600} hour(s)'
    return f'{max(1, seconds // 60)} minute(s)'


def advisory_label(advisory):
    """Verified metadata is named; anything else is labelled unclassified and claims nothing."""
    if not isinstance(advisory, dict) or not advisory.get('classified'):
        return 'unclassified'
    details = [str(advisory[key]) for key in ('severity', 'category', 'identifier') if advisory.get(key)]
    return ' / '.join(details) if details else 'unclassified'


class UpdatesWindow(QWidget):
    def __init__(self, service=request_update, notifications_root=None):
        super().__init__()
        self.service, self.candidate, self.busy = service, None, False
        self.notifications_root = notifications_root
        self.signals = _Signals(self)
        self.signals.done.connect(self.finish)
        self.setWindowTitle('Herizon Updates')
        self.setMinimumWidth(460)
        self.resize(580,420)
        layout = QVBoxLayout(self)
        style_window(self, layout)
        layout.setContentsMargins(20,14,20,14)
        layout.setSpacing(8)
        title = QLabel('Keep Herizon current'); title.setObjectName('title'); layout.addWidget(title)
        self.status = QLabel('Check for signed updates. You choose when to install.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.advisory = QLabel('No update check yet.')
        self.advisory.setWordWrap(True)
        layout.addWidget(self.advisory)
        self.check = QPushButton('Check Herizon')
        self.check.clicked.connect(lambda: self.start('check'))
        actions = QHBoxLayout()
        actions.addWidget(self.check)
        layout.addLayout(actions)
        self.install = QPushButton('Install update')
        self.install.setEnabled(False)
        self.install.clicked.connect(self.confirm_install)
        actions.addWidget(self.install)
        self.debian = QPushButton("Debian packages…")
        self.debian.setToolTip("Refresh signed Debian indexes and review installed package upgrades")
        self.debian.clicked.connect(self.review_debian)
        actions.addWidget(self.debian)
        section = QLabel('Update notifications')
        section.setObjectName('title')
        layout.addWidget(section)
        self.snooze_choice = QComboBox()
        self.snooze_choice.setAccessibleName('Pause duration')
        for label, key in PRESET_LABELS:
            self.snooze_choice.addItem(label, key)
        self.snooze_choice.addItem('Custom minutes', 'custom')
        self.snooze_custom = QLineEdit()
        self.snooze_custom.setPlaceholderText(f'Minutes (1-{MAX_CUSTOM_MINUTES})')
        self.snooze_custom.setMaximumWidth(130)
        self.snooze_custom.hide()
        self.snooze_choice.currentIndexChanged.connect(
            lambda: self.snooze_custom.setVisible(self.snooze_choice.currentData() == 'custom'))
        snooze_row = QHBoxLayout(); snooze_row.addWidget(self.snooze_choice); snooze_row.addWidget(self.snooze_custom)
        layout.addLayout(snooze_row)
        self.pause = QPushButton('Pause notifications')
        self.pause.clicked.connect(self.apply_pause)
        choices = QHBoxLayout()
        choices.addWidget(self.pause)
        layout.addLayout(choices)
        self.resume = QPushButton('Resume notifications')
        self.resume.clicked.connect(self.apply_resume)
        choices.addWidget(self.resume)
        self.reset_notifications = QPushButton('Reset notification history')
        self.reset_notifications.clicked.connect(self.apply_reset)
        layout.addWidget(self.reset_notifications)
        self.notifications = QLabel()
        self.notifications.setWordWrap(True)
        layout.addWidget(self.notifications)
        self.refresh_notifications()

    def notification_state(self):
        return update_notifications.load_state(update_notifications.state_file(self.notifications_root))

    def refresh_notifications(self):
        state = self.notification_state()
        if state.get('unreadable'):
            self.notifications.setText('Notification settings could not be read, so notifications stay paused until you resume them.')
            return
        if update_notifications.is_paused(state):
            self.notifications.setText('Update notifications are paused for another '
                                       f'{_remaining_text(update_notifications.pause_remaining(state))}.')
            return
        self.notifications.setText('Notifications are on. Updates require your confirmation.')

    def review_debian(self):
        from PySide6.QtCore import QProcess
        if self.busy:return
        if QMessageBox.question(self,"Review Debian updates?",
                "Contact Debian for signed system and security updates? Your terminal will show the upgrade plan before you decide.",
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
        opened=QProcess.startDetached('/usr/bin/xfce4-terminal',['--disable-server','--hold','-x',
            '/usr/bin/python3','-I','/usr/lib/herizon/software/packages.py','debian'])[0]
        self.status.setText("Review Debian updates in the terminal." if opened else "Could not open a terminal.")

    def apply_pause(self):
        choice = self.snooze_choice.currentData()
        requested = choice
        if choice == 'custom':
            text = self.snooze_custom.text().strip()
            minutes = int(text) if len(text) <= len(str(MAX_CUSTOM_MINUTES)) and text.isdecimal() else -1
            if minutes < 1 or minutes > MAX_CUSTOM_MINUTES:
                self.notifications.setText(f'Custom pause needs a whole number of minutes between 1 and {MAX_CUSTOM_MINUTES}.')
                return
            requested = minutes * 60
        try:
            update_notifications.pause(requested, root=self.notifications_root)
        except ValueError as refused:
            self.notifications.setText(str(refused))
            return
        self.refresh_notifications()

    def apply_resume(self):
        update_notifications.resume(root=self.notifications_root)
        self.refresh_notifications()

    def apply_reset(self):
        update_notifications.reset(root=self.notifications_root)
        self.refresh_notifications()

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
        self.debian.setEnabled(False)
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
        self.debian.setEnabled(True)
        self.check.setEnabled(True)
        self.candidate = response.get('candidate') if response.get('available') is True else None
        self.install.setEnabled(self.candidate is not None)
        if response.get('available') is True or response.get('state') == 'PASS':
            self.advisory.setText(f'Advisory: {advisory_label(response.get("advisory"))}.')
        else:
            self.advisory.setText('Advisory: unclassified until a check verifies one.')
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
