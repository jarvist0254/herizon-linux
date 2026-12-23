"""First installed login setup; standard local authentication remains authoritative."""
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QFormLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget
from li.onboarding_policy import setup_completed, validate_account_request
from li.os_assistance_preferences import PreferencesStore
from li.desktop_style import show_window, style_window


class _Signals(QObject):
    finished = Signal(object)


def submit_setup(request):
    payload = json.dumps(request)
    helper = '/usr/lib/herizon/onboarding-helper'
    # Password-free users already have sudo permission; password users receive
    # the standard desktop authentication prompt from polkit.
    command = ['/usr/bin/sudo', '-n', '--', helper]
    result = subprocess.run(command, input=payload, capture_output=True, text=True, timeout=120)
    if result.returncode != 0 and not result.stdout.strip():
        result = subprocess.run(['/usr/bin/pkexec', helper], input=payload, capture_output=True, text=True, timeout=120)
    try:
        response = json.loads(result.stdout)
    except ValueError:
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
        introduction = QLabel('Your files, desktop settings and Herizon data stay on this installation after you shut down.')
        introduction.setWordWrap(True)
        content_layout.addWidget(introduction)
        disclosure = QLabel(
            'Calamares requires a password during installation. Use it for your first desktop sign-in; '
            'Herizon setup requires a password for desktop/account sign-in. Separately configured sudo policy is independent and may remain passwordless.'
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
        self.require_password = QCheckBox('Password required for desktop/account sign-in')
        self.require_password.setAccessibleName('Password required for desktop/account sign-in')
        self.require_password.setChecked(True)
        self.require_password.setEnabled(False)
        content_layout.addWidget(self.require_password)
        form = self.password_form = QFormLayout()
        self.password = QLineEdit()
        self.password.setAccessibleName('Password')
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirmation = QLineEdit()
        self.confirmation.setAccessibleName('Confirm password')
        self.confirmation.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('Password', self.password)
        form.addRow('Confirm password', self.confirmation)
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
        self.status = QLabel('Use your current account password if an authentication prompt appears.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.finish = QPushButton('Finish setup')
        self.finish.setAccessibleName('Finish setup')
        self.finish.clicked.connect(self.submit)
        layout.addWidget(self.finish)
        self.require_password.toggled.connect(self._policy_changed)
        self._policy_changed(True)
        self._refresh_folder_controls()

    def _sync_checkbox(self, checkbox, checked):
        checkbox.blockSignals(True)
        checkbox.setChecked(bool(checked))
        checkbox.blockSignals(False)

    def _refresh_chat_show_from_store(self):
        try:
            current = self._preferences.load()
        except (OSError, ValueError, TimeoutError, PermissionError):
            return
        self._sync_checkbox(self.chat_show, current.chat_show)

    def _refresh_pause_from_store(self):
        try:
            current = self._preferences.load()
        except (OSError, ValueError, TimeoutError, PermissionError):
            return
        self._sync_checkbox(self.pause_assistance, current.privacy_paused)

    def _set_chat_show(self, value):
        try:
            saved = self._preferences.set_chat_show(bool(value))
        except (OSError, ValueError, TimeoutError):
            self.status.setText('The chat visibility choice could not be saved. Try again.')
            self._refresh_chat_show_from_store()
            return
        if saved.chat_show != bool(value):
            self._sync_checkbox(self.chat_show, saved.chat_show)

    def _set_paused(self, value):
        try:
            saved = self._preferences.set_privacy_paused(bool(value))
        except (OSError, ValueError, TimeoutError):
            self.status.setText('The assistance pause choice could not be saved. Try again.')
            self._refresh_pause_from_store()
        else:
            if saved.privacy_paused != bool(value):
                self._sync_checkbox(self.pause_assistance, saved.privacy_paused)
        self._refresh_folder_controls()

    def _refresh_folder_controls(self, *_args):
        try:
            current = self._preferences.load()
            available = current.core_enabled and not current.privacy_paused
        except (OSError, ValueError, TimeoutError, PermissionError):
            available = False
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
        self.password.setEnabled(True)
        self.confirmation.setEnabled(True)
        self.password_form.setRowVisible(self.password, True)
        self.password_form.setRowVisible(self.confirmation, True)
        self.warning.hide()
        self.acknowledge.hide()
        self.acknowledge.setEnabled(False)
        self.acknowledge.setChecked(False)
        self.status.setText('Use your current account password if an authentication prompt appears.')
        self.setup_content.adjustSize()

    def submit(self):
        if self.completed:
            self.close()
            return
        if self._busy:
            return
        request = dict(username=self.username, require_password=self.require_password.isChecked(), password=self.password.text(), confirmation=self.confirmation.text(), acknowledge_local_admin=self.acknowledge.isChecked())
        try:
            validate_account_request(request, self.username)
        except ValueError as error:
            self.status.setText(str(error))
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
        self.status.setText('Setup saved. Your account is ready.' if self.completed else 'Setup did not finish. Retry with your current account password.')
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
    state_home = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local' / 'state')))
    return state_home / 'herizon'


if __name__ == '__main__':
    raise SystemExit(main())
