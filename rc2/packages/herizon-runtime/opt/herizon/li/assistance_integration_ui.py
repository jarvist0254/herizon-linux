"""Explicit per-user terminal and appearance integration previews."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)
from li.desktop_style import current_style


def _default_manager():
    from li.assistance_integration import IntegrationManager
    return IntegrationManager()


class IntegrationDialog(QDialog):
    def __init__(self, parent=None, *, manager=None):
        super().__init__(parent)
        self.setWindowTitle('Terminal and appearance')
        self.setStyleSheet(current_style())
        self.setModal(True)
        self._plan = None
        unavailable = False
        try:
            self._manager = manager if manager is not None else _default_manager()
        except Exception:
            self._manager = None
            unavailable = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(8)
        title = QLabel('Make Herizon work with your desktop')
        title.setObjectName('title')
        title.setWordWrap(True)
        layout.addWidget(title)
        intro = QLabel('Changes apply to your account. Review one change before applying it.')
        intro.setWordWrap(True)
        layout.addWidget(intro)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        choices = QVBoxLayout(body)
        choices.setContentsMargins(0, 0, 0, 0)
        choices.setSpacing(8)
        self.preview_buttons = {}
        self.restore_buttons = {}
        for kind, text, button_text in (
            ('bash', 'Terminal help adds Shift+Tab suggestions to new Bash windows. Tab keeps its usual completion.', 'Preview terminal help'),
            ('gtk', 'Herizon styles add clear focus outlines and readable menu highlights. Your existing theme rules stay authoritative.', 'Preview appearance'),
        ):
            description = QLabel(text)
            description.setWordWrap(True)
            choices.addWidget(description)
            row = QHBoxLayout()
            enable = QPushButton(button_text)
            enable.setAutoDefault(False)
            enable.setEnabled(not unavailable)
            enable.clicked.connect(lambda _checked=False, selected=kind: self._preview(selected, True))
            row.addWidget(enable)
            restore = QPushButton('Preview restore')
            restore.setAccessibleName(f'Preview restore of {"terminal settings" if kind == "bash" else "appearance settings"}')
            restore.setAutoDefault(False)
            restore.setEnabled(not unavailable)
            restore.clicked.connect(lambda _checked=False, selected=kind: self._preview(selected, False))
            row.addWidget(restore)
            self.preview_buttons[kind] = enable
            self.restore_buttons[kind] = restore
            choices.addLayout(row)
        choices.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        self.preview_text = QPlainTextEdit()
        self.preview_text.setReadOnly(True)
        self.preview_text.setAccessibleName('Selected desktop integration change preview')
        self.preview_text.setPlaceholderText('Choose a preview above. Nothing changes until you click Apply change.')
        self.preview_text.setMinimumHeight(64)
        self.preview_text.setMaximumHeight(108)
        layout.addWidget(self.preview_text)
        self.status = QLabel('Desktop integration is unavailable. You can close this window and try again.' if unavailable else 'Your current files are unchanged.')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setAccessibleName('Desktop integration status')
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.apply_button = QPushButton('Apply change')
        self.apply_button.setAutoDefault(False)
        self.apply_button.setDefault(False)
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._apply)
        self.cancel_button = QPushButton('Close')
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.setDefault(True)
        self.cancel_button.clicked.connect(self.reject)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.cancel_button)
        layout.addLayout(actions)
        screen = self.screen()
        area = screen.availableGeometry() if screen is not None else None
        self.resize(min(560, area.width() - 32) if area else 560,
                    min(520, area.height() - 48) if area else 520)

    def _preview(self, kind, enable):
        self._plan = None
        self.apply_button.setEnabled(False)
        try:
            plan = self._manager.preview(kind, enable=enable)
        except Exception as exc:
            self.preview_text.clear()
            self.status.setText(f'This change is unavailable ({type(exc).__name__}). Your current files are unchanged.')
            return
        if enable:
            description = ('Enable Shift+Tab suggestions in new Bash terminal windows; keep native Tab completion.'
                           if kind == 'bash' else
                           'Add Herizon focus and menu styles before your existing GTK rules; keep your theme and overrides.')
            addition = plan.addition
            if isinstance(addition, bytes):
                addition = addition.decode('utf-8', errors='replace')
            description += '\n\n' + str(addition)
        else:
            description = ('Restore the original saved terminal settings.' if kind == 'bash'
                           else 'Restore the original saved appearance settings.')
            description += '\nRestore is refused if the file changed after opting in.'
        self.preview_text.setPlainText(description)
        if plan.noop:
            self.status.setText('These settings already match. No change is needed.')
            return
        self._plan = plan
        self.apply_button.setEnabled(True)
        self.status.setText('Preview ready. Click Apply change to save it, or close to keep your current files.')

    def _apply(self):
        plan, self._plan = self._plan, None
        self.apply_button.setEnabled(False)
        if plan is None:
            return
        try:
            self._manager.apply(plan)
        except Exception as exc:
            self.status.setText(f'The change could not be saved ({type(exc).__name__}). Review a fresh preview before trying again.')
            return
        self.status.setText('Change saved. Open a new terminal or application to use it.')
