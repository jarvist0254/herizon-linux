"""Independent, unprivileged Herizon desktop client."""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QPoint, Qt, Signal, QSize
from PySide6.QtGui import QCloseEvent, QIcon, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget, QSizePolicy,
)

from li.desktop_position import (
    LauncherGeometryStore,
    clamp_to_screens,
    contain_panel,
    default_launcher_position,
    screens_from_rects,
)
from li.desktop_style import STYLE
from li.os_assistance_protocol import Proposal


class _JobSignals(QObject):
    done = Signal(int, str, object, object)


class _LauncherButton(QToolButton):
    """Detached launcher: pointer drag moves it, click toggles chat.

    A press followed by a release without meaningful pointer travel is a
    click. Travel beyond the drag threshold moves the top-level button and
    suppresses the click so a drag never toggles the chat panel.
    Arrow keys move the launcher; Home resets it to the default corner.
    Dragging or visibility never touches core enable/pause state.
    """

    dragFinished = Signal(int, int)
    moveRequested = Signal(int, int)
    resetRequested = Signal()
    _DRAG_THRESHOLD = 6

    def __init__(self, parent=None):
        super().__init__(parent)
        self._press_global: QPoint | None = None
        self._press_pos: QPoint | None = None
        self._dragging = False
        self._suppress_click = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def consume_suppressed_click(self) -> bool:
        suppressed = self._suppress_click
        self._suppress_click = False
        return suppressed

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPos()
            self._press_pos = self.pos()
            self._dragging = True
            self._suppress_click = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and self._press_global is not None and self._press_pos is not None:
            delta = event.globalPos() - self._press_global
            if not self._suppress_click and delta.manhattanLength() >= self._DRAG_THRESHOLD:
                self._suppress_click = True
            if self._suppress_click:
                self.move(self._press_pos + delta)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_drag = self._suppress_click
        self._dragging = False
        self._press_global = None
        self._press_pos = None
        super().mouseReleaseEvent(event)
        if was_drag:
            self.dragFinished.emit(self.x(), self.y())

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        step = 20 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 10
        if key == Qt.Key.Key_Left:
            self.moveRequested.emit(-step, 0)
            event.accept()
        elif key == Qt.Key.Key_Right:
            self.moveRequested.emit(step, 0)
            event.accept()
        elif key == Qt.Key.Key_Up:
            self.moveRequested.emit(0, -step)
            event.accept()
        elif key == Qt.Key.Key_Down:
            self.moveRequested.emit(0, step)
            event.accept()
        elif key == Qt.Key.Key_Home:
            self.resetRequested.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class DesktopBubble(QWidget):
    """A chat-window client; visibility never owns the assistance service."""

    def __init__(self, controller: Any, parent: QWidget | None = None, state_dir=None):
        super().__init__(parent)
        self.controller = controller
        explicit = Path(state_dir) if state_dir is not None else None
        inherited = getattr(getattr(controller, "preferences", None), "state_dir", None)
        try:
            resolved = explicit if explicit is not None else (Path(inherited) if inherited is not None else None)
        except (TypeError, ValueError):
            resolved = None
        self._geometry = LauncherGeometryStore(resolved)
        self._enabled = False
        self._core_enabled = True
        self._privacy_paused = False
        self._chat_show = True
        self._retain_conversations = True
        self._retain_receipts = True
        self._status_pending = True
        self._generation = 0
        self._next_job = 0
        self._show_head_details = False
        self._last_heads: dict[str, Any] = {}
        self._active_request: int | None = None
        self._inflight_request: int | None = None
        self._closed = False
        self._retry_pending = False
        self._signals: dict[int, _JobSignals] = {}

        self.setWindowTitle("Herizon")
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setObjectName("chatPanel")
        self.resize(430, 590)
        self._panel_min_size = (400, 440)
        self.setMinimumSize(*self._panel_min_size)
        self.setMaximumWidth(470)
        self.setStyleSheet(STYLE)
        self._build_panel()

        self.bubble = _LauncherButton()
        self.bubble.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._brand_icon = QIcon.fromTheme("herizon-logo")
        if not self._brand_icon.isNull():
            self.bubble.setIcon(self._brand_icon)
            self.bubble.setIconSize(QSize(28, 28))
        self.bubble.setText("Chat")
        self.bubble.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.bubble.setAccessibleName("Open Herizon chat")
        self.bubble.setToolTip("Open or hide Herizon chat")
        self.bubble.setWindowTitle("Herizon chat")
        self.bubble.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
                                   | Qt.WindowType.FramelessWindowHint)
        self.bubble.setFixedSize(104, 48)
        self.bubble.setObjectName("floatingBubble")
        self.bubble.setStyleSheet(
            "QToolButton#floatingBubble{color:#102126;background:#79d4d9;border:2px solid #d4f5f4;"
            "border-radius:17px;font-weight:650;padding:5px}"
            "QToolButton#floatingBubble:focus{border:3px solid #102126}"
        )
        self.bubble.setToolTip("Open or hide Herizon chat. Drag to move; arrow keys move, Home resets.")
        self.bubble.clicked.connect(self._launcher_activated)
        self.bubble.dragFinished.connect(self._launcher_dragged)
        self.bubble.moveRequested.connect(self.move_launcher_by)
        self.bubble.resetRequested.connect(self.reset_launcher_position)

        app = QApplication.instance()
        self._placement_screen = None
        self._subscribed_screens = []
        if app is not None:
            app.primaryScreenChanged.connect(self._screen_changed)
            # A secondary screen carrying the panel can disappear while the
            # primary is unchanged, which primaryScreenChanged never reports.
            for topology_signal in ("screenAdded", "screenRemoved"):
                try:
                    getattr(app, topology_signal).connect(self._topology_changed)
                except (AttributeError, RuntimeError, TypeError):
                    pass
            app.aboutToQuit.connect(self._request_client_close)
        self._screen_changed(QApplication.primaryScreen())
        self.bubble.show()
        self.hide()
        self._history_loaded = False
        self._history_retry_requested = False
        self._start_job("initialize", self._initial_status)

    def _initial_status(self):
        status=self.controller.status()
        history=getattr(self.controller,'history',None)
        if (isinstance(status, dict) and status.get('retain_conversations', True)
                and callable(history)):
            status={**status,'conversation':history()}
        return status

    def _build_panel(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)
        self._panel_scroll = QScrollArea()
        self._panel_scroll.setObjectName("panelScroll")
        self._panel_scroll.setWidgetResizable(True)
        self._panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._panel_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        outer.addWidget(self._panel_scroll)
        sheet = QFrame()
        sheet.setObjectName("sheet")
        self._panel_scroll.setWidget(sheet)
        layout = QVBoxLayout(sheet)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        header = QVBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(0)
        title = QLabel("Herizon")
        title.setObjectName("title")
        subtitle = QLabel("Help with your desktop")
        subtitle.setObjectName("subtitle")
        # The header must compress on narrow panels: the titles wrap instead
        # of forcing the sheet's minimum wider than the viewport, which would
        # push the input row and actions behind a horizontal scrollbar.
        for label in (title, subtitle):
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        self.privacy_button = QToolButton()
        self.privacy_button.setText("Settings")
        self.privacy_button.setAccessibleName("Herizon privacy and desktop settings")
        self.privacy_button.setToolTip("Choose privacy settings or preview terminal and appearance integration")
        self.privacy_button.clicked.connect(self._open_privacy_settings)
        controls_row = QHBoxLayout()
        controls_row.addWidget(self.privacy_button)
        self.details_toggle = QCheckBox("Details")
        self.details_toggle.setAccessibleName("Show technical details")
        self.details_toggle.setChecked(False)
        self.details_toggle.toggled.connect(self._toggle_details)
        controls_row.addWidget(self.details_toggle)
        hide_button = QToolButton()
        hide_button.setText("Hide window")
        hide_button.setAccessibleName("Hide Herizon chat window")
        hide_button.setToolTip("Hide this chat window; local assistance keeps running. "
                               "Use the Chat launcher to open it again.")
        hide_button.clicked.connect(self._hide_panel)
        header.addLayout(controls_row)
        hide_row = QHBoxLayout()
        hide_row.addStretch(1)
        hide_row.addWidget(hide_button)
        header.addLayout(hide_row)
        layout.addLayout(header)

        preferences = QVBoxLayout()
        self.chat_show_toggle = QCheckBox("Show chat bubble")
        self.chat_show_toggle.setAccessibleName("Show chat bubble")
        self.chat_show_toggle.setChecked(True)
        self.chat_show_toggle.toggled.connect(self._set_chat_show)
        preferences.addWidget(self.chat_show_toggle)
        self.pause_toggle = QCheckBox("Pause assistance")
        self.pause_toggle.setAccessibleName("Pause local assistance")
        self.pause_toggle.setToolTip("Pause local assistance while keeping this window available")
        self.pause_toggle.setChecked(False)
        self.pause_toggle.toggled.connect(self._set_paused)
        preferences.addWidget(self.pause_toggle)
        layout.addLayout(preferences)
        self.enable_core_button = QPushButton("Resume local assistance")
        self.enable_core_button.setObjectName("resumeCore")
        self.enable_core_button.clicked.connect(self._resume_core)
        self.enable_core_button.hide()
        layout.addWidget(self.enable_core_button)

        self.retry_button = QPushButton("Retry")
        self.retry_button.setObjectName("retryStatus")
        self.retry_button.setAccessibleName("Retry checking local assistance status")
        self.retry_button.setAccessibleDescription("Check local assistance status again")
        self.retry_button.setToolTip("Check if local assistance is now ready")
        self.retry_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.retry_button.clicked.connect(self._retry_status)
        self.retry_button.hide()
        layout.addWidget(self.retry_button)

        self.state_label = QLabel("Checking local status…")
        self.state_label.setObjectName("state")
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)
        self.heads_label = QLabel("")
        self.heads_label.setObjectName("heads")
        self.heads_label.setTextFormat(Qt.TextFormat.PlainText)
        self.heads_label.setWordWrap(True)
        self.heads_label.hide()
        layout.addWidget(self.heads_label)
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setAccessibleName("Conversation with Herizon")
        self.transcript.setPlaceholderText("Ask about your desktop or local files…")
        self.transcript.setMinimumHeight(220)
        self.transcript.document().setDocumentMargin(10)
        layout.addWidget(self.transcript, 1)
        self.actions_frame = QWidget()
        self.actions_layout = QVBoxLayout(self.actions_frame)
        self.actions_layout.setContentsMargins(0, 4, 0, 4)
        self.actions_layout.setSpacing(8)
        layout.addWidget(self.actions_frame)
        self.actions_frame.hide()
        entry_row = QHBoxLayout()
        entry_row.setSpacing(8)
        self.entry = QLineEdit()
        self.entry.setAccessibleName("Message Herizon")
        self.entry.setPlaceholderText("Ask about your desktop…")
        self.entry.setMaxLength(4000)
        self.entry.returnPressed.connect(self._send)
        entry_row.addWidget(self.entry, 1)
        self.send_button = QPushButton("Send")
        self.send_button.setObjectName("send")
        self.send_button.setAccessibleName("Send message")
        self.send_button.clicked.connect(self._send)
        entry_row.addWidget(self.send_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setAccessibleName("Cancel request")
        self.cancel_button.clicked.connect(self._cancel_request)
        self.cancel_button.hide()
        entry_row.addWidget(self.cancel_button)
        layout.addLayout(entry_row)

    def _screen_changed(self, screen) -> None:
        self._placement_screen = screen
        self._resubscribe_screens()
        if screen is not None:
            self._place_windows()

    def _topology_changed(self, *_args) -> None:
        self._resubscribe_screens()
        self._place_windows()

    def _resubscribe_screens(self) -> None:
        # Disconnect-then-reconnect keeps exactly one subscription per live
        # screen: no duplicates across repeated topology events, no callbacks
        # left on removed screens, and no touches of deleted QObjects.
        for old in self._subscribed_screens:
            for name in ("availableGeometryChanged", "geometryChanged"):
                try:
                    getattr(old, name).disconnect(self._place_windows)
                except (AttributeError, RuntimeError, TypeError):
                    pass
        self._subscribed_screens = []
        candidates = []
        if self._placement_screen is not None:
            candidates.append(self._placement_screen)
        try:
            candidates.extend(QApplication.screens())
        except (AttributeError, RuntimeError):
            pass
        seen = set()
        for screen in candidates:
            if screen is None or id(screen) in seen:
                continue
            seen.add(id(screen))
            try:
                screen.availableGeometry()
                screen.availableGeometryChanged.connect(self._place_windows)
                screen.geometryChanged.connect(self._place_windows)
            except (AttributeError, RuntimeError, TypeError):
                continue
            self._subscribed_screens.append(screen)

    def _screens(self):
        try:
            primary = QApplication.primaryScreen()
        except (AttributeError, RuntimeError):
            primary = None
        try:
            others = list(QApplication.screens())
        except (AttributeError, RuntimeError):
            others = []
        ordered = ([primary] if primary is not None else [])
        ordered.extend(screen for screen in others if screen is not primary)
        geometries = []
        for screen in ordered:
            try:
                geometry = screen.availableGeometry()
            except (AttributeError, RuntimeError):
                continue
            geometries.append((geometry.x(), geometry.y(), geometry.width(), geometry.height()))
        return screens_from_rects([item for item in geometries if item[2] > 0 and item[3] > 0])

    def _launcher_activated(self) -> None:
        if self.bubble.consume_suppressed_click():
            return
        self.toggle_panel()

    def _launcher_dragged(self, x: int, y: int) -> None:
        clamped = clamp_to_screens(x, y, self.bubble.width(), self.bubble.height(), self._screens())
        if (clamped[0], clamped[1]) != (x, y):
            self.bubble.move(*clamped)
        self._geometry.save(*clamped)

    def move_launcher_by(self, dx: int, dy: int) -> None:
        if self._closed:
            return
        target = (self.bubble.x() + int(dx), self.bubble.y() + int(dy))
        clamped = clamp_to_screens(target[0], target[1],
                                   self.bubble.width(), self.bubble.height(), self._screens())
        self.bubble.move(*clamped)
        self._geometry.save(*clamped)

    def reset_launcher_position(self) -> None:
        if self._closed:
            return
        self._geometry.reset()
        self._place_windows(prefer_saved=False)

    def _place_windows(self, *_args, prefer_saved: bool = True) -> None:
        screens = self._screens()
        if not screens:
            return
        # The fixed widget minimum would otherwise keep the outer panel larger
        # than a tiny available screen even after contain_panel shrinks the
        # target rectangle. Adapt the minimum to the smallest available screen
        # so the panel can be truly contained and scrolled; the normal usable
        # minimum is restored as soon as the screens allow it again.
        fit_width = min((screen.width for screen in screens), default=self._panel_min_size[0])
        fit_height = min((screen.height for screen in screens), default=self._panel_min_size[1])
        self.setMinimumSize(min(self._panel_min_size[0], fit_width),
                            min(self._panel_min_size[1], fit_height))
        launcher_size = (self.bubble.width() or 104, self.bubble.height() or 48)
        saved = self._geometry.load() if prefer_saved else None
        if saved is not None:
            placed = clamp_to_screens(saved[0], saved[1], *launcher_size, screens)
            self.bubble.move(*placed)
        else:
            placed = default_launcher_position(*launcher_size, screens)
            self.bubble.move(*placed)
        panel_size = (max(self.width(), self.minimumWidth()),
                      max(self.height(), self.minimumHeight()))
        if self.isVisible():
            contained = contain_panel(self.x(), self.y(), *panel_size, screens)
        else:
            primary = screens[0]
            margin = 16
            hidden = (primary.x + primary.width - panel_size[0] - margin,
                      primary.y + primary.height - panel_size[1] - launcher_size[1] - margin - 8)
            contained = contain_panel(hidden[0], hidden[1], *panel_size, screens)
        if (contained[2], contained[3]) != panel_size:
            self.resize(contained[2], contained[3])
        if (contained[0], contained[1]) != (self.x(), self.y()):
            self.move(contained[0], contained[1])

    def toggle_panel(self) -> None:
        if self._closed:
            return
        if self.isVisible():
            self._history_retry_requested = False
            self._hide_panel()
            return
        self._place_windows()
        self.show()
        self.raise_()
        self.activateWindow()
        self.entry.setFocus(Qt.FocusReason.OtherFocusReason)
        if self._retain_conversations and not self._history_loaded:
            if self._status_pending:
                # Reuse the in-flight load. If it proves unavailable, this
                # open gesture authorizes exactly one follow-up attempt.
                self._history_retry_requested = True
            else:
                self._queue_initialize()

    def _hide_panel(self) -> None:
        self.hide()

    def _start_job(self, kind: str, operation: Callable[[], Any]) -> int:
        self._next_job += 1
        job_id = self._next_job
        signals = _JobSignals(self)
        signals.done.connect(self._job_done)
        self._signals[job_id] = signals
        def run():
            try:
                res = operation()
                try:
                    signals.done.emit(job_id, kind, res, None)
                except (RuntimeError, AttributeError):
                    pass
            except Exception as exc:
                try:
                    signals.done.emit(job_id, kind, None, str(exc))
                except (RuntimeError, AttributeError):
                    pass
        threading.Thread(target=run, name=f"Herizon-{kind}-{job_id}", daemon=True).start()
        return job_id

    def _queue_initialize(self, operation: Callable[[], Any] | None = None) -> bool:
        if self._closed or self._status_pending:
            return False
        self._status_pending = True
        self._start_job("initialize", operation or self._initial_status)
        return True

    def _retry_history_for_open_panel(self) -> None:
        if self._history_loaded or not self._retain_conversations:
            self._history_retry_requested = False
            return
        if self._history_retry_requested and self.isVisible() and not self._closed:
            self._history_retry_requested = False
            self._queue_initialize()

    def _set_chat_show(self, visible: bool) -> None:
        self._start_job("chat_show", lambda: self.controller.set_chat_show(bool(visible)))

    def _set_paused(self, paused: bool) -> None:
        self._generation += 1
        if paused:
            self._enabled = False
            self._active_request = None
            self._start_job("cancel", self.controller.cancel_pending)
            self.state_label.setText("Pausing local assistance…")
        else:
            self.state_label.setText("Resuming local assistance…")
        self._start_job("paused", lambda: self.controller.set_paused(bool(paused)))
        self._refresh_controls()

    def _resume_core(self) -> None:
        self.enable_core_button.setEnabled(False)
        self.state_label.setText("Resuming local assistance…")
        self._start_job("core", lambda: self.controller.set_ai_enabled(True))

    def _retry_status(self) -> None:
        if self._closed or self._retry_pending:
            return
        self._retry_pending = True
        self.retry_button.setEnabled(False)
        self.state_label.setText("Checking local assistance…")
        retry_op = getattr(self.controller, "retry_status", None)
        if not callable(retry_op):
            retry_op = self.controller.status
        self._start_job("retry", retry_op)

    def _send(self) -> None:
        text = self.entry.text().strip()
        if not text or not self._enabled or self._inflight_request is not None or self._closed:
            if text and not self._enabled:
                self.state_label.setText("Local assistance is paused or unavailable")
            return
        self.entry.clear()
        self._append("You", text)
        self.state_label.setText("Working locally…")
        self.cancel_button.show()
        self.send_button.hide()
        generation = self._generation
        job = self._start_job("request", lambda: self.controller.request(text))
        self._active_request = self._inflight_request = job
        self._request_generation = generation
        self._refresh_controls()

    def _cancel_request(self) -> None:
        if self._active_request is None:
            return
        self._generation += 1
        self._active_request = None
        self._start_job("cancel", self.controller.cancel_pending)
        self._append("Herizon", "Cancelled. Any late reply will be discarded.")
        self.state_label.setText("Cancelled · waiting for the local request to finish")
        self._refresh_controls()

    def _refresh_controls(self) -> None:
        can_send = self._enabled and self._inflight_request is None and not self._closed
        self.entry.setEnabled(can_send)
        self.send_button.setEnabled(can_send)
        self.send_button.setVisible(self._active_request is None)
        self.cancel_button.setVisible(self._active_request is not None)

    def _job_done(self, job_id: int, kind: str, result: Any, error: Any) -> None:
        self._signals.pop(job_id, None)
        if self._closed:
            return
        if kind == "request":
            if job_id == self._inflight_request:
                self._inflight_request = None
            if job_id != self._active_request:
                self._refresh_controls()
                return
            self._active_request = None
            self._refresh_controls()
            if getattr(self, "_request_generation", -1) != self._generation:
                return
            if error:
                self.state_label.setText(f"Request failed: {error}")
                self._append("Herizon", f"Request failed: {error}")
            else:
                self._show_response(result)
            return
        if kind == "initialize":
            self._status_pending = False
            if error:
                self._enabled = False
                self.state_label.setText("Local assistance is unavailable. Your saved choices are unchanged.")
                self.retry_button.setVisible(False)
                self._refresh_controls()
                self._retry_history_for_open_panel()
                return
            self._apply_status(result)
            if (not self._history_loaded and isinstance(result, dict)
                    and 'conversation' in result and self._retain_conversations):
                conversation = result.get('conversation')
                if isinstance(conversation, list):
                    for row in conversation[:64]:
                        if (isinstance(row, dict) and isinstance(row.get('speaker'), str)
                                and isinstance(row.get('text'), str)):
                            self._append(row['speaker'], row['text'])
                    self._history_loaded = True
                else:
                    self.state_label.setText(
                        "Saved conversations are temporarily unavailable. Open chat to retry."
                    )
            self._retry_history_for_open_panel()
        elif kind == "retry":
            self._retry_pending = False
            if error:
                self.state_label.setText("Local assistance is unavailable. Your saved choices are unchanged.")
                self.retry_button.setEnabled(True)
                self._refresh_controls()
                return
            self._apply_status(result)
        elif kind in {"chat_show", "paused", "core"}:
            if error:
                self.state_label.setText(f"Choice could not be applied: {error}")
                self._revert_choice_controls()
                self._queue_initialize(self.controller.status)
                return
            self._apply_status(result)
        elif kind == "action":
            if error:
                self.state_label.setText(f"Action failed: {error}")
            else:
                payload = result if isinstance(result, dict) else {}
                self.state_label.setText(str(payload.get("message", payload.get("state", "Done"))))
                receipt = payload.get("receipt")
                if isinstance(receipt, dict):
                    self._append("Action receipt", str(receipt.get("state", "uncertain")))

    def _apply_status(self, result: Any) -> None:
        status = result if isinstance(result, dict) else {}
        self._core_enabled = bool(status.get("core_enabled", True))
        self._privacy_paused = bool(status.get("privacy_paused", False))
        self._chat_show = bool(status.get("chat_show", True))
        self._retain_conversations = bool(status.get("retain_conversations", True))
        self._retain_receipts = bool(status.get("retain_receipts", True))
        self._enabled = bool(status.get("ai_enabled", self._core_enabled and not self._privacy_paused))
        self._set_checkbox(self.chat_show_toggle, self._chat_show)
        self._set_checkbox(self.pause_toggle, self._privacy_paused)
        self.bubble.setVisible(self._chat_show)
        self.enable_core_button.setVisible(not self._core_enabled)
        self.enable_core_button.setEnabled(True)

        retry_available = bool(status.get("retry_available", False))
        cause = status.get("availability_cause")
        if cause in {"permission_denied", "session_affinity_unavailable", "protocol_error"}:
            retry_available = False
        if not self._closed:
            self.retry_button.setVisible(retry_available)
            if not self._retry_pending:
                self.retry_button.setEnabled(True)

        if self._enabled:
            message = str(status.get("message") or "Ready to help on this desktop")
        elif self._privacy_paused:
            message = "Assistance is paused"
        elif not self._core_enabled:
            message = "Local assistance is turned off"
        else:
            message = str(status.get("message") or "Local assistance is unavailable. Your saved choices are unchanged.")
        self.state_label.setText(message)
        self._render_heads(status.get("heads", {}))
        self._refresh_controls()

    def _revert_choice_controls(self) -> None:
        """Restore controls to the last persisted-confirmed values.

        A failed save must not leave the chat-visibility or pause checkboxes
        showing a choice the store never recorded. The follow-up status
        refresh can itself be unavailable, so the known store values are
        applied here first (same contract as the onboarding lane's fix).
        """
        self._set_checkbox(self.chat_show_toggle, self._chat_show)
        self._set_checkbox(self.pause_toggle, self._privacy_paused)
        self._enabled = self._core_enabled and not self._privacy_paused
        self.bubble.setVisible(self._chat_show)
        self.enable_core_button.setVisible(not self._core_enabled)
        self.enable_core_button.setEnabled(True)
        self.retry_button.setVisible(False)
        self._refresh_controls()

    def _open_privacy_settings(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Herizon settings")
        dialog.setModal(True)
        layout = QVBoxLayout(dialog)
        description = QLabel(
            "Choose whether completed conversations and action receipts are saved. "
            "Unresolved action receipts are always kept for recovery."
        )
        description.setWordWrap(True)
        description.setAccessibleName("Privacy settings explanation")
        layout.addWidget(description)
        conversations = QCheckBox("Save completed conversations")
        conversations.setObjectName("retainConversations")
        conversations.setAccessibleName("Save completed conversations")
        conversations.setChecked(self._retain_conversations)
        layout.addWidget(conversations)
        receipts = QCheckBox("Retain completed action receipts")
        receipts.setObjectName("retainReceipts")
        receipts.setAccessibleName("Retain completed action receipts")
        receipts.setChecked(self._retain_receipts)
        layout.addWidget(receipts)
        desktop_settings = QPushButton("Terminal and appearance…")
        desktop_settings.setObjectName("desktopIntegrationSettings")
        desktop_settings.setAccessibleName("Preview terminal and appearance settings")
        desktop_settings.setAutoDefault(False)
        desktop_settings.clicked.connect(lambda: self._open_desktop_settings(dialog))
        layout.addWidget(desktop_settings)
        voice_settings = QPushButton("Voice and audio availability…")
        voice_settings.setObjectName("voiceAvailabilitySettings")
        voice_settings.setAccessibleName("View voice and audio availability")
        voice_settings.setAutoDefault(False)
        voice_settings.clicked.connect(lambda: self._open_voice_availability(dialog))
        layout.addWidget(voice_settings)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel
        )
        layout.addWidget(buttons)
        apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        apply_button.setAutoDefault(True)
        apply_button.setDefault(False)
        cancel_button.setAutoDefault(False)
        cancel_button.setDefault(True)

        def prefer_apply_after_change(_state: int) -> None:
            apply_button.setDefault(True)
            cancel_button.setDefault(False)

        conversations.stateChanged.connect(prefer_apply_after_change)
        receipts.stateChanged.connect(prefer_apply_after_change)
        self._last_privacy_dialog_text = description.text()

        def apply_choices() -> None:
            retain_conversations = conversations.isChecked()
            retain_receipts = receipts.isChecked()
            try:
                self.controller.set_retention_choices(retain_conversations, retain_receipts)
            except Exception as exc:
                try:
                    current = self.controller.status()
                    if isinstance(current, dict):
                        self._apply_status(current)
                except Exception:
                    pass
                self._set_checkbox(conversations, self._retain_conversations)
                self._set_checkbox(receipts, self._retain_receipts)
                if not self._retain_conversations:
                    self.transcript.clear()
                self.state_label.setText(f"Privacy choices could not be saved ({type(exc).__name__})")
                return
            self._retain_conversations = retain_conversations
            self._retain_receipts = retain_receipts
            self._history_loaded = False
            if not retain_conversations:
                # Old bytes remain available for an explicit future choice, but
                # a now-disabled retention preference must not keep displaying them.
                self.transcript.clear()
            self.state_label.setText("Privacy choices saved")
            dialog.accept()

        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(apply_choices)
        buttons.rejected.connect(dialog.reject)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _open_desktop_settings(self, parent=None) -> None:
        from li.assistance_integration_ui import IntegrationDialog
        dialog = IntegrationDialog(parent if parent is not None else self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _open_voice_availability(self, parent=None) -> None:
        from li.voice_availability_ui import VoiceAvailabilityDialog

        dialog = VoiceAvailabilityDialog(parent if parent is not None else self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    @staticmethod
    def _set_checkbox(widget: QCheckBox, checked: bool) -> None:
        widget.blockSignals(True)
        widget.setChecked(checked)
        widget.blockSignals(False)

    def _toggle_details(self, enabled: bool) -> None:
        self._show_head_details = bool(enabled)
        self.heads_label.setVisible(self._show_head_details)
        self._render_heads(self._last_heads)

    def _render_heads(self, heads: Any) -> None:
        self._last_heads = heads if isinstance(heads, dict) else {}
        if self._show_head_details:
            self.heads_label.setText("Technical details · " + _format_mapping(self._last_heads))

    def _show_response(self, result: Any) -> None:
        response = result if isinstance(result, dict) else {}
        answer = response.get("answer")
        message = str(response.get("message", "Ready"))
        self._append("Herizon", answer.strip() if isinstance(answer, str) and answer.strip() else message)
        citations = _format_citations(response.get("citations") or [], include_excerpt=not (isinstance(answer, str) and bool(answer.strip())))
        if citations:
            self._append("Sources", "\n".join(citations))
        self._render_heads(response.get("heads") or {})
        self.state_label.setText(message)
        self._show_actions(response.get("actions") or [])

    def _show_actions(self, actions: list[Any]) -> None:
        self._clear_actions()
        for action in actions:
            if not isinstance(action, dict):
                continue
            label = action.get("label") or "Review action"
            label = str(label).strip() or "Review action"
            raw = action.get("proposal", action)
            try:
                proposal = _proposal_from_value(raw)
            except (TypeError, ValueError, KeyError):
                continue
            visible_label = label if len(label) <= 21 else label[:20].rstrip() + "…"
            button = QPushButton(visible_label)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(0)
            button.setToolTip(label)
            button.setAccessibleName(f"Review proposed action: {label}")
            button.clicked.connect(lambda checked=False, item=proposal: self._confirm_action(item))
            self.actions_layout.addWidget(button)
        self.actions_frame.setVisible(self.actions_layout.count() > 0)

    def _confirm_action(self, proposal: Proposal) -> None:
        from li.assistance_chooser import AssistanceChooser
        if not AssistanceChooser(self).confirm(proposal):
            cancel=getattr(self.controller,'cancel_proposal',None)
            if callable(cancel):
                self._start_job('preview_cancel',lambda:cancel(proposal.proposal_id))
            self._clear_actions()
            self.state_label.setText('Action review cancelled')
            return
        self.state_label.setText("Running the selected action…")
        self._start_job("action", lambda: self.controller.execute(proposal.proposal_id))

    def _append(self, speaker: str, text: str) -> None:
        body = str(text).strip()
        if self.transcript.toPlainText():
            self.transcript.appendPlainText("")
        self.transcript.appendPlainText(f"{speaker}: {body}")

    def _clear_actions(self) -> None:
        while self.actions_layout.count():
            item = self.actions_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.actions_frame.hide()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.bubble.hide()
        self._closed = True
        self._retry_pending = False
        self._active_request = None
        self._generation += 1
        self.retry_button.hide()
        self._refresh_controls()
        self._request_client_close()
        event.accept()

    def _request_client_close(self) -> None:
        if getattr(self, "_client_close_requested", False):
            return
        self._client_close_requested = True
        close = getattr(self.controller, "close", None)
        if callable(close):
            threading.Thread(target=close, daemon=True, name="Herizon-client-close").start()


def _proposal_from_value(value: Any) -> Proposal:
    if isinstance(value, Proposal):
        return value
    from li.assistance_search import decode_proposal
    return decode_proposal(value)


def _format_mapping(value: Any) -> str:
    return "  ·  ".join(f"{key}: {item}" for key, item in value.items()) if isinstance(value, dict) and value else "No technical updates yet"


def _bounded_preview(value: str, limit: int = 6000) -> tuple[str, bool]:
    return value[:limit], len(value) > limit


def _format_citations(value: Any, *, include_excerpt: bool) -> list[str]:
    if isinstance(value, (dict, str)):
        citations = [value]
    elif isinstance(value, (list, tuple)):
        citations = list(value)
    else:
        return []
    result = []
    for citation in citations[:4]:
        if isinstance(citation, str):
            result.append(citation[:500] + ("…" if len(citation) > 500 else ""))
            continue
        if not isinstance(citation, dict):
            citation = getattr(citation, "__dict__", {})
        path = citation.get("path") or citation.get("relative_path") or citation.get("source_path") or citation.get("source")
        start, end = citation.get("line_start", citation.get("start")), citation.get("line_end", citation.get("end"))
        location = str(path or citation.get("title") or citation.get("label") or "Local source")
        if isinstance(start, int):
            location += f":{start}" + (f"-{end}" if isinstance(end, int) else "")
        if include_excerpt:
            excerpt = citation.get("excerpt", citation.get("text", ""))
            if isinstance(excerpt, str) and excerpt:
                preview, truncated = _bounded_preview(excerpt, 360)
                location += " — " + preview + ("…" if truncated else "")
        result.append(location)
    if len(citations) > 4:
        result.append(f"… {len(citations) - 4} more sources")
    return result


def create_controller() -> Any:
    """Create only an IPC client; roots are registered elsewhere by the user."""
    from li.os_controller import CommandCenter
    state_home = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return CommandCenter(roots=[], state_dir=state_home / "herizon")


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Herizon")
    bubble = DesktopBubble(create_controller())
    bubble.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
