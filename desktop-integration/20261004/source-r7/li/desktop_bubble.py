"""Small, local Herizon command bubble for Xfce/X11 desktops."""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtCore import QSize
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


class _JobSignals(QObject):
    done = Signal(int, str, object, object)


class DesktopBubble(QWidget):
    """A floating toggle and basic chat panel backed by an injected controller."""

    def __init__(self, controller: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.controller = controller
        self._enabled = False
        self._toggle_pending = True
        self._status_pending = True
        self._generation = 0
        self._initialization_generation = self._generation
        self._next_job = 0
        self._show_head_details = False
        self._last_heads: dict = {}
        self._active_request: int | None = None
        self._inflight_request: int | None = None
        self._stopping = False
        self._signals: dict[int, _JobSignals] = {}
        self._toggle_jobs: dict[int, int] = {}
        self._guarded_jobs: dict[int, int] = {}

        self.setWindowTitle("Herizon")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setObjectName("chatPanel")
        self.setFixedSize(390, 560)
        self.setStyleSheet(_STYLE)
        self._build_panel()

        self.bubble = QToolButton()
        self._brand_icon = QIcon.fromTheme("herizon-logo")
        if not self._brand_icon.isNull():
            self.bubble.setIcon(self._brand_icon)
            self.bubble.setIconSize(QSize(30, 30))
        self.bubble.setText("Chat")
        self.bubble.setAccessibleName("Open Herizon chat")
        self.bubble.setToolTip("Open or hide Herizon chat")
        self.bubble.setWindowTitle("Herizon chat")
        self.bubble.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.bubble.setFixedSize(104, 52)
        self.bubble.setObjectName("floatingBubble")
        self.bubble.setStyleSheet(_BUBBLE_STYLE)
        self.bubble.clicked.connect(self.toggle_panel)

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._shutdown)
        self._place_windows()
        self.bubble.show()
        self.hide()
        self._start_job("initialize", self._initialize_controller)

    def _build_panel(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        sheet = QFrame()
        sheet.setObjectName("sheet")
        outer.addWidget(sheet)

        layout = QVBoxLayout(sheet)
        layout.setContentsMargins(20, 17, 20, 17)
        layout.setSpacing(11)

        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        title = QLabel("Herizon")
        title.setObjectName("title")
        subtitle = QLabel("Your desktop, in reach")
        subtitle.setObjectName("subtitle")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header.addLayout(title_col)
        header.addStretch(1)

        self.ai_toggle = QCheckBox("AI")
        self.ai_toggle.setAccessibleName("Enable AI")
        self.ai_toggle.setToolTip("Enable or disable local AI assistance")
        self.ai_toggle.setChecked(False)
        self.ai_toggle.toggled.connect(self._toggle_ai)
        header.addWidget(self.ai_toggle)
        self.details_toggle = QCheckBox("Details")
        self.details_toggle.setAccessibleName("Show classifier detail")
        self.details_toggle.setToolTip("Show classifier detail (developer)")
        self.details_toggle.setChecked(False)
        self.details_toggle.toggled.connect(self._toggle_details)
        header.addWidget(self.details_toggle)
        hide_button = QToolButton()
        hide_button.setText("×")
        hide_button.setAccessibleName("Hide chat")
        hide_button.setToolTip("Hide chat")
        hide_button.clicked.connect(self._hide_panel)
        header.addWidget(hide_button)
        layout.addLayout(header)

        self.state_label = QLabel("Checking local status…")
        self.state_label.setObjectName("state")
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)

        self.heads_label = QLabel("Heads · waiting for status")
        self.heads_label.setObjectName("heads")
        self.heads_label.setWordWrap(True)
        layout.addWidget(self.heads_label)

        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setAccessibleName("Conversation")
        self.transcript.setPlaceholderText(
            "The desktop stays available with AI off. Turn AI on to ask a question."
        )
        layout.addWidget(self.transcript, 1)

        self.actions_frame = QWidget()
        self.actions_layout = QHBoxLayout(self.actions_frame)
        self.actions_layout.setContentsMargins(0, 0, 0, 0)
        self.actions_layout.setSpacing(7)
        layout.addWidget(self.actions_frame)
        self.actions_frame.hide()

        entry_row = QHBoxLayout()
        self.entry = QLineEdit()
        self.entry.setAccessibleName("Message Herizon")
        self.entry.setPlaceholderText("Ask about your desktop…")
        self.entry.setMaxLength(4000)
        self.entry.returnPressed.connect(self._send)
        entry_row.addWidget(self.entry, 1)
        self.send_button = QPushButton("Send")
        self.send_button.setObjectName("send")
        self.send_button.clicked.connect(self._send)
        entry_row.addWidget(self.send_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self._cancel_request)
        self.cancel_button.hide()
        entry_row.addWidget(self.cancel_button)
        layout.addLayout(entry_row)

    def _place_windows(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        margin = 18
        self.bubble.move(
            area.right() - self.bubble.width() - margin,
            area.bottom() - self.bubble.height() - margin,
        )
        self.move(
            area.right() - self.width() - margin,
            area.bottom() - self.height() - self.bubble.height() - margin - 10,
        )

    def toggle_panel(self) -> None:
        if self.isVisible():
            self._hide_panel()
        else:
            self._place_windows()
            self.show()
            self.raise_()
            self.activateWindow()
            self.bubble.setText("Hide")
            self.entry.setFocus()

    def _hide_panel(self) -> None:
        self.hide()
        self.bubble.setText("Chat")

    def _initialize_controller(self) -> dict[str, Any]:
        return self.controller.status()

    def _start_job(self, kind: str, operation: Callable[[], Any]) -> int:
        self._next_job += 1
        job_id = self._next_job
        signals = _JobSignals()
        signals.done.connect(self._job_done)
        self._signals[job_id] = signals

        def run() -> None:
            try:
                result = operation()
                signals.done.emit(job_id, kind, result, None)
            except Exception as exc:  # Surface a concise local error in the UI.
                signals.done.emit(job_id, kind, None, str(exc))

        threading.Thread(
            target=run, name=f"Herizon-{kind}-{job_id}", daemon=True
        ).start()
        return job_id

    def _toggle_ai(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self._generation += 1
        if not enabled:
            self._append("Herizon", "AI is off. The desktop remains ready.")
            self.state_label.setText("AI is off · desktop is ready")
            self._clear_actions()
            self._discard_active_request()
        else:
            self.state_label.setText("Enabling local AI…")
        self._toggle_pending = True
        self._refresh_controls()
        job_id = self._start_job(
            "toggle",
            lambda: self.controller.set_ai_enabled(bool(enabled)),
        )
        self._toggle_jobs[job_id] = self._generation

    def _send(self) -> None:
        text = self.entry.text().strip()
        if (
            not text
            or not self._enabled
            or self._toggle_pending
            or self._inflight_request is not None
        ):
            if not self._enabled and text:
                self.state_label.setText("Turn AI on before sending a message")
            return
        self.entry.clear()
        self._append("You", text)
        self.state_label.setText("Working locally…")
        self.cancel_button.show()
        self.send_button.hide()
        request_generation = self._generation
        self._active_request = self._start_job(
            "request", lambda: self.controller.request(text)
        )
        self._inflight_request = self._active_request
        self._request_generation = request_generation

    def _cancel_request(self) -> None:
        if self._active_request is None:
            return
        self._generation += 1
        self._discard_active_request()
        self._append("Herizon", "Cancelled. Any late reply will be discarded.")
        self.state_label.setText("Cancelled · waiting for the local request to finish")
        cancel_pending = getattr(self.controller, "cancel_pending", None)
        if callable(cancel_pending):
            job_id = self._start_job("cancel", cancel_pending)
            self._guarded_jobs[job_id] = self._generation

    def _discard_active_request(self) -> None:
        self._active_request = None
        self._refresh_controls()

    def _refresh_controls(self) -> None:
        has_active_request = self._active_request is not None
        request_in_flight = self._inflight_request is not None
        can_send = (
            self._enabled
            and not request_in_flight
            and not self._toggle_pending
            and not self._status_pending
        )
        self.entry.setEnabled(can_send)
        self.send_button.setEnabled(can_send)
        self.send_button.setVisible(not has_active_request)
        self.cancel_button.setVisible(has_active_request)

    def _job_done(self, job_id: int, kind: str, result: Any, error: Any) -> None:
        self._signals.pop(job_id, None)
        if self._stopping:
            return
        if kind == "request":
            if job_id == self._inflight_request:
                self._inflight_request = None
            if job_id != self._active_request:
                self._refresh_controls()
                return
            request_generation = getattr(self, "_request_generation", -1)
            self._active_request = None
            self._refresh_controls()
            if request_generation != self._generation or not self._enabled:
                return
            if error:
                self.state_label.setText(f"Request failed: {error}")
                self._append("Herizon", f"Request failed: {error}")
                return
            self._show_response(result)
            return

        if kind == "initialize":
            self._status_pending = False
            if error:
                self.state_label.setText(f"Controller unavailable: {error}")
                if self._generation == self._initialization_generation:
                    self._toggle_pending = False
                self._refresh_controls()
                return
            if self._generation == self._initialization_generation:
                status = result if isinstance(result, dict) else {}
                self._enabled = bool(status.get("ai_enabled", False))
                self._toggle_pending = False
                self.ai_toggle.blockSignals(True)
                self.ai_toggle.setChecked(self._enabled)
                self.ai_toggle.blockSignals(False)
                self.state_label.setText(
                    "AI is on · local requests are ready"
                    if self._enabled
                    else "AI is off · desktop is ready"
                )
            self._apply_status(result)
            self._refresh_controls()
        elif kind == "toggle":
            toggle_generation = self._toggle_jobs.pop(job_id, -1)
            if toggle_generation != self._generation:
                return
            self._toggle_pending = False
            if error:
                self.state_label.setText(f"AI setting failed: {error}")
                self._enabled = False
                self.ai_toggle.blockSignals(True)
                self.ai_toggle.setChecked(False)
                self.ai_toggle.blockSignals(False)
                self._generation += 1
                self._discard_active_request()
                self._refresh_controls()
                return
            if self._enabled:
                self.state_label.setText("AI is on · local requests are ready")
            else:
                self.state_label.setText("AI is off · desktop is ready")
            if isinstance(result, dict):
                self._apply_status(result)
            self._refresh_controls()
        elif kind == "action":
            if self._guarded_jobs.pop(job_id, -1) != self._generation:
                return
            self._job_done_action(result, error)
        elif kind == "cancel":
            if self._guarded_jobs.pop(job_id, -1) != self._generation:
                return
            if error:
                self.state_label.setText(
                    f"Reply will be discarded; cancellation failed: {error}"
                )

    def _shutdown(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self._enabled = False
        self._generation += 1
        self._active_request = None
        self._refresh_controls()
        close_controller = getattr(self.controller, "close", None)
        cancel_pending = getattr(self.controller, "cancel_pending", None)
        # Shutdown must finish before QApplication exits so owned inference
        # subprocesses are not orphaned by interpreter teardown. The controller's
        # close() owns request cancellation and process termination.
        if callable(close_controller):
            close_controller()
        elif callable(cancel_pending):
            cancel_pending()

    def _toggle_details(self, enabled: bool) -> None:
        self._show_head_details = bool(enabled)
        self._render_heads(self._last_heads)

    def _render_heads(self, heads: Any) -> None:
        self._last_heads = heads if isinstance(heads, dict) else {}
        if self._show_head_details:
            self.heads_label.setText("Heads · " + _format_mapping(self._last_heads))
            return
        count = len(self._last_heads)
        if count:
            noun = "signal" if count == 1 else "signals"
            self.heads_label.setText(f"Heads · {count} {noun}")
        else:
            self.heads_label.setText("Heads · No head updates yet")

    def _apply_status(self, result: Any) -> None:
        status = result if isinstance(result, dict) else {}
        self._render_heads(status.get("heads", {}))

    def _show_response(self, result: Any) -> None:
        response = result if isinstance(result, dict) else {}
        message = str(response.get("message", "Ready"))
        answer = response.get("answer")
        text = answer if isinstance(answer, str) and answer.strip() else message
        self._append("Herizon", str(text))
        citations = response.get("citations") or []
        if citations:
            has_answer = isinstance(answer, str) and bool(answer.strip())
            formatted = _format_citations(citations, include_excerpt=not has_answer)
            if formatted:
                self._append("Sources", "\n".join(formatted))
        self._render_heads(response.get("heads") or {})
        self.state_label.setText(message)
        self._show_actions(response.get("actions") or [])

    def _show_actions(self, actions: list[Any]) -> None:
        self._clear_actions()
        for action in actions:
            if not isinstance(action, dict):
                continue
            action_id = action.get("id")
            label = action.get("label")
            if not action_id or not label:
                continue
            button = QPushButton(str(label))
            button.setToolTip("Click to run this action")
            button.clicked.connect(
                lambda checked=False, spec=dict(action): self._execute_action(spec)
            )
            self.actions_layout.addWidget(button)
        self.actions_frame.setVisible(self.actions_layout.count() > 0)

    def _execute_action(self, action: dict[str, Any]) -> None:
        if action.get("requires_confirmation"):
            answer = QMessageBox.question(
                self,
                "Confirm action",
                f"Run “{action.get('label', 'this action')}”?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        action_id = str(action.get("id", ""))
        if not action_id:
            return
        self.state_label.setText("Running selected action…")
        job_id = self._start_job(
            "action", lambda: self.controller.execute(action_id)
        )
        self._guarded_jobs[job_id] = self._generation

    def _job_done_action(self, result: Any, error: Any) -> None:
        if error:
            self.state_label.setText(f"Action failed: {error}")
            return
        payload = result if isinstance(result, dict) else {}
        self.state_label.setText(str(payload.get("message", payload.get("state", "Done"))))
        observed = payload.get("observed_text")
        if isinstance(observed, str) and observed:
            preview, truncated = _bounded_preview(observed)
            if truncated:
                preview += "\n… (preview truncated)"
            self._append("Observed output", preview)

    def _append(self, speaker: str, text: str) -> None:
        self.transcript.appendPlainText(f"{speaker}: {text}")

    def _clear_actions(self) -> None:
        while self.actions_layout.count():
            item = self.actions_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.bubble.hide()
        self._shutdown()
        event.accept()


def _format_mapping(value: Any) -> str:
    if isinstance(value, dict) and value:
        return "  ·  ".join(f"{key}: {item}" for key, item in value.items())
    if isinstance(value, (list, tuple)) and value:
        return "  ·  ".join(map(str, value))
    return "No head updates yet"


def _bounded_preview(value: str, limit: int = 6000) -> tuple[str, bool]:
    return (value[:limit], len(value) > limit)


def _format_citations(value: Any, *, include_excerpt: bool) -> list[str]:
    if isinstance(value, dict) or isinstance(value, str):
        citations = [value]
    elif isinstance(value, (list, tuple)):
        citations = list(value)
    else:
        return []
    formatted = []
    for citation in citations[:4]:
        if isinstance(citation, str):
            line = citation[:500]
            formatted.append(line + ("…" if len(citation) > 500 else ""))
            continue
        if not isinstance(citation, dict):
            citation = getattr(citation, "__dict__", {})
        path = citation.get("path") or citation.get("source_path") or citation.get("source")
        start = citation.get("line_start", citation.get("start"))
        end = citation.get("line_end", citation.get("end"))
        if path:
            location = str(path)
            if isinstance(start, int) and isinstance(end, int):
                location += f":{start}-{end}"
            elif isinstance(start, int):
                location += f":{start}"
        else:
            location = str(citation.get("title") or citation.get("label") or "Local source")
        if include_excerpt:
            excerpt = citation.get("excerpt", citation.get("text", ""))
            if isinstance(excerpt, str) and excerpt:
                excerpt, truncated = _bounded_preview(excerpt, 360)
                location += " — " + excerpt
                if truncated:
                    location += "…"
        formatted.append(location)
    if len(citations) > 4:
        formatted.append(f"… {len(citations) - 4} more sources")
    return formatted


def create_controller() -> Any:
    """Create the root-owned controller with the Linux image's fixed roots."""
    from li.os_controller import CommandCenter

    return CommandCenter(
        roots=[Path("/home/herizon/Documents"), Path("/opt/herizon/knowledge")],
        state_dir=Path.home() / ".local" / "state" / "herizon",
    )


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Herizon")
    bubble = DesktopBubble(create_controller())
    return app.exec()


_STYLE = """
QWidget#chatPanel { background: transparent; color: #e5edf3; font-family: 'Noto Sans', sans-serif; }
QFrame#sheet { background: #182630; border: 1px solid #344954; border-radius: 15px; }
QLabel#title { color: #f2f6f8; font-size: 19px; font-weight: 650; }
QLabel#subtitle { color: #a8bac4; font-size: 12px; }
QLabel#state { color: #76d4dc; padding: 7px 9px; background: #20343c; border-radius: 7px; }
QLabel#heads { color: #b7c8d0; padding: 3px 1px; }
QCheckBox { color: #d9e6eb; spacing: 7px; }
QCheckBox::indicator { width: 17px; height: 17px; }
QPlainTextEdit, QLineEdit { color: #e5edf3; background: #101a21; border: 1px solid #344954; border-radius: 8px; padding: 8px; selection-background-color: #177c88; }
QPushButton, QToolButton { color: #dae6ea; background: #263943; border: 1px solid #3a525d; border-radius: 7px; padding: 7px 10px; }
QPushButton:hover, QToolButton:hover { background: #304a55; }
QPushButton:focus, QToolButton:focus, QLineEdit:focus { border: 2px solid #64c5ce; }
QPushButton#send { color: #102126; background: #77d2d9; border: 0; font-weight: 650; }
QPushButton#send:disabled { color: #82949b; background: #344750; }
"""

_BUBBLE_STYLE = """
QToolButton#floatingBubble { color: #102126; background: #77d2d9; border: 2px solid #d4f5f4; border-radius: 18px; font-size: 14px; font-weight: 700; }
QToolButton#floatingBubble:hover { background: #8ee1e3; }
QToolButton#floatingBubble:focus { border: 3px solid #eefcfa; }
"""


if __name__ == "__main__":
    raise SystemExit(main())

