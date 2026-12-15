"""Accessible, confirmation-only Qt chooser for typed local assistance."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)

from li.desktop_style import style_window
from li.os_assistance_protocol import InsertText, Proposal, SuggestionSet


def _plain_label(text: str, accessible_name: str | None = None) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if accessible_name:
        label.setAccessibleName(accessible_name)
    return label


class AssistanceChooser:
    """Collect explicit selection or confirmation; it never executes an action."""

    def __init__(self, parent: QWidget | None = None) -> None:
        self._parent = parent
        self.dialog: QDialog | None = None
        self._active_dialog: QDialog | None = None
        self.list_widget: QListWidget | None = None
        self.select_button: QPushButton | None = None
        self.cancel_button: QPushButton | None = None
        self.approve_button: QPushButton | None = None
        self.confirm_checkbox: QCheckBox | None = None
        self.suggestion_details: QLabel | None = None

    def choose(self, suggestions: SuggestionSet) -> InsertText | None:
        if not isinstance(suggestions, SuggestionSet) or suggestions.state != "available" or not suggestions.suggestions:
            return None
        dialog = QDialog(self._parent)
        dialog.setWindowTitle("Choose a suggestion")
        dialog.setAccessibleName("Herizon assistance suggestions")
        layout = QVBoxLayout(dialog)
        style_window(dialog, layout)
        title = _plain_label("Choose text to insert")
        title.setObjectName("title")
        layout.addWidget(title)
        list_widget = QListWidget()
        self.list_widget = list_widget
        list_widget.setAccessibleName("Available suggestions")
        list_widget.setStyleSheet(
            "QListWidget { background:#1c2d3c; color:#e3edf2; border:1px solid #537184; }"
            "QListWidget::item { padding:9px; }"
            "QListWidget::item:selected { background:#24586b; color:#ffffff; }"
            "QListWidget::item:hover { background:#2a6172; color:#ffffff; }"
            "QListWidget::item:focus { border:2px solid #79d4d9; }"
            "QListWidget::item:disabled { background:#263440; color:#a5b4be; }"
        )
        for suggestion in suggestions.suggestions:
            row = QListWidgetItem(suggestion.text)
            row.setData(Qt.ItemDataRole.UserRole, suggestion.suggestion_id)
            list_widget.addItem(row)
        layout.addWidget(list_widget)
        details = _plain_label("Select a suggestion to review its effects and sources.", "Suggestion details")
        self.suggestion_details = details
        details.setWordWrap(True)
        layout.addWidget(details)

        def show_details(row: int) -> None:
            if row < 0 or row >= len(suggestions.suggestions):
                details.setText("Select a suggestion to review its effects and sources.")
                return
            item = suggestions.suggestions[row]
            documentation = []
            for entry in item.documentation:
                source = entry.get("path") or entry.get("title") or entry.get("uri") or "Reference"
                package = entry.get("package")
                version = entry.get("version")
                provenance = " ".join(str(value) for value in (package, version) if value)
                documentation.append(f"{source} ({provenance})" if provenance else str(source))
            lines = [
                f"Suggestion: {item.text}",
                f"Installed version: {item.installed_version or 'Not established'}",
                f"Risk: {item.risk}",
                "Effects: " + ("; ".join(item.effects) or "Not specified"),
                f"Privilege: {item.privilege}",
                "Sources: " + ("; ".join(documentation) or "No linked documentation"),
                "Uncertainty: " + ("; ".join(item.uncertainty) or "None reported"),
            ]
            details.setText("\n".join(lines))

        list_widget.currentRowChanged.connect(show_details)
        buttons = QHBoxLayout()
        cancel = QPushButton("Cancel")
        self.cancel_button = cancel
        cancel.setAccessibleName("Cancel suggestion selection")
        select = QPushButton("Insert selected text")
        self.select_button = select
        select.setAccessibleName("Insert selected suggestion")
        select.setEnabled(False)
        buttons.addWidget(cancel)
        buttons.addWidget(select)
        layout.addLayout(buttons)
        select.setDefault(False)
        select.setAutoDefault(False)
        cancel.setAutoDefault(False)
        cancel.setDefault(True)
        cancel.setFocus(Qt.FocusReason.OtherFocusReason)
        list_widget.currentRowChanged.connect(lambda row: select.setEnabled(row >= 0))
        cancel.clicked.connect(dialog.reject)
        select.clicked.connect(dialog.accept)
        self.dialog = dialog
        self._active_dialog = dialog
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            row = list_widget.currentRow()
            if row < 0:
                return None
            selected_id = list_widget.item(row).data(Qt.ItemDataRole.UserRole)
            match = next((item for item in suggestions.suggestions if item.suggestion_id == selected_id), None)
            if match is None:
                return None
            return InsertText(match.text, len(match.text))
        finally:
            self._active_dialog = None
            dialog.deleteLater()

    def confirm(self, proposal: Proposal) -> bool:
        dialog = self._confirmation_dialog(proposal)
        self._active_dialog = dialog
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._active_dialog = None
            dialog.deleteLater()

    def _confirmation_dialog(self, proposal: Proposal) -> QDialog:
        dialog = QDialog(self._parent)
        dialog.setWindowTitle("Review action")
        dialog.setAccessibleName("Review and confirm action")
        dialog.setModal(True)
        layout = QVBoxLayout(dialog)
        style_window(dialog, layout)

        title = _plain_label("Review before continuing")
        title.setObjectName("title")
        layout.addWidget(title)
        target_label = _plain_label(f"Target: {proposal.target.display_name}", "Selected target")
        layout.addWidget(target_label)
        filesystem = proposal.arguments.get("filesystem")
        if filesystem is None and proposal.arguments.get("filesystem_count") is not None:
            filesystem = f"{proposal.arguments['filesystem_count']} filesystems"
        if proposal.capability_id.startswith("storage."):
            layout.addWidget(_plain_label(f"Filesystem: {filesystem or 'Not established'}", "Selected filesystem"))
        layout.addWidget(_plain_label(f"Effect: {proposal.effect_summary}", "Action effect"))
        layout.addWidget(_plain_label(f"Target identity: {proposal.target.stable_id}", "Bound target identity"))
        layout.addWidget(_plain_label(f"Privilege: {proposal.privilege}", "Privilege information"))
        layout.addWidget(_plain_label("The current target identity and state will be checked again before the action.", "Action uncertainty"))

        self.confirm_checkbox = QCheckBox("I reviewed the target and approve this exact action")
        self.confirm_checkbox.setAccessibleName("Approve this exact action")
        self.confirm_checkbox.setChecked(False)
        layout.addWidget(self.confirm_checkbox)
        buttons = QHBoxLayout()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setAccessibleName("Cancel action")
        self.approve_button = QPushButton("Continue")
        self.approve_button.setAccessibleName("Continue with reviewed action")
        self.approve_button.setEnabled(False)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.approve_button)
        layout.addLayout(buttons)
        self.cancel_button.setDefault(True)
        self.cancel_button.setAutoDefault(False)
        self.approve_button.setDefault(False)
        self.approve_button.setAutoDefault(False)
        self.cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)
        self.confirm_checkbox.toggled.connect(self.approve_button.setEnabled)
        self.cancel_button.clicked.connect(dialog.reject)
        self.approve_button.clicked.connect(dialog.accept)
        self._active_dialog = dialog
        return dialog
