"""First installed login setup; standard local authentication remains authoritative."""
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QFormLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget
from li.onboarding_policy import setup_completed, validate_account_request
from li.os_assistance_preferences import PreferencesStore
from li.desktop_style import show_window, style_window


class _Signals(QObject):
    finished = Signal(object)


def submit_setup(request):
    payload = json.dumps(request)
    helper = '/usr/lib/herizon/onboarding-helper'
    # Use existing administrator authority; otherwise request it through polkit.
    command = ['/usr/bin/sudo', '-n', '--', helper]
    try:
        result = subprocess.run(command, input=payload, capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        result = None
    if result is None or (result.returncode != 0 and not result.stdout.strip()):
        try:
            result = subprocess.run(['/usr/bin/pkexec', helper], input=payload, capture_output=True, text=True, timeout=120)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return {'state': 'FAILED', 'message': 'Authentication did not finish. Try setup again.'}
    try:
        response = json.loads(result.stdout)
    except (ValueError, TypeError):
        response = {'state': 'FAILED', 'message': 'Authentication did not finish. Try setup again.'}
    if not isinstance(response, dict):
        response = {'state': 'FAILED', 'message': 'Authentication did not finish. Try setup again.'}
    if result.returncode != 0:
        response['state'] = 'FAILED'
    return response


class OnboardingWindow(QWidget):
    def __init__(self, submit, username, *, preferences=None, owner_settings=None):
        super().__init__()
        self._submit = submit
        self._owner_settings = owner_settings
        self._preferences = preferences or PreferencesStore(_state_directory())
        initial = self._preferences.load()
        self._saved = initial
        self.username = username
        self.completed = False
        self._busy = False
        self.signals = _Signals(self)
        self.signals.finished.connect(self._finished)
        self.setWindowTitle('Set up Herizon')
        self.setMinimumWidth(510)
        layout = QVBoxLayout(self)
        style_window(self, layout)
        self.setup_scroll = QScrollArea(self)
        self.setup_scroll.setObjectName('setupScrollArea')
        self.setup_scroll.setWidgetResizable(True)
        self.setup_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        # The container is the first keyboard stop on purpose: with it focused,
        # Up/Down scroll the setup sheet on a short screen. It still has to name
        # itself, otherwise the first Tab press lands on an unlabeled element.
        self.setup_scroll.setAccessibleName('Setup options')
        self.setup_content = QWidget()
        content_layout = QVBoxLayout(self.setup_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(layout.spacing())
        self.setup_scroll.setWidget(self.setup_content)
        layout.addWidget(self.setup_scroll, 1)
        title = QLabel('Make Herizon yours')
        title.setObjectName('title')
        content_layout.addWidget(title)
        introduction = QLabel('Choose chat visibility, pause, and how this account saves records.')
        introduction.setWordWrap(True)
        content_layout.addWidget(introduction)
        disclosure = QLabel(
            'Calamares requires you to set a password for your desktop account. '
            'Sudo policy is separate and may be passwordless.'
        )
        disclosure.setObjectName('installPasswordDisclosure')
        disclosure.setWordWrap(True)
        content_layout.addWidget(disclosure)
        content_layout.addWidget(QLabel(f'Your account: {username}'))
        self.chat_show = QCheckBox('Show chat bubble')
        self.chat_show.setAccessibleName('Show chat bubble')
        self.chat_show.setChecked(initial.chat_show)
        self.chat_show.toggled.connect(self._set_chat_show)
        content_layout.addWidget(self.chat_show)
        self.pause_assistance = QCheckBox('Pause assistance')
        self.pause_assistance.setAccessibleName('Pause local assistance')
        self.pause_assistance.setChecked(initial.privacy_paused)
        self.pause_assistance.toggled.connect(self._set_paused)
        content_layout.addWidget(self.pause_assistance)
        self.retain_conversations = QCheckBox('Save completed conversations')
        self.retain_conversations.setObjectName('setupRetainConversations')
        self.retain_conversations.setChecked(initial.retain_conversations)
        self.retain_conversations.toggled.connect(self._set_retain_conversations)
        content_layout.addWidget(self.retain_conversations)
        self.retain_receipts = QCheckBox('Save completed action records')
        self.retain_receipts.setObjectName('setupRetainReceipts')
        self.retain_receipts.setChecked(initial.retain_receipts)
        self.retain_receipts.toggled.connect(self._set_retain_receipts)
        content_layout.addWidget(self.retain_receipts)
        privacy_note = QLabel(
            'For a new account, saving completed chat and action records is off unless you choose it. '
            'Existing choices are preserved. Turning saving off affects new records and does not '
            'delete existing ones. Action recovery records may still be kept. '
            'Pause blocks new assistance requests; the service can remain running. '
            'Voice or other apps may use the network; check their settings before use. '
            'Open Herizon chat → Settings → Saved data to inspect or delete supported records.'
        )
        privacy_note.setObjectName('privacyDisclosure')
        privacy_note.setWordWrap(True)
        content_layout.addWidget(privacy_note)
        content_layout.addWidget(QLabel('Choose folders for native search'))
        folder_note = QLabel('Review the current owner policy and these selected folders in native search settings. Apply as owner to restrict search to the reviewed folders. Leaving them blank keeps the current policy.')
        folder_note.setWordWrap(True)
        content_layout.addWidget(folder_note)
        self.folder_checks = {}
        for folder_name in ('Desktop', 'Documents', 'Downloads'):
            check = QCheckBox(folder_name)
            check.setAccessibleName(f'Include {folder_name} folder')
            check.setChecked(False)
            check.toggled.connect(self._refresh_folder_controls)
            self.folder_checks[folder_name] = check
            content_layout.addWidget(check)
        self.add_selected_folders = QPushButton('Review selected folders')
        self.add_selected_folders.setAccessibleName('Review selected folders in native search settings')
        self.add_selected_folders.clicked.connect(self._add_selected_folders)
        content_layout.addWidget(self.add_selected_folders)
        self.folder_status = QLabel('Resume local assistance before adding a folder.')
        self.folder_status.setWordWrap(True)
        content_layout.addWidget(self.folder_status)
        self.require_password = QCheckBox('Password required for sign-in')
        self.require_password.setAccessibleName('Password required for sign-in')
        self.require_password.setChecked(True)
        self.require_password.setEnabled(False)
        content_layout.addWidget(self.require_password)
        self.change_password = QCheckBox('Change account password')
        self.change_password.setAccessibleName('Change account password')
        content_layout.addWidget(self.change_password)
        form = self.password_form = QFormLayout()
        self.password = QLineEdit()
        self.password.setAccessibleName('Password')
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirmation = QLineEdit()
        self.confirmation.setAccessibleName('Confirm password')
        self.confirmation.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('New password', self.password)
        form.addRow('Confirm new password', self.confirmation)
        content_layout.addLayout(form)
        self.warning = QLabel('Desktop/account sign-in requires a password. Separately configured sudo policy remains independent and may be passwordless.')
        self.warning.setWordWrap(True)
        content_layout.addWidget(self.warning)
        self.acknowledge = QCheckBox('I understand and want to use Herizon without a password')
        self.acknowledge.setAccessibleName('I understand and want to use Herizon without a password')
        content_layout.addWidget(self.acknowledge)
        channel = QLabel('Use Check for updates in Herizon Updates when you are ready. Signed package updates keep your personal files and settings.')
        channel.setWordWrap(True)
        content_layout.addWidget(channel)
        self.status = QLabel('Scroll for folder and account options. Use your current account password if asked to authenticate.')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.finish = QPushButton('Finish setup')
        self.finish.setAccessibleName('Finish setup')
        self.finish.clicked.connect(self.submit)
        layout.addWidget(self.finish)
        self.require_password.toggled.connect(self._policy_changed)
        self.change_password.toggled.connect(self._password_change_changed)
        self._policy_changed(True)
        self._refresh_folder_controls()

    def _sync_checkbox(self, checkbox, checked):
        checkbox.blockSignals(True)
        checkbox.setChecked(bool(checked))
        checkbox.blockSignals(False)

    def _sync_preferences(self, current):
        self._saved = current
        for checkbox, value in ((self.chat_show, current.chat_show),
                                (self.pause_assistance, current.privacy_paused),
                                (self.retain_conversations, current.retain_conversations),
                                (self.retain_receipts, current.retain_receipts)):
            self._sync_checkbox(checkbox, value)
        self._render_folder_controls(current)

    def _save_choice(self, setter, value, failure):
        available = True
        try:
            current = setter(bool(value))
        except (OSError, ValueError, TimeoutError):
            self.status.setText(failure)
            try:
                current = self._preferences.load()
            except (OSError, ValueError, TimeoutError):
                current = self._saved
                available = False
        self._sync_preferences(current)
        if not available:
            self._render_folder_controls(None)

    def _set_chat_show(self, value):
        self._save_choice(self._preferences.set_chat_show, value,
                          'The chat visibility choice could not be saved. Try again.')

    def _set_paused(self, value):
        self._save_choice(self._preferences.set_privacy_paused, value,
                          'The assistance pause choice could not be saved. Try again.')

    def _set_retain_conversations(self, value):
        self._save_choice(self._preferences.set_retain_conversations, value,
                          'The chat saving choice could not be saved. Try again.')

    def _set_retain_receipts(self, value):
        self._save_choice(self._preferences.set_retain_receipts, value,
                          'The action record choice could not be saved. Try again.')

    def _refresh_folder_controls(self, *_args):
        try:
            current = self._preferences.load()
        except (OSError, ValueError, TimeoutError, PermissionError):
            self._render_folder_controls(None)
        else:
            self._sync_preferences(current)

    def _render_folder_controls(self, current):
        available = current is not None and current.core_enabled and not current.privacy_paused
        selected = any(check.isChecked() for check in self.folder_checks.values())
        self.add_selected_folders.setEnabled(available and selected)
        if available:
            self.folder_status.setText(
                'Selected folders are proposals until the native owner policy is approved and read back.'
            )
        else:
            self.folder_status.setText(
                'Resume local assistance before adding a folder. No folder is added while assistance is off or paused.'
            )

    def _add_selected_folders(self):
        self._refresh_folder_controls()
        if not self.add_selected_folders.isEnabled():
            return
        folders = {}
        messages = []
        for name, check in self.folder_checks.items():
            if not check.isChecked():
                continue
            folder = Path.home() / name
            try:
                if folder.resolve(strict=True) != folder or not folder.is_dir() or folder.stat().st_uid != os.getuid():
                    raise ValueError('Folder identity unavailable')
            except (OSError, ValueError):
                messages.append(f'{name} needs an existing local directory owned by your account.')
                continue
            folders[str(folder)] = name
        if folders:
            from li.os_core_settings import OwnerSettings
            from li.search_ui import SearchScopeDialog

            dialog = SearchScopeDialog(self._owner_settings or OwnerSettings(), self)
            dialog.queue_allowed_roots(folders)
            dialog.exec()
            applied = dialog.applied_scope
            roots = set(applied['roots']) if applied and applied['mode'] == 'restricted' else set()
            verified = [name for path, name in folders.items() if path in roots]
            for name in verified:
                self.folder_checks[name].setChecked(False)
            if verified:
                messages.append('Verified in native search scope: ' + ', '.join(verified) + '.')
            if len(verified) < len(folders):
                messages.append('Open native search settings to check and apply the remaining selection.')
        self._refresh_folder_controls()
        self.folder_status.setText(' '.join(messages) if messages else 'Choose folders to review.')

    def _policy_changed(self, required):
        # Login policy is independent of separately authorized developer sudo.
        self._sync_checkbox(self.require_password, True)
        self.warning.hide()
        self.acknowledge.hide()
        self.acknowledge.setEnabled(False)
        self.acknowledge.setChecked(False)
        self.status.setText('Scroll for folder and account options. Use your current account password if asked to authenticate.')
        self._password_change_changed(self.change_password.isChecked())

    def _password_change_changed(self, change):
        self.password.setEnabled(bool(change))
        self.confirmation.setEnabled(bool(change))
        self.password_form.setRowVisible(self.password, bool(change))
        self.password_form.setRowVisible(self.confirmation, bool(change))
        if not change:
            self.password.clear()
            self.confirmation.clear()
        self.setup_content.adjustSize()

    def submit(self):
        if self.completed:
            self.close()
            return
        if self._busy:
            return
        change = self.change_password.isChecked()
        request = dict(username=self.username, require_password=self.require_password.isChecked(),
                       password_mode='change' if change else 'keep')
        if change:
            request.update(password=self.password.text(), confirmation=self.confirmation.text())
        try:
            validate_account_request(request, self.username)
        except ValueError as error:
            self.status.setText(str(error))
            return
        description = ('Your account password will be changed.' if change
                       else 'Your existing account password will be kept.')
        description += (' Automatic desktop sign-in will be disabled and the root account '
                        'will be locked. Existing sudo policy is separate. Continue?')
        if QMessageBox.question(self, 'Confirm account setup', description,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._busy = True
        self.finish.setEnabled(False)
        self.status.setText('Authenticate to save your account settings…')
        def work():
            try:
                result = self._submit(request)
            except Exception:
                result = {'state': 'FAILED', 'message': 'Setup did not finish. Try again with your current account password.'}
            request.clear()
            self.signals.finished.emit(result)
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, result):
        self.password.clear()
        self.confirmation.clear()
        self._busy = False
        self.completed = isinstance(result, dict) and result.get('state') == 'PASS'
        if self.completed:
            self.change_password.setChecked(False)
            self.change_password.setEnabled(False)
            self.status.setText('Setup saved. Your account is ready.')
        else:
            message = result.get('message') if isinstance(result, dict) else None
            self.status.setText(message.strip()[:500] if isinstance(message, str) and message.strip() else
                                'Setup did not finish. Check authorization and account status, then retry.')
        self.finish.setText('Continue to desktop' if self.completed else 'Finish setup')
        self.finish.setEnabled(True)

    def closeEvent(self, event):
        if self._busy:
            event.ignore()
        else:
            self.password.clear()
            self.confirmation.clear()
            event.accept()


def main():
    username = getpass.getuser()
    if not Path('/etc/herizon/installed').is_file() or ('--first-login' in sys.argv and setup_completed(username=username)):
        return 0
    app = QApplication.instance() or QApplication(sys.argv)
    window = OnboardingWindow(submit_setup, username)
    show_window(window)
    return app.exec()


def _state_directory():
    value = os.environ.get('XDG_STATE_HOME', '')
    state_home = Path(value) if value and Path(value).is_absolute() else Path.home() / '.local' / 'state'
    return state_home / 'herizon'


if __name__ == '__main__':
    raise SystemExit(main())
