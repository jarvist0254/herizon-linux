"""Local, user-directed inspection of saved desktop conversations and receipts."""
import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QTabWidget, QVBoxLayout, QWidget)


class PrivacyRecordsDialog(QDialog):
    currentChatDeleted = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.current_chat_deleted = False
        self.chat_snapshot = None
        self.receipt_snapshot = None
        self.setWindowTitle('Saved Herizon data')
        self.resize(620, 520)
        layout = QVBoxLayout(self)
        note = QLabel('These records are on this account. Disabling saving affects new records; '
                      'it does not remove existing ones. Review each category before deleting it.')
        note.setWordWrap(True)
        layout.addWidget(note)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        chat = QWidget()
        chat_layout = QVBoxLayout(chat)
        chat_info = QLabel('A conversation deletion removes its saved chat history only. '
                           'Drafts, documents and action receipts remain.')
        chat_info.setWordWrap(True)
        chat_layout.addWidget(chat_info)
        self.chat_choice = QComboBox()
        self.chat_choice.setObjectName('privacySession')
        self.chat_choice.setAccessibleName('Saved conversation')
        chat_layout.addWidget(self.chat_choice)
        self.chat_view = QPlainTextEdit()
        self.chat_view.setObjectName('privacyChatView')
        self.chat_view.setReadOnly(True)
        self.chat_view.setAccessibleName('Saved conversation contents')
        chat_layout.addWidget(self.chat_view)
        chat_buttons = QHBoxLayout()
        self.chat_refresh = QPushButton('Refresh conversations')
        self.chat_delete = QPushButton('Delete this conversation…')
        self.chat_delete.setObjectName('privacyDeleteChat')
        chat_buttons.addWidget(self.chat_refresh)
        chat_buttons.addWidget(self.chat_delete)
        chat_layout.addLayout(chat_buttons)
        tabs.addTab(chat, 'Conversations')

        receipts = QWidget()
        receipts_layout = QVBoxLayout(receipts)
        receipt_info = QLabel('Action records are separate from chat and have no reliable session '
                              'association. This control deletes completed, known outcomes together; '
                              'it leaves pending, uncertain and legacy records intact. When saving '
                              'is off, completed records may already have been discarded.')
        receipt_info.setWordWrap(True)
        receipts_layout.addWidget(receipt_info)
        self.receipt_view = QPlainTextEdit()
        self.receipt_view.setObjectName('privacyReceiptView')
        self.receipt_view.setAccessibleName('Saved action records')
        self.receipt_view.setReadOnly(True)
        receipts_layout.addWidget(self.receipt_view)
        receipt_buttons = QHBoxLayout()
        self.receipt_refresh = QPushButton('Refresh action records')
        self.receipt_delete = QPushButton('Delete completed action records…')
        self.receipt_delete.setObjectName('privacyDeleteReceipts')
        receipt_buttons.addWidget(self.receipt_refresh)
        receipt_buttons.addWidget(self.receipt_delete)
        receipts_layout.addLayout(receipt_buttons)
        tabs.addTab(receipts, 'Action records')
        self.status = QLabel('')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        close = QPushButton('Close')
        close.clicked.connect(self.accept)
        layout.addWidget(close)
        self.chat_choice.currentIndexChanged.connect(self.refresh_chat)
        self.chat_refresh.clicked.connect(self.refresh_sessions)
        self.chat_delete.clicked.connect(self.delete_chat)
        self.receipt_refresh.clicked.connect(self.refresh_receipts)
        self.receipt_delete.clicked.connect(self.delete_receipts)
        self.refresh_sessions()
        self.refresh_receipts()

    def refresh_sessions(self):
        selected = self.chat_choice.currentData() or getattr(self.controller, 'session_id', 'main')
        try:
            values = self.controller.privacy_sessions()
        except (OSError, ValueError) as exc:
            self.chat_snapshot = None
            self.chat_delete.setEnabled(False)
            self.chat_view.setPlainText('Conversation list unavailable. Existing data was not changed.')
            self.status.setText(type(exc).__name__)
            return
        self.chat_choice.blockSignals(True)
        self.chat_choice.clear()
        for key in values:
            self.chat_choice.addItem(key, key)
        index = self.chat_choice.findData(selected)
        self.chat_choice.setCurrentIndex(max(index, 0))
        self.chat_choice.blockSignals(False)
        self.refresh_chat()

    def refresh_chat(self, *_args):
        self.chat_snapshot = None
        self.chat_delete.setEnabled(False)
        key = self.chat_choice.currentData()
        if not key:
            self.chat_view.setPlainText('No conversation selected.')
            return
        try:
            rows = self.controller.privacy_inspect_chat(key)
        except (OSError, ValueError) as exc:
            self.chat_view.setPlainText('Conversation unavailable. Refresh failed.')
            self.status.setText(type(exc).__name__)
            return
        self.chat_snapshot = rows
        self.chat_view.setPlainText('\n\n'.join(f"{r['speaker']}: {r['text']}" for r in rows)
                                    or 'No saved exchanges in this conversation.')
        self.chat_delete.setEnabled(bool(rows))
        self.status.setText('')

    def refresh_receipts(self, preserve_status=False):
        self.receipt_snapshot = None
        self.receipt_delete.setEnabled(False)
        try:
            rows = self.controller.privacy_inspect_receipts()
        except (OSError, ValueError) as exc:
            self.receipt_view.setPlainText('Action records unavailable or unrecognized; refresh failed.')
            if not preserve_status:
                self.status.setText(f'Action record refresh failed ({type(exc).__name__}).')
            return False
        self.receipt_snapshot = rows
        self.receipt_view.setPlainText(json.dumps(rows, indent=2, ensure_ascii=False)
                                       if rows else 'No saved action records.')
        self.receipt_delete.setEnabled(any(row['removable'] for row in rows))
        if not preserve_status:
            self.status.setText('')
        return True

    def delete_chat(self):
        key, snapshot = self.chat_choice.currentData(), self.chat_snapshot
        if not key or snapshot is None:
            return
        answer = QMessageBox.question(self, 'Delete saved conversation?',
            f'Delete the displayed saved chat history for {key}? Drafts, documents and action records remain.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            deleted = self.controller.privacy_delete_chat(key, snapshot)
        except (OSError, ValueError) as exc:
            self.status.setText(f'No deletion confirmed ({type(exc).__name__}). Refresh and review again.')
            return
        if deleted and key == getattr(self.controller, 'session_id', None):
            self.current_chat_deleted = True
            self.currentChatDeleted.emit()
        self.refresh_chat()
        self.status.setText('Saved chat history deleted.' if deleted else 'No saved history to delete.')

    def delete_receipts(self):
        snapshot = self.receipt_snapshot
        if snapshot is None:
            return
        count = sum(row['removable'] for row in snapshot)
        answer = QMessageBox.question(self, 'Delete completed action records?',
            f'Delete {count} reviewed completed action records? Pending, uncertain and legacy records remain.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.controller.privacy_delete_receipts(snapshot)
        except (OSError, ValueError) as exc:
            self.status.setText(f'Deletion incomplete ({type(exc).__name__}); some records may have been deleted. Refresh to inspect what remains.')
            self.refresh_receipts(preserve_status=True)
            return
        message = f"Deleted {result['removed']} action records; {result['preserved']} protected records remain."
        if not self.refresh_receipts(preserve_status=True):
            message += ' Refresh failed; inspect again.'
        self.status.setText(message)
