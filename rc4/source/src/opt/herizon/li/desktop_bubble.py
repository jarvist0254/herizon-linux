"""Independent, unprivileged Herizon desktop client."""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QPoint, Qt, Signal, QSize, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QTextCharFormat, QTextCursor, QCloseEvent, QIcon, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QMenu, QScrollArea, QToolButton, QVBoxLayout, QWidget, QSizePolicy,
)

from li.desktop_position import (
    LauncherGeometryStore,
    clamp_to_screens,
    contain_panel,
    default_launcher_position,
    screens_from_rects,
)
from li.desktop_style import STYLE, current_bubble_style, current_style, detect_theme_mode
from li.os_assistance_protocol import Proposal

_ACTION_SKIPPED = object()
_HISTORY_SKIPPED = object()


def _valid_status(value: Any) -> bool:
    if not isinstance(value, dict) or value.get('service_state') not in (
            'available', 'unavailable', 'failed', 'stopped'):
        return False
    return all(type(value[name]) is bool for name in (
        'ai_enabled', 'core_enabled', 'privacy_paused', 'chat_show',
        'retain_conversations', 'retain_receipts') if name in value)


class _JobSignals(QObject):
    done = Signal(int, str, object, object)


class _Conversation(QPlainTextEdit):
    """The empty state paints directly into the transcript, never into its document."""
    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.document().isEmpty():
            return
        from PySide6.QtGui import QPainter, QLinearGradient, QPolygon, QPen, QPalette
        port = self.viewport()
        if port.height() < 96 or port.width() < 256:
            return
        light = self.palette().color(QPalette.ColorRole.Base).lightness() > 150
        painter = QPainter(port)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(port.width() // 2, port.height() // 2)
        if port.height() >= 180:
            sun = QLinearGradient(0, -62, 0, -10)
            sun.setColorAt(0, QColor("#ffca6d"))
            sun.setColorAt(1, QColor("#f16c24"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(sun)
            painter.drawChord(-31, -65, 62, 62, 0, 180 * 16)
            for color, ridge in (
                ("#497998", [(-92,0),(-51,-10),(-37,-8),(-12,-19),(24,0)]),
                ("#23526c", [(-46,0),(1,-11),(13,-8),(38,-23),(60,-10),(74,-9),(104,0)]),
                ("#16354d", [(-104,0),(-72,-5),(-58,-15),(-41,-11),(-31,-14),(9,0)])):
                painter.setBrush(QColor(color))
                painter.drawPolygon(QPolygon([QPoint(x, y - 34) for x, y in ridge]))
            painter.setPen(QPen(QColor("#bc6420" if light else "#ffaf65"), 1.5))
            for y, width in ((-33, 94), (-28, 19), (-23, 11), (-18, 4)):
                painter.drawLine(-width, y, width, y)
        font = self.font()
        font.setBold(True)
        font.setPixelSize(18)
        painter.setFont(font)
        painter.setPen(QColor("#102a36" if light else "#ebf4fa"))
        painter.drawText(-130, -6, 260, 28, Qt.AlignmentFlag.AlignCenter, "How can I help?")
        font.setPixelSize(12)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor("#475e69" if light else "#adc1cd"))
        painter.drawText(-135, 24, 270, 22, Qt.AlignmentFlag.AlignCenter, "Ask about your desktop or local files.")
        painter.end()


class _Composer(QPlainTextEdit):
    returnPressed = Signal()

    def __init__(self):
        super().__init__()
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(1)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)
        self._fit()

    def _fit(self, *_):
        lines = min(3, max(1, self.document().lineCount()))
        self.setFixedHeight(lines * self.fontMetrics().lineSpacing() + 24)

    def text(self):
        return self.toPlainText()

    def setText(self, value):
        self.setPlainText(value[:4000])

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.insertPlainText("\n")
            else:
                self.returnPressed.emit()
            return
        super().keyPressEvent(event)


class _InfoLabel(QLabel):
    """Bound long service messages without losing keyboard access to the full text."""
    def __init__(self, text):
        super().__init__()
        self.revision = 0
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def setText(self, text):
        self.revision += 1
        self._full = text
        self.setAccessibleName(text)
        self._fit()

    def _fit(self):
        short = self.fontMetrics().elidedText(" ".join(self._full.split()), Qt.TextElideMode.ElideRight,
                                             max(1, self.width() - 8))
        super().setText(short)
        more = short != self._full
        self.setToolTip("Open full message" if more else "")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if more else Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if more else Qt.CursorShape.ArrowCursor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _expand(self):
        if self.toolTip():
            dialog = QDialog(self)
            dialog.setWindowTitle("Herizon")
            view = QPlainTextEdit()
            view.setPlainText(self._full)
            view.setReadOnly(True)
            QVBoxLayout(dialog).addWidget(view)
            dialog.exec()
            dialog.deleteLater()

    def mouseReleaseEvent(self, event):
        self._expand()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._expand()
        else:
            super().keyPressEvent(event)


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
    chat_delta = Signal(int,str)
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
        # Preference rollback must not turn an unavailable service back on.
        self._service_available = False
        self._status_ai_enabled = False
        self._service_message = "Local assistance is unavailable. Your saved choices are unchanged."
        self._service_status_revision = None
        self._core_enabled = True
        self._privacy_paused = False
        self._chat_show = True
        self._retain_conversations = False
        self._retain_receipts = False
        # The detached launcher should respect the persisted visibility choice
        # even while the asynchronous service status is still loading.
        try:
            initial = controller.preferences.load()
            for name in ('chat_show', 'privacy_paused', 'retain_conversations', 'retain_receipts'):
                value = getattr(initial, name, None)
                if type(value) is bool:
                    setattr(self, '_' + name, value)
        except (AttributeError, OSError, ValueError, TimeoutError):
            pass
        self._status_pending = True
        self._generation = 0
        self._next_job = 0
        self._latest_chat_show_job = 0
        self._chat_show_sequence = 0
        self._chat_show_write_lock = threading.Lock()
        self._latest_paused_job = 0
        self._paused_sequence = 0
        self._paused_write_lock = threading.Lock()
        self._latest_core_job = 0
        self._preference_epochs = {name: 0 for name in ('chat_show', 'privacy_paused',
            'retain_conversations', 'retain_receipts', 'core_enabled')}
        self._pending_preferences = {}
        self._preference_job_retry = {}
        self._deferred_preference_refresh = False
        self._history_epoch = 0
        self._history_initialize_job = None
        self._history_job = None
        self._history_pending = False
        self._history_local_generation = 0
        self._job_epochs = {}
        self._show_head_details = False
        self._last_heads: dict[str, Any] = {}
        self._action_reviews: list[tuple[str, str, Proposal]] = []
        self._action_review_generation = 0
        self._action_job_generations: dict[int, int] = {}
        self._action_job_cancel_epochs: dict[int, int] = {}
        self._proposal_cancel_epoch = 0
        self._preview_cancel_pending = False
        self._preview_cancel_job = 0
        self._preview_cancel_status_revision = 0
        self._active_request: int | None = None
        self._inflight_request: int | None = None
        self._closed = False
        self._retry_pending = False
        self._retry_unavailable = False
        self._latest_retry_job = 0
        self._startup_status_remaining = 12
        self._startup_status_timer = QTimer(self)
        self._startup_status_timer.setSingleShot(True)
        self._startup_status_timer.setInterval(1000)
        self._startup_status_timer.timeout.connect(self._probe_startup_status)
        self._signals: dict[int, _JobSignals] = {}

        self.setWindowTitle("Herizon")
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setObjectName("chatPanel")
        self.resize(430, 590)
        self._panel_min_size = (320, 320)
        self.setMinimumSize(*self._panel_min_size)
        self._theme_mode = detect_theme_mode()
        self.setStyleSheet(current_style())
        self._stream_start = None
        self._turn = 0
        self.chat_delta.connect(self._stream_delta, Qt.QueuedConnection)
        self._build_panel()

        self.bubble = _LauncherButton()
        # A delayed login launcher must leave typing in the active application.
        # An explicit open still focuses the chat input in toggle_panel().
        self.bubble.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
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
        self.bubble.setStyleSheet(current_bubble_style())
        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(2000)
        self._theme_timer.timeout.connect(self._sync_theme)
        self._theme_timer.start()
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
        app.aboutToQuit.connect(self._shutdown_client)
        self._screen_changed(QApplication.primaryScreen())
        self.bubble.setVisible(self._chat_show)
        self.hide()
        self._history_loaded = False
        self._history_retry_requested = False
        epoch, retry = self._history_epoch, self._latest_retry_job
        self._start_job("initialize", lambda: self._initial_status(history_epoch=epoch, retry_epoch=retry))

    def _initial_status(self, operation=None, *, history_epoch=None, retry_epoch=None):
        status=(operation or self.controller.status)()
        history=getattr(self.controller,'history',None)
        if (isinstance(status, dict) and status.get('retain_conversations', self._retain_conversations)
                and self._retain_conversations and not self._closed and
                history_epoch == self._history_epoch and retry_epoch == self._latest_retry_job and
                not self._retry_pending and callable(history)):
            status={**status,'conversation':history()}
        return status

    def _build_panel(self) -> None:
        from PySide6.QtCore import QProcess
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(5)
        header = QHBoxLayout()
        mark = QIcon.fromTheme("herizon-logo", QIcon("/usr/share/icons/hicolor/scalable/apps/herizon-logo.svg"))
        if not mark.isNull():
            logo = QLabel()
            logo.setPixmap(mark.pixmap(QSize(30, 30)))
            header.addWidget(logo)
        title = QLabel("Herizon")
        title.setObjectName("title")
        title.setStyleSheet("font-size:18px; margin:0")
        header.addWidget(title)
        divider = QFrame()
        divider.setFixedSize(1, 15)
        divider.setStyleSheet("background:#55717d")
        header.addSpacing(3)
        header.addWidget(divider)
        header.addSpacing(3)
        self.state_label = _InfoLabel("Checking local status…")
        self.state_label.setObjectName("state")
        self.state_label.setStyleSheet("QLabel {background:transparent; padding:0; font-size:12px;} QLabel:focus {border:1px solid #308f98}")
        header.addWidget(self.state_label, 1)
        self.menu_button = QToolButton()
        self.menu_button.setText("•••")
        self.menu_button.setAccessibleName("Herizon menu")
        self.menu_button.setToolTip("Herizon menu (Alt+M)")
        self.menu_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.setStyleSheet("QToolButton {padding:3px 7px; border-radius:10px;} QToolButton::menu-indicator {image:none}")
        menu = QMenu(self.menu_button)
        menu.setAccessibleName("Herizon menu")
        self.menu_button.setMenu(menu)
        self.menu_button.setShortcut("Alt+M")
        header.addWidget(self.menu_button)
        layout.addLayout(header)

        def command(text, handler, checked=None):
            action = menu.addAction(text)
            if checked is None:
                action.triggered.connect(lambda _checked=False: handler())
            else:
                action.setCheckable(True)
                action.setChecked(checked)
                action.toggled.connect(handler)
            return action

        from li.rc_widgets import VoiceTools, CommandPicker, show_help
        self.commands_action = command("Help / Commands", lambda: show_help(self))
        self.privacy_button = command("Settings", self._open_privacy_settings)
        self.details_toggle = command("Details", self._toggle_details, False)
        self.manual_header_button = command("Manual", self._open_user_manual)
        self.voice_button = command("Voice", lambda: QProcess.startDetached("/usr/bin/herizon-voice", []))
        self.voice_button.setObjectName("herizonVoice")
        self.voice_button.setEnabled(os.access("/usr/bin/herizon-voice", os.X_OK))
        self.sidecar_control_button = command("Sidecar control", self._open_sidecar_control_center)
        menu.addSeparator()
        self.chat_show_toggle = command("Show chat bubble", self._set_chat_show, self._chat_show)
        self.pause_toggle = command("Pause assistance", self._set_paused, self._privacy_paused)
        self.hide_action = command("Hide window", self._hide_panel)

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

        self.heads_label = _InfoLabel("")
        self.heads_label.setObjectName("heads")
        self.heads_label.setTextFormat(Qt.TextFormat.PlainText)
        self.heads_label.hide()
        layout.addWidget(self.heads_label)
        self.transcript = _Conversation()
        self.transcript.setReadOnly(True)
        # Qt may reflow the last blocks after showing the vertical scrollbar.
        self._tail_position = None
        self._tail_timer = QTimer(self)
        self._tail_timer.setSingleShot(True)
        self._tail_timer.timeout.connect(self._settle_tail)
        self.transcript.verticalScrollBar().rangeChanged.connect(self._tail_range_changed)
        self.transcript.setAccessibleName("Conversation with Herizon")
        self.transcript.setAccessibleDescription("Ask about your desktop or local files.")
        self.transcript.setMinimumSize(0, 48)
        self.transcript.setTabChangesFocus(True)
        self.transcript.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.transcript.setStyleSheet("QPlainTextEdit {padding:1px;}")
        self.transcript.document().setDocumentMargin(13)
        layout.addWidget(self.transcript, 1)
        self.actions_frame = QWidget()
        self.actions_layout = QVBoxLayout(self.actions_frame)
        self.actions_layout.setContentsMargins(0, 4, 0, 4)
        self.actions_layout.setSpacing(8)
        layout.addWidget(self.actions_frame)
        self.actions_frame.hide()
        entry_row = QHBoxLayout()
        entry_row.setSpacing(8)
        self.entry = _Composer()
        self.entry.setAccessibleName("Message Herizon")
        self.entry.setAccessibleDescription("Herizon may make mistakes. Verify important answers. Type /goal to draft a project.")
        self.entry.setToolTip("Ask about your desktop, type /goal for a project or search GitHub. Verify important answers.")
        self.entry.setPlaceholderText("Message Herizon...")
        self.entry.setStyleSheet("QPlainTextEdit {padding:8px;}")
        self.entry._fit()
        self.entry.returnPressed.connect(self._send)
        self.entry.textChanged.connect(self._update_send_state)
        self.entry.setPlaceholderText("Message Herizon...   / commands")
        self.picker = CommandPicker(self.entry, self)
        layout.addWidget(self.picker)
        entry_row.addWidget(self.entry, 1)
        self.voice = VoiceTools(self)
        entry_row.addWidget(self.voice.button)
        from PySide6.QtGui import QShortcut, QKeySequence
        self._stop_audio = QShortcut(QKeySequence("Escape"),self)
        self._stop_audio.activated.connect(self._escape)
        self.send_button = QPushButton("Send")
        self.send_button.setObjectName("send")
        self.send_button.setAccessibleName("Send message")
        self.send_button.clicked.connect(self._send)
        self._update_send_state()
        entry_row.addWidget(self.send_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setAccessibleName("Cancel request")
        self.cancel_button.clicked.connect(self._cancel_request)
        self.cancel_button.hide()
        entry_row.addWidget(self.cancel_button)
        layout.addLayout(entry_row)
        layout.addWidget(self.voice.feedback)
        self.entry.setMinimumWidth(0)
        self.entry.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        notice = QLabel("Herizon may make mistakes. Check important answers.")
        notice.setObjectName("subtitle")
        notice.setStyleSheet("font-size:11px;")
        notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self._menu_theme()

    def _menu_theme(self):
        fg, bg = ("#13232c", "#ffffff") if self._theme_mode == "light" else ("#e5edf3", "#182630")
        self.send_button.setStyleSheet("QPushButton#send {padding:11px 16px; border-radius:10px;} QPushButton#send:focus {border:2px solid #36878f;}")
        self.menu_button.menu().setStyleSheet(
            f"QMenu {{color:{fg};background:{bg};border:1px solid #527581;padding:4px;}}"
            "QMenu::item {padding:6px 15px 6px 30px;} QMenu::item:selected {background:#116775;color:white;}"
            "QMenu::separator {height:1px;background:#527581;margin:4px;}"
            "QMenu::item:disabled {color:#87999f;}")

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

    def showEvent(self, event):
        super().showEvent(event)
        # XFWM publishes decoration sizes asynchronously after the first map.
        QTimer.singleShot(90, self._fit_decorated_window)

    def _fit_decorated_window(self):
        if self._closed or not self.isVisible() or self.isMaximized():
            return
        rect = self.frameGeometry()
        dx, dy = rect.width() - self.width(), rect.height() - self.height()
        x, y, width, height = contain_panel(rect.x(), rect.y(), rect.width(),
                                             rect.height(), self._screens())
        if (width, height) != (rect.width(), rect.height()):
            self.resize(max(1, width - dx), max(1, height - dy))
        if (x, y) != (rect.x(), rect.y()):
            self.move(x, y)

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
        if self.isVisible():
            QTimer.singleShot(0, self._fit_decorated_window)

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
            init_id = self._history_initialize_job
            init_epochs = self._job_epochs.get(init_id)
            active_history_init = (self._status_pending and init_id is not None and
                                   init_id > self._latest_retry_job and init_epochs is not None and
                                   init_epochs[1] == self._history_epoch)
            if self._retry_unavailable and not self._retry_pending and not active_history_init:
                self._history_retry_requested = not self._queue_local_history()
            elif self._status_pending or self._retry_pending or self._history_pending:
                # Reuse the in-flight load. If it proves unavailable, this
                # open gesture authorizes exactly one follow-up attempt.
                self._history_retry_requested = True
            else:
                self._queue_initialize(request_history=True)

    def _hide_panel(self) -> None:
        if self.voice.listening or self.voice.job is not None:self.voice.stop()
        self.picker.hide()
        self.hide()

    def restore_chat(self) -> bool:
        """An explicit user restore shows the existing client without toggling it."""
        if self._closed:
            return False
        if not self.chat_show_toggle.isChecked():
            self.chat_show_toggle.setChecked(True)
        if (self._retain_conversations and not self._history_loaded and
                (self._status_pending or self._retry_pending)):
            self._history_retry_requested = True
        if (self._retain_conversations and not self._history_loaded and self._history_pending and
                not self._status_pending and not self._retry_pending):
            # The explicit restore reserves the current load. A local-only
            # read already in flight may finish, but its result is superseded.
            self._supersede_local_history()
        # Reserve the explicit recovery before opening the panel can queue its
        # ordinary history/status load. Both share one background initialization.
        epoch, retry = self._history_epoch, self._latest_retry_job
        self._queue_initialize(lambda: self._initial_status(
            getattr(self.controller, "recover_status", self.controller.status),
            history_epoch=epoch, retry_epoch=retry),
            request_history=self._retain_conversations and not self._history_loaded)
        self.bubble.show()
        if not self.isVisible():
            self.toggle_panel()
        else:
            self.raise_()
            self.activateWindow()
            self.entry.setFocus(Qt.FocusReason.OtherFocusReason)
        # A long-lived resident can outlive the service it last observed. An
        # explicit desktop activation refreshes health even when history was
        # already loaded; the pending guard coalesces repeated activations.
        return True

    def _start_job(self, kind: str, operation: Callable[[], Any]) -> int:
        self._next_job += 1
        job_id = self._next_job
        self._job_epochs[job_id] = (dict(self._preference_epochs), self._history_epoch)
        if kind in ('chat_show', 'paused', 'core'):
            self._preference_job_retry[job_id] = (self._latest_retry_job, self._retry_pending)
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
                    signals.done.emit(job_id, kind, None, str(exc) or type(exc).__name__)
                except (RuntimeError, AttributeError):
                    pass
        threading.Thread(target=run, name=f"Herizon-{kind}-{job_id}", daemon=True).start()
        return job_id

    def _queue_initialize(self, operation: Callable[[], Any] | None = None, *, request_history=False) -> bool:
        if self._closed or self._status_pending or self._retry_pending:
            return False
        self._status_pending = True
        if operation is None:
            epoch, retry = self._history_epoch, self._latest_retry_job
            operation = lambda: self._initial_status(history_epoch=epoch, retry_epoch=retry)
        job = self._start_job("initialize", operation)
        if request_history:
            self._history_initialize_job = job
        return True

    def _queue_local_history(self) -> bool:
        history = getattr(self.controller, 'history', None)
        if (self._closed or self._history_pending or self._history_loaded or
                not self.isVisible() or not self._retain_conversations or not callable(history)):
            return False
        epoch = self._history_epoch
        self._history_local_generation += 1
        generation = self._history_local_generation
        def load():
            if (self._closed or not self._retain_conversations or epoch != self._history_epoch or
                    generation != self._history_local_generation):
                return _HISTORY_SKIPPED
            return history()
        self._history_pending = True
        self._history_job = self._start_job('history', load)
        return True

    def _supersede_local_history(self) -> bool:
        if not self._history_pending:
            return False
        self._history_local_generation += 1
        self._history_pending = False
        self._history_job = None
        return True

    def _retry_history_for_open_panel(self) -> None:
        if self._history_loaded or not self._retain_conversations:
            self._history_retry_requested = False
            return
        if (self._history_retry_requested and self.isVisible() and not self._closed
                and not self._retry_pending and not self._retry_unavailable and not self._history_pending
                and self._queue_initialize(request_history=True)):
            self._history_retry_requested = False

    def _refresh_after_retry(self) -> None:
        """Recheck a stale resume once, then perform any deferred local history load."""
        if self._deferred_preference_refresh:
            if not (self._closed or self._retry_pending or self._retry_unavailable):
                if self._queue_initialize(self.controller.status):
                    self._deferred_preference_refresh = False
            return
        self._retry_history_for_open_panel()

    def _set_chat_show(self, visible: bool) -> None:
        self.bubble.setVisible(bool(visible))
        self._preference_epochs['chat_show'] += 1
        self._pending_preferences['chat_show'] = bool(visible)
        self._chat_show_sequence += 1
        sequence = self._chat_show_sequence
        def persist():
            # Ordered writes ensure a slow older toggle cannot overwrite a
            # newer explicit choice after it has already been displayed.
            with self._chat_show_write_lock:
                if sequence != self._chat_show_sequence:
                    return None
                return self.controller.set_chat_show(bool(visible))
        self._latest_chat_show_job = self._start_job("chat_show", persist)

    def _set_paused(self, paused: bool) -> None:
        self._preference_epochs['privacy_paused'] += 1
        self._pending_preferences['privacy_paused'] = bool(paused)
        self._paused_sequence += 1
        sequence = self._paused_sequence
        self._generation += 1
        if paused:
            self._clear_actions()
            self._end_stream()
            self.voice.stop()
            self._enabled = False
            self._active_request = None
            cancel = (self.controller.begin_cancel() if hasattr(self.controller, 'begin_cancel')
                      else self.controller.cancel_pending)
            self._start_job("cancel", cancel)
            self.state_label.setText("Pausing local assistance…")
        else:
            self.state_label.setText("Resuming local assistance…")
        def persist():
            with self._paused_write_lock:
                if sequence != self._paused_sequence:
                    return None
                return self.controller.set_paused(bool(paused))
        self._latest_paused_job = self._start_job("paused", persist)
        self._refresh_controls()

    def _resume_core(self) -> None:
        self.enable_core_button.setEnabled(False)
        self.state_label.setText("Resuming local assistance…")
        self._preference_epochs['core_enabled'] += 1
        self._pending_preferences['core_enabled'] = True
        self._latest_core_job = self._start_job("core", lambda: self.controller.set_ai_enabled(True))

    def _schedule_startup_status(self, status) -> None:
        if not isinstance(status, dict) or status.get("availability_cause") not in {
            "service_missing", "connection_refused",
        }:
            self._startup_status_remaining = 0
            self._startup_status_timer.stop()
        elif self._startup_status_remaining and not self._retry_pending and not self._retry_unavailable:
            self._startup_status_timer.start()

    def _probe_startup_status(self) -> None:
        if self._closed or self._retry_pending or self._retry_unavailable or not self._startup_status_remaining:
            return
        # Use the normal initialization lane without rereading saved history.
        # Only explicit Restore/Retry can start the service.
        self._startup_status_remaining -= 1
        if not self._queue_initialize(self.controller.status) and self._startup_status_remaining:
            self._startup_status_timer.start()

    def _retry_status(self) -> None:
        if self._closed or self._retry_pending:
            return
        if (self._supersede_local_history() and self.isVisible() and
                self._retain_conversations and not self._history_loaded):
            self._history_retry_requested = True
        self._retry_pending = True
        self._retry_unavailable = False
        self._startup_status_timer.stop()
        self.retry_button.setEnabled(False)
        self.state_label.setText("Checking local assistance…")
        retry_op = getattr(self.controller, "recover_status", None)
        if not callable(retry_op):
            retry_op = getattr(self.controller, "retry_status", None)
        if not callable(retry_op):
            retry_op = self.controller.status
        self._latest_retry_job = self._start_job("retry", retry_op)

    def _escape(self):
        if self.picker.isVisible():
            self.picker.hide()
        else:
            self.voice.stop()

    def _stream_delta(self, turn, delta):
        if (self._closed or self._active_request is None or turn!=self._turn or not delta or
                getattr(self, '_request_generation', -1) != self._generation):
            return
        epochs = self._job_epochs.get(self._active_request)
        if epochs is None or epochs[1] != self._history_epoch:
            return
        view=self.transcript
        bar=view.verticalScrollBar()
        previous=bar.value()
        follow=(previous in (bar.maximum(),self._tail_position)
                and not bar.isSliderDown() and not view.textCursor().hasSelection())
        cur=QTextCursor(view.document())
        cur.movePosition(QTextCursor.End)
        cur.beginEditBlock()
        if self._stream_start is None:
            self._stream_start=cur.position()
            cur.insertText("\n\nHerizon: ",self._speaker_format("Herizon"))
        cur.insertText(delta,QTextCharFormat())
        cur.endEditBlock()
        bar.setValue(bar.maximum() if follow else previous)
        if follow:
            self._tail_position=bar.value()
            self._tail_timer.start(0)

    def _end_stream(self):
        if self._stream_start is not None:
            cursor=QTextCursor(self.transcript.document())
            cursor.setPosition(min(self._stream_start,self.transcript.document().characterCount()-1))
            cursor.movePosition(QTextCursor.End,QTextCursor.KeepAnchor)
            cursor.removeSelectedText()
            self._stream_start=None

    def _handle_session(self,response):
        if response.get('exit'):
            self._hide_panel()
            return True
        key=response.get('confirm_project')
        if key:
            from li.rc_widgets import confirm_project
            generation=self._generation
            ok=confirm_project(self,response) and generation==self._generation and self._enabled
            job=self._start_job('request',lambda:self.controller.finish_project(key,ok))
            self._active_request=self._inflight_request=job
            self._request_generation=self._generation
            self._refresh_controls()
            return True
        sid=response.get('confirm_forget')
        if sid:
            from li.rc_widgets import confirm_forget
            token=response.get('forget_token')
            generation=self._generation
            if (self.isVisible() and token and confirm_forget(self,sid) and self.isVisible()
                    and not self._closed and generation==self._generation):
                job=self._start_job('request',lambda:self.controller.forget(sid,token))
                self._active_request=self._inflight_request=job
                self._request_generation=self._generation
                self._refresh_controls()
            else:
                self.controller.discard_forget(token)
                self.state_label.setText('Deletion cancelled. Conversation retained.')
            return True
        if response.get("clear_view"):
            self._history_epoch += 1
            self.transcript.clear()
            self._stream_start=None
            self.voice.last=''
            self._clear_actions()
            self._history_loaded=True
            for row in response.get('history') or []:
                if isinstance(row,dict) and isinstance(row.get('text'),str):
                    self._append(str(row.get('speaker','Herizon')),row['text'])
            self.state_label.setText(str(response.get('answer') or response.get('message') or 'Ready'))
            return True
        return False

    def _offline_help(self):
        return (hasattr(self.controller,'session_id') and self._core_enabled and not self._privacy_paused
                and not self._pending_preferences.get('privacy_paused', False))

    def _send(self) -> None:
        self.entry.setFocus()
        if self._preview_cancel_pending:
            return
        if len(self.entry.text()) > 4000:
            self.state_label.setText("Message exceeds 4,000 characters")
            return
        text = self.entry.text().strip()
        if text=="/cancel" and self._active_request is not None:
            self.entry.clear()
            self._cancel_request()
            return
        if not self._enabled and not self._closed and self._inflight_request is None and self._offline_help():
            if text.casefold() in ('help','/help','open manual','open chat settings','open search scope'):
                if text.casefold() in ('help','/help'):
                    from li.rc_commands import help_text
                    self.entry.clear()
                    self._append('Herizon',help_text())
                else:
                    from li.local_help import handle
                    handle(self,text)
                return
        if not text or not self._enabled or self._inflight_request is not None or self._closed:
            if text and not self._enabled:
                self.state_label.setText("Local assistance is paused or unavailable")
            return

        self._render_heads({})
        from li.haven_guard import guard
        from li.haven_guard import private_outbound,SECRET
        # Route a complete project follow-up to the shared controller. A
        # generic "which item?" warning must not hide a live reviewed draft.
        from li.rc_goal import followup_command,sample_request,valid_input
        from li.rc_artifact import checked_task
        from li.rc_intent import classify
        checked=text
        if hasattr(self.controller,'session_id'):
            if followup_command(text):
                checked=''
            elif classify(text,[])['kind']=='artifact':
                checked=checked_task(text)
            else:
                import re
                explicit=re.fullmatch(r'(?i)/run p-[0-9a-f]{12} (.+)',text)
                sample=explicit[1] if explicit else sample_request(text)
                if sample and valid_input(sample):checked=''
        warning=SECRET if private_outbound(checked) and text.casefold().startswith('/goal') else guard(checked)
        if warning:
            self.entry.clear()
            self._append("Herizon",warning)
            self.state_label.setText("Local safety check · nothing sent")
            return
        from li.haven_goals import is_goal
        from li.haven_memory import is_memory
        from li.local_help import handle
        from li.local_help import answer
        local = not hasattr(self.controller,'session_id') or (not text.startswith('/') and answer(text) in ('manual','settings','scope'))
        if local and not is_goal(text) and not is_memory(text) and handle(self,text):
            return
        from li.software_intent import review_target
        target=None if text.startswith("/") or is_goal(text) or is_memory(text) else review_target(text)
        if target:
            from PySide6.QtCore import QProcess
            opened=QProcess.startDetached(*target)[0]
            if opened:self.entry.clear()
            self.state_label.setText("Review the request in the new window." if opened else "Could not open software tools.")
            return
        self.entry.clear()
        if self.voice.listening or self.voice.job is not None:self.voice.stop()
        self._clear_actions()
        self._append("You", text)
        self.state_label.setText("Goal in progress · Cancel to pause" if is_goal(text) else "Working locally…")
        self.cancel_button.show()
        self.send_button.hide()
        generation = self._generation
        self._turn += 1
        turn=self._turn
        self._stream_start=None
        revision=getattr(self.controller,'_revision',None)
        def request():
            if not hasattr(self.controller,"session_id"):
                return self.controller.request(text)
            options={'expected_revision':revision} if revision is not None else {}
            return self.controller.request(text,on_delta=lambda delta:self.chat_delta.emit(turn,delta),**options)
        job = self._start_job("request", request)
        self._active_request = self._inflight_request = job
        self._request_generation = generation
        self._refresh_controls()

    def _cancel_request(self) -> None:
        if self._active_request is None:
            return
        # A request cancellation revokes queued proposals, but does not end the
        # current session or suppress receipts for already-dispatched actions.
        self._proposal_cancel_epoch += 1
        self._clear_actions()
        self._cancelled_job=self._active_request
        self._cancelled_request_generation = getattr(self, '_request_generation', -1)
        self._active_request = None
        cancel=(self.controller.begin_cancel() if hasattr(self.controller,'begin_cancel')
                else self.controller.cancel_pending)
        self._start_job("cancel", cancel)
        self._end_stream()
        self._append("Herizon", "Cancellation requested. Check receipts for previously approved actions.")
        self.state_label.setText("Stopping · waiting for the local request to finish")
        self._refresh_controls()

    def _update_send_state(self):
        text = self.entry.text()
        self.send_button.setEnabled(bool(text.strip()) and len(text) <= 4000 and (self._enabled or self._offline_help())
                                    and self._inflight_request is None and not self._preview_cancel_pending
                                    and not self._closed)

    def _refresh_controls(self) -> None:
        self.entry.setEnabled((self._enabled or self._offline_help()) and not self._closed)
        self._update_send_state()
        self.send_button.setVisible(self._active_request is None)
        self.cancel_button.setVisible(self._active_request is not None)

    def _job_done(self, job_id: int, kind: str, result: Any, error: Any) -> None:
        self._signals.pop(job_id, None)
        epochs, history_epoch = self._job_epochs.pop(job_id, (None, None))
        action_generation = self._action_job_generations.pop(job_id, None)
        action_cancel_epoch = self._action_job_cancel_epochs.pop(job_id, None)
        preference_retry = self._preference_job_retry.pop(job_id, (0, False))
        preserve = {name for name, value in self._preference_epochs.items()
                    if epochs is None or epochs.get(name) != value or name in self._pending_preferences}
        if self._closed:
            return
        if kind=="cancel":
            if self._enabled and (error is not None or isinstance(result,dict) and result.get("state")=="uncertain"):
                self._append("Herizon","Cancellation could not be acknowledged. Check /status and any reviewed target.")
            elif self._enabled and self._active_request is None:
                self.state_label.setText("Cancelled")
            return
        if kind == 'preview_cancel':
            if job_id != self._preview_cancel_job:
                return
            self._preview_cancel_pending = False
            if (self._can_review_action() and action_generation == self._generation and
                    not self._action_reviews and
                    self._active_request is None and
                    self.state_label.revision == self._preview_cancel_status_revision and
                    not (isinstance(result, dict) and result.get('state') == 'skipped')):
                if error is not None or not isinstance(result, dict) or result.get('state') != 'cancelled':
                    self.state_label.setText('Action cancellation could not be confirmed. Request a new plan.')
                else:
                    self.state_label.setText('Action review cancelled')
            self._refresh_controls()
            return
        if kind.startswith("voice-"):
            self.voice.complete(job_id,kind[6:],result,error)
            return
        if kind == 'history':
            if job_id != self._history_job:
                return
            self._history_pending = False
            if (history_epoch == self._history_epoch and self._retain_conversations and
                    self.isVisible() and not self._history_loaded and result is not _HISTORY_SKIPPED):
                if error is None and isinstance(result, list):
                    for row in result[:64]:
                        if (isinstance(row, dict) and isinstance(row.get('speaker'), str)
                                and isinstance(row.get('text'), str)):
                            self._append(row['speaker'], row['text'])
                    self._history_loaded = True
                else:
                    self._append('Herizon', 'Saved conversations are temporarily unavailable. Open chat to retry.')
            if self._history_loaded or not self._retain_conversations:
                self._history_retry_requested = False
            elif self._history_retry_requested and self._retry_unavailable:
                if self._queue_local_history():
                    self._history_retry_requested = False
            elif self._history_retry_requested:
                self._retry_history_for_open_panel()
            return
        if kind == "request":
            if job_id == self._inflight_request:
                self._inflight_request = None
            if job_id != self._active_request:
                if (job_id==getattr(self,'_cancelled_job',None) and self._action_session_ready()
                        and getattr(self, '_cancelled_request_generation', -1) == self._generation
                        and history_epoch == self._history_epoch and isinstance(result,dict)
                        and (result.get('saved_path') or result.get('receipt') or
                             (result.get('clear_view') and str(result.get('message','')).startswith('Deleted ')))):
                    # Preserve an already-completed effect without re-exposing
                    # proposals or confirmation prompts from a cancelled turn.
                    completed = {key: value for key, value in result.items()
                                 if key not in ('actions', 'confirm_project', 'confirm_forget')}
                    self._show_response(completed, show_actions=False)
                if job_id == getattr(self, '_cancelled_job', None):
                    self._cancelled_job = None
                self._refresh_controls()
                return
            self._active_request = None
            self._end_stream()
            self._refresh_controls()
            if (getattr(self, "_request_generation", -1) != self._generation or
                    history_epoch != self._history_epoch):
                return
            if error is not None:
                self.state_label.setText(f"Request failed: {error}")
                self._append("Herizon", f"Request failed: {error}")
            else:
                self._show_response(result)
            return
        if kind == "initialize":
            self._status_pending = False
            history_requested = job_id == self._history_initialize_job
            if history_requested:
                self._history_initialize_job = None
            if self._retry_pending or job_id <= self._latest_retry_job:
                if (history_requested and history_epoch == self._history_epoch and
                        self.isVisible() and self._retain_conversations and not self._history_loaded):
                    self._history_retry_requested = True
                self._refresh_after_retry()
                return
            if error is not None or not _valid_status(result):
                if self._enabled:
                    self._generation += 1
                self._enabled = False
                self._service_available = self._status_ai_enabled = False
                self._clear_actions()
                self._service_message = "Local assistance is unavailable. Your saved choices are unchanged."
                self.state_label.setText(self._service_message)
                self._service_status_revision = self.state_label.revision
                self.retry_button.setVisible(False)
                self._refresh_controls()
                self._refresh_after_retry()
                return
            self._apply_status(result, preserve_fields=preserve)
            self._schedule_startup_status(result)
            if (history_epoch == self._history_epoch and 'retain_conversations' not in preserve
                    and not self._history_loaded and isinstance(result, dict)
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
            self._refresh_after_retry()
        elif kind == "retry":
            self._retry_pending = False
            if error is not None or not _valid_status(result):
                self._retry_unavailable = True
                if self._enabled:
                    self._generation += 1
                self._enabled = False
                self._service_available = self._status_ai_enabled = False
                self._clear_actions()
                self._service_message = "Local assistance is unavailable. Your saved choices are unchanged."
                self.state_label.setText(self._service_message)
                self._service_status_revision = self.state_label.revision
                self.retry_button.setEnabled(True)
                self._refresh_controls()
                return
            self._retry_unavailable = result.get('service_state') != 'available'
            self._apply_status(result, preserve_fields=preserve)
            if self._retry_unavailable:
                self._startup_status_timer.stop()
            else:
                self._schedule_startup_status(result)
                self._refresh_after_retry()
        elif kind in {"chat_show", "paused", "core"}:
            field = {'chat_show':'chat_show', 'paused':'privacy_paused', 'core':'core_enabled'}[kind]
            latest = {'chat_show':self._latest_chat_show_job, 'paused':self._latest_paused_job,
                      'core':self._latest_core_job}[kind]
            if job_id != latest:
                return
            desired = self._pending_preferences.pop(field, None)
            self._preference_epochs[field] += 1
            if error is not None:
                self.state_label.setText(f"Choice could not be applied: {error}")
                self._revert_choice_controls(field)
                if not self._retry_unavailable:
                    self._queue_initialize(self.controller.status)
                return
            status = dict(result) if _valid_status(result) else {'service_state': 'unavailable'}
            status[field] = desired
            # Saving a preference can finish after a newer explicit Retry. Apply
            # the saved choice, but do not let its older service status win.
            stale_service = (self._retry_pending or preference_retry[1] or
                             preference_retry[0] != self._latest_retry_job)
            if stale_service:
                preserve.update(self._preference_epochs)
                if (field == 'privacy_paused' and desired is False or
                        field == 'core_enabled' and desired is True):
                    self._deferred_preference_refresh = True
            preserve.discard(field)
            self._apply_status(status, preserve_fields=preserve, preserve_service=stale_service)
            if stale_service or status.get('service_state') == 'available':
                self._refresh_after_retry()
        elif kind == "action":
            if result is _ACTION_SKIPPED:
                return
            if (history_epoch != self._history_epoch or action_generation != self._generation
                    or not self._action_session_ready()):
                return
            show_status = (not self._preview_cancel_pending and not self._action_reviews
                           and self._active_request is None and action_cancel_epoch == self._proposal_cancel_epoch)
            if error is not None:
                if show_status:
                    self.state_label.setText(f"Action failed: {error}")
                else:
                    self._append('Action', f"Action failed: {error}")
            else:
                payload = result if isinstance(result, dict) else {}
                if show_status:
                    self.state_label.setText(str(payload.get("message", payload.get("state", "Done"))))
                receipt = payload.get("receipt")
                if isinstance(receipt, dict):
                    self._append("Action receipt", str(receipt.get("state", "uncertain")))

    def _apply_status(self, result: Any, *, preserve_chat_show: bool = False,
                      preserve_fields=(), preserve_service: bool = False) -> None:
        status = result if isinstance(result, dict) and result else {'service_state': 'unavailable'}
        if not preserve_service:
            service_state = status.get('service_state')
            if service_state in ('available', 'unavailable', 'failed', 'stopped'):
                self._service_available = service_state == 'available'
                self._status_ai_enabled = bool(status.get('ai_enabled', True))
                fallback = ('Ready to help on this desktop' if self._service_available else
                            'Local assistance is unavailable. Your saved choices are unchanged.')
                self._service_message = str(status.get('message') or fallback)
            elif 'ai_enabled' in status:
                self._status_ai_enabled = bool(status['ai_enabled'])
            if service_state == 'available':
                self._retry_unavailable = False
        was_enabled = self._enabled
        was_paused = self._privacy_paused or self._pending_preferences.get('privacy_paused', False)
        was_core_enabled = self._core_enabled
        preserve = set(preserve_fields)
        if preserve_chat_show:
            preserve.add('chat_show')
        preserve.update(self._pending_preferences)
        if 'core_enabled' not in preserve:
            self._core_enabled = bool(status.get("core_enabled", self._core_enabled))
        if 'privacy_paused' not in preserve:
            self._privacy_paused = bool(status.get("privacy_paused", self._privacy_paused))
        if 'chat_show' not in preserve:
            self._chat_show = bool(status.get("chat_show", self._chat_show))
        conversations = (self._retain_conversations if 'retain_conversations' in preserve else
                         bool(status.get("retain_conversations", self._retain_conversations)))
        receipts = (self._retain_receipts if 'retain_receipts' in preserve else
                    bool(status.get("retain_receipts", self._retain_receipts)))
        self._update_retention_view(conversations, receipts)
        effective_pause = self._privacy_paused or self._pending_preferences.get('privacy_paused', False)
        self._enabled = bool(self._core_enabled and not effective_pause and
                             (was_enabled if preserve_service else
                              self._service_available and self._status_ai_enabled))
        if not self._enabled:
            if was_enabled:
                self._generation += 1
            self._clear_actions()
        if 'chat_show' not in preserve:
            self._set_checkbox(self.chat_show_toggle, self._chat_show)
        if 'privacy_paused' not in preserve:
            self._set_checkbox(self.pause_toggle, self._privacy_paused)
        if 'chat_show' not in preserve:
            self.bubble.setVisible(self._chat_show)
        self.enable_core_button.setVisible(not self._core_enabled)
        self.enable_core_button.setEnabled('core_enabled' not in self._pending_preferences)

        if preserve_service:
            if (not self._retry_pending and not self._enabled and
                    (was_paused != effective_pause or was_core_enabled != self._core_enabled) and
                    self.state_label.revision == self._service_status_revision):
                message = ('Assistance is paused' if effective_pause else
                           'Local assistance is turned off' if not self._core_enabled else self._service_message)
                self.state_label.setText(message)
                self._service_status_revision = self.state_label.revision
            self._refresh_controls()
            return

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
        elif effective_pause:
            message = "Assistance is paused"
        elif not self._core_enabled:
            message = "Local assistance is turned off"
        else:
            message = str(status.get("message") or "Local assistance is unavailable. Your saved choices are unchanged.")
        if not (self._enabled and self._preview_cancel_pending and
                self._action_job_generations.get(self._preview_cancel_job) == self._generation):
            self.state_label.setText(message)
            if status.get('service_state') in ('available', 'unavailable', 'failed', 'stopped'):
                self._service_status_revision = self.state_label.revision
        # Background status is not a response to the current question.
        self._refresh_controls()

    def _update_retention_view(self, conversations, receipts) -> None:
        previous = self._retain_conversations
        self._retain_conversations = bool(conversations)
        self._retain_receipts = bool(receipts)
        if previous != self._retain_conversations:
            self._history_epoch += 1
            self._clear_actions()
            self._history_loaded = False
            self.transcript.clear()
            self._stream_start=None
            if self._retain_conversations:
                self._history_retry_requested = True

    def _revert_choice_controls(self, field=None) -> None:
        """Restore controls to the last persisted-confirmed values.

        A failed save must not leave the chat-visibility or pause checkboxes
        showing a choice the store never recorded. The follow-up status
        refresh can itself be unavailable, so the known store values are
        applied here first (same contract as the onboarding lane's fix).
        """
        if field in (None, 'chat_show') and 'chat_show' not in self._pending_preferences:
            self._set_checkbox(self.chat_show_toggle, self._chat_show)
            self.bubble.setVisible(self._chat_show)
        if field in (None, 'privacy_paused') and 'privacy_paused' not in self._pending_preferences:
            self._set_checkbox(self.pause_toggle, self._privacy_paused)
        self._enabled = (self._service_available and self._status_ai_enabled and
                         self._core_enabled and not self._privacy_paused
                         and not self._pending_preferences.get('privacy_paused', False))
        self.enable_core_button.setVisible(not self._core_enabled)
        self.enable_core_button.setEnabled('core_enabled' not in self._pending_preferences)
        self._refresh_controls()

    def _open_privacy_settings(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Herizon settings")
        dialog.setStyleSheet(current_style())
        dialog.setModal(True)
        dialog_layout = QVBoxLayout(dialog)
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setAccessibleName("Herizon settings options")
        content = QWidget()
        layout = QVBoxLayout(content)
        scroll.setWidget(content)
        dialog_layout.addWidget(scroll, 1)
        description = QLabel(
            "Choose whether completed chat and action records are saved. New accounts start with both off; "
            "existing choices are preserved. Turning either off does not delete prior records. "
            "Pending action records can remain for recovery. Pause blocks new assistance requests "
            "but may leave the service running. Drafts, notes and search indexes are separate. "
            "If the bubble is hidden, open Herizon Chat from the application menu."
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
        records = QPushButton("Saved data: inspect or delete…")
        records.setObjectName("privacySavedData")
        records.setAccessibleName("Inspect or delete saved conversations and action records")
        records.setAutoDefault(False)
        records.setEnabled(all(callable(getattr(self.controller, method, None)) for method in (
            'privacy_sessions', 'privacy_inspect_chat', 'privacy_delete_chat',
            'privacy_inspect_receipts', 'privacy_delete_receipts')))
        records.clicked.connect(lambda: self._open_privacy_records(dialog))
        layout.addWidget(records)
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
        search_settings = QPushButton("Native search scope…")
        search_settings.setObjectName("coreSearchSettings")
        search_settings.setAccessibleName("Review the native search owner scope")
        search_settings.setToolTip("Show the scope the native search core is using now. Changing it is an "
                                   "owner action confirmed by the system policy agent.")
        search_settings.setAutoDefault(False)
        search_settings.clicked.connect(lambda: self._open_core_search_settings(dialog))
        layout.addWidget(search_settings)
        theme_row = QHBoxLayout()
        dark_btn = QPushButton("Dark theme")
        dark_btn.setObjectName("desktopThemeDark")
        dark_btn.setAutoDefault(False)
        dark_btn.clicked.connect(lambda: self._switch_desktop_theme("dark", dialog))
        light_btn = QPushButton("Light theme")
        light_btn.setObjectName("desktopThemeLight")
        light_btn.setAutoDefault(False)
        light_btn.clicked.connect(lambda: self._switch_desktop_theme("light", dialog))
        theme_row.addWidget(dark_btn)
        theme_row.addWidget(light_btn)
        layout.addLayout(theme_row)
        manual_button = QPushButton("Open User Manual…")
        manual_button.setObjectName("openUserManual")
        manual_button.setAccessibleName("Open Herizon Linux User Manual")
        manual_button.setAutoDefault(False)
        manual_button.clicked.connect(self._open_user_manual)
        layout.addWidget(manual_button)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel
        )
        dialog_layout.addWidget(buttons)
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
            was_retaining = self._retain_conversations
            self._preference_epochs['retain_conversations'] += 1
            self._preference_epochs['retain_receipts'] += 1
            try:
                self.controller.set_retention_choices(retain_conversations, retain_receipts)
            except Exception as exc:
                try:
                    current = self.controller.preferences.load()
                    self._update_retention_view(current.retain_conversations, current.retain_receipts)
                except Exception:
                    pass
                self._preference_epochs['retain_conversations'] += 1
                self._preference_epochs['retain_receipts'] += 1
                self._set_checkbox(conversations, self._retain_conversations)
                self._set_checkbox(receipts, self._retain_receipts)
                self.state_label.setText(f"Privacy choices could not be saved ({type(exc).__name__})")
                return
            self._update_retention_view(retain_conversations, retain_receipts)
            self._preference_epochs['retain_conversations'] += 1
            self._preference_epochs['retain_receipts'] += 1
            self.state_label.setText("Privacy choices saved")
            dialog.accept()
            if retain_conversations and not was_retaining and self._retry_unavailable:
                self._history_retry_requested = not self._queue_local_history()
            else:
                self._retry_history_for_open_panel()

        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(apply_choices)
        buttons.rejected.connect(dialog.reject)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _open_privacy_records(self, parent) -> None:
        from li.rc_privacy_ui import PrivacyRecordsDialog
        dialog = PrivacyRecordsDialog(self.controller, parent)
        notified = False
        def current_deleted():
            nonlocal notified
            notified = True
            self._privacy_chat_deleted()
        signal = getattr(dialog, 'currentChatDeleted', None)
        if signal is not None and callable(getattr(signal, 'connect', None)):
            signal.connect(current_deleted)
        try:
            dialog.exec()
            if dialog.current_chat_deleted and not notified:
                self._privacy_chat_deleted()
        finally:
            dialog.deleteLater()

    def _privacy_chat_deleted(self) -> None:
        self._generation += 1
        self._history_epoch += 1
        self._clear_actions()
        self._history_loaded = False
        self.transcript.clear()
        self._stream_start=None
        self.state_label.setText('Saved chat history deleted')

    def _sync_theme(self) -> None:
        mode = detect_theme_mode()
        if mode != self._theme_mode:
            self._theme_mode = mode
            self.setStyleSheet(current_style())
            self._menu_theme()
            doc = self.transcript.document()
            block = doc.begin()
            while block.isValid():
                it = block.begin()
                while not it.atEnd():
                    run = it.fragment()
                    if run.isValid() and run.charFormat().fontWeight() == QFont.Weight.Bold:
                        cursor = QTextCursor(doc)
                        cursor.setPosition(run.position())
                        cursor.setPosition(run.position() + run.length(), QTextCursor.MoveMode.KeepAnchor)
                        cursor.setCharFormat(self._speaker_format(run.text().rstrip(": ")))
                        break
                    it += 1
                block = block.next()
            self.bubble.setStyleSheet(current_bubble_style())

    def _switch_desktop_theme(self, mode: str, dialog=None) -> None:
        import subprocess
        try:
            subprocess.run(["/usr/local/bin/herizon-theme-sync", "--set", mode],
                           capture_output=True, text=True, timeout=8)
        except (OSError, subprocess.SubprocessError):
            pass
        self._theme_mode = ""
        self._sync_theme()
        if dialog is not None:
            dialog.setStyleSheet(current_style())
        self.state_label.setText(f"Switched desktop and Herizon theme to {mode}")

    def _open_user_manual(self) -> None:
        from li.local_help import show_manual
        show_manual(self)

    def _open_desktop_settings(self, parent=None) -> None:
        from li.assistance_integration_ui import IntegrationDialog
        dialog = IntegrationDialog(parent if parent is not None else self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _open_sidecar_control_center(self) -> None:
        from li.sidecar_control_center import SidecarControlCenter
        dialog = SidecarControlCenter(parent=self)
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

    def _open_core_search_settings(self, parent=None) -> None:
        """Open the owner's native search scope view through the shared core.

        The dialog reads the core; it does not read a local copy of the policy. If
        the core cannot be reached, it says so and offers no edit, rather than
        presenting an editable guess at someone else's authority.
        """
        from li.os_core_settings import OwnerSettings, SettingsError, default_provider
        from li.search_ui import SearchScopeDialog

        provider = None
        try:
            provider = default_provider()
            availability = provider.availability()
        except SettingsError:
            availability = {"state": "unavailable", "scope": None}
        settings = OwnerSettings(provider=provider) if provider is not None else None
        dialog = SearchScopeDialog(settings, parent if parent is not None else self,
                                   availability=availability)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    @staticmethod
    def _set_checkbox(widget: QAction, checked: bool) -> None:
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

    def _show_response(self, result: Any, *, show_actions: bool = True) -> None:
        response = result if isinstance(result, dict) else {}
        if self._handle_session(response):return
        answer = response.get("answer")
        self.voice.last=answer if isinstance(answer,str) and not response.get("error") else ""
        message = str(response.get("message", "Ready"))
        heads = response.get('heads')
        # Match rc_trace.describe: source takes precedence over route. Typed
        # classifier predictions are not a final answer-source designation.
        source = (heads.get('source') or heads.get('route')) if isinstance(heads, dict) else None
        model_answer = (source == 'local_model' and isinstance(answer, str) and bool(answer.strip())
                        and not response.get('error') and response.get('state') not in
                        ('error', 'failed', 'unavailable', 'cancelled', 'refused'))
        text = answer.strip() if isinstance(answer, str) and answer.strip() else message
        if model_answer:
            self._append("Herizon", text, provenance="Local AI · Unverified / IA locale · Non vérifié")
        else:
            self._append("Herizon", text)
        citations = _format_citations(response.get("citations") or [], include_excerpt=not (isinstance(answer, str) and bool(answer.strip())))
        if citations:
            self._append("Sources", "\n".join(citations))
        self._render_heads(response.get("heads") or {})
        self.state_label.setText(message)
        if show_actions:
            self._show_actions(response.get("actions") or [])

    def _show_actions(self, actions: list[Any]) -> None:
        self._clear_actions()
        if self._preview_cancel_pending:
            return
        reviews = []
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
            reviews.append((visible_label, label, proposal))
        if not reviews:
            return
        self._action_reviews = reviews
        review_generation = self._action_review_generation
        button = QPushButton()
        button.setMinimumWidth(0)
        button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        if len(reviews) == 1:
            visible, label, proposal = reviews[0]
            button.setText(visible.replace("&", "&&"))
            button.setToolTip(label)
            button.setAccessibleName(f"Review proposed action: {label}")
            button.clicked.connect(lambda checked=False, item=proposal, epoch=review_generation:
                                   self._confirm_action(item, epoch))
        else:
            button.setText(f"Review proposed actions ({len(reviews)})")
            choices = QMenu(button)
            for visible, label, proposal in reviews:
                item = choices.addAction(visible.replace("&", "&&"))
                item.setToolTip(label)
                item.triggered.connect(lambda checked=False, choice=proposal, epoch=review_generation:
                                       self._confirm_action(choice, epoch))
            choices.setToolTipsVisible(True)
            button.setMenu(choices)
        self.actions_layout.addWidget(button)
        self.actions_frame.show()

    def _action_session_ready(self) -> bool:
        return (not self._closed and self._enabled and self._core_enabled and not self._privacy_paused
                and not self._pending_preferences.get('privacy_paused', False))

    def _can_review_action(self) -> bool:
        return self._action_session_ready() and not self._preview_cancel_pending

    def _confirm_action(self, proposal: Proposal, review_generation: int) -> None:
        if (review_generation != self._action_review_generation or not self._can_review_action() or
                not any(item == proposal for _, _, item in self._action_reviews)):
            return
        generation, history_epoch = self._generation, self._history_epoch
        from li.assistance_chooser import AssistanceChooser
        approved = AssistanceChooser(self).confirm(proposal)
        # A modal chooser can outlive a reset, pause, shutdown or replacement.
        if (not self._can_review_action() or generation != self._generation or
                history_epoch != self._history_epoch or review_generation != self._action_review_generation or
                not any(item == proposal for _, _, item in self._action_reviews)):
            return
        if not approved:
            self._proposal_cancel_epoch += 1
            cancel=getattr(self.controller,'cancel_proposal',None)
            # The service invalidates all proposals when this request is
            # cancelled. Do not permit a new local review until it settles.
            self._clear_actions()
            if callable(cancel):
                self._preview_cancel_pending = True
                self.state_label.setText('Finishing action cancellation…')
                self._preview_cancel_status_revision = self.state_label.revision
                def cancel_review():
                    if self._closed or generation != self._generation:
                        return {'state':'skipped'}
                    return cancel(proposal.proposal_id)
                self._preview_cancel_job = self._start_job('preview_cancel', cancel_review)
                self._action_job_generations[self._preview_cancel_job] = generation
                self._refresh_controls()
            else:
                self.state_label.setText('Action review closed. Request a new plan.')
            return
        remaining = [{'label': label, 'proposal': item} for _, label, item in self._action_reviews
                     if item.proposal_id != proposal.proposal_id]
        self._show_actions(remaining)
        self.state_label.setText("Running the selected action…")
        cancel_epoch = self._proposal_cancel_epoch
        def execute():
            if (not self._can_review_action() or generation != self._generation or
                    history_epoch != self._history_epoch or cancel_epoch != self._proposal_cancel_epoch):
                return _ACTION_SKIPPED
            return self.controller.execute(proposal.proposal_id)
        job = self._start_job("action", execute)
        self._action_job_generations[job] = generation
        self._action_job_cancel_epochs[job] = cancel_epoch

    def _tail_range_changed(self, *_):
        if self._tail_position is not None:
            self._tail_timer.start(0)

    def _settle_tail(self):
        bar = self.transcript.verticalScrollBar()
        if (self._tail_position == bar.value() and not bar.isSliderDown()
                and not self.transcript.textCursor().hasSelection()):
            bar.setValue(bar.maximum())
            self._tail_position = bar.value()
        else:
            self._tail_position = None

    def _speaker_format(self, speaker):
        author = QTextCharFormat()
        author.setFontWeight(QFont.Weight.Bold)
        # Use warm gold for the reader and sea green for Herizon.
        light = self._theme_mode == "light"
        ink = ("#864512" if light else "#ffbe78") if speaker == "You" else ("#006963" if light else "#70e1d0")
        author.setForeground(QColor(ink))
        return author

    def _append(self, speaker: str, text: str, *, provenance: str | None = None) -> None:
        view = self.transcript
        bar = view.verticalScrollBar()
        previous = bar.value()
        follow = (previous in (bar.maximum(), self._tail_position)
                  and not bar.isSliderDown() and not view.textCursor().hasSelection())
        self._tail_position = None
        cursor = QTextCursor(view.document())
        streaming = self._stream_start is not None
        if streaming:
            cursor.setPosition(min(self._stream_start, view.document().characterCount() - 1))
        else:
            cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()
        if cursor.position() > 0:
            cursor.insertText("\n\n")
        author = self._speaker_format(speaker)
        cursor.insertText(f"{speaker}: ", author)
        if provenance:
            cursor.insertText(provenance + "\n", QTextCharFormat())
        cursor.insertText(str(text).strip(), QTextCharFormat())
        if streaming:
            # Qt positions count UTF-16 code units, including surrogate pairs.
            self._stream_start = cursor.position()
        cursor.endEditBlock()
        bar.setValue(bar.maximum() if follow else previous)
        if follow:
            self._tail_position = bar.value()
            self._tail_timer.start(0)

    def _clear_actions(self) -> None:
        self._action_review_generation += 1
        self._action_reviews = []
        while self.actions_layout.count():
            item = self.actions_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setEnabled(False)
                menu = widget.menu() if isinstance(widget, QPushButton) else None
                if menu is not None:
                    for choice in menu.actions():
                        choice.setEnabled(False)
                    menu.setEnabled(False)
                    menu.close()
                widget.hide()
                widget.deleteLater()
        self.actions_frame.hide()

    def closeEvent(self, event: QCloseEvent) -> None:
        # The window-manager X dismisses chat; it does not stop the desktop
        # client, discard its request, or change the assistance core.
        self._hide_panel()
        if self.chat_show_toggle.isChecked():
            self.bubble.show()
        event.ignore()

    def _shutdown_client(self) -> None:
        """Reserve client teardown for actual application shutdown."""
        self.bubble.hide()
        self.hide()
        self._closed = True
        self._clear_actions()
        self.voice.close()
        self._startup_status_timer.stop()
        self._retry_pending = False
        self._active_request = None
        self._generation += 1
        self.retry_button.hide()
        self._refresh_controls()
        self._request_client_close()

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
    from li.chat_activation import PATH, export_restore, request_restore, service_name, session_bus
    app = QApplication(sys.argv)
    app.setApplicationName("Herizon")
    app.setQuitOnLastWindowClosed(False)
    bus = session_bus()
    if not bus.isConnected():
        print('Herizon chat requires the graphical desktop session bus.', file=sys.stderr)
        return 1
    try:
        service = service_name()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    if not bus.registerService(service):
        return 0 if request_restore(bus) else 1
    bubble = DesktopBubble(create_controller())
    bubble.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    try:
        # Keep the adaptor alive for exactly this GUI owner's lifetime.
        bubble._activation_adaptor = export_restore(bus, bubble)
        if '--restore' in sys.argv[1:]:
            bubble.restore_chat()
        return app.exec()
    finally:
        bubble._shutdown_client()
        bus.unregisterObject(PATH)
        bus.unregisterService(service)


if __name__ == "__main__":
    raise SystemExit(main())
