"""Shared quiet dark/light chrome for Herizon's system windows."""
from __future__ import annotations

import os
import re
from pathlib import Path

DARK_STYLE = '''
QWidget { background:#182630; color:#e5edf3; font-family:"Noto Sans",sans-serif; font-size:14px; }
QLabel#title { font-size:22px; font-weight:650; color:#e5edf3; margin-bottom:2px; }
QLabel#subtitle { color:#a8bac4; font-size:13px; }
QLabel#heads { color:#a8bac4; font-size:12px; }
QLineEdit, QPlainTextEdit, QComboBox, QListWidget { color:#e5edf3; background:#0e1b23; border:1px solid #40545e; padding:10px 12px; border-radius:8px; selection-background-color:#177c88; }
QPlainTextEdit { font-size:14px; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QListWidget:focus { border:2px solid #79d4d9; }
QPushButton, QToolButton { color:#e5edf3; background:#263943; border:1px solid #465d68; padding:9px 12px; border-radius:8px; }
QPushButton:hover, QToolButton:hover { background:#304a55; }
QPushButton:focus, QToolButton:focus, QCheckBox:focus, QRadioButton:focus { border:2px solid #79d4d9; }
QPushButton#send { color:#102126; background:#79d4d9; border:0; font-weight:650; }
QPushButton#send:disabled { color:#e5edf3; background:#42545c; }
QCheckBox, QRadioButton { color:#e5edf3; spacing:8px; padding:4px 2px; }
QCheckBox::indicator { width:18px; height:18px; }
QGroupBox { border:1px solid #40545e; border-radius:8px; margin-top:10px; padding-top:12px; color:#e5edf3; }
QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 6px; color:#a8bac4; }
QLabel#state { color:#b5eff0; background:#20343c; padding:10px 12px; border-radius:8px; font-size:13px; }
QFrame#sheet { background:#182630; border:1px solid #40545e; border-radius:14px; }
'''

LIGHT_STYLE = '''
QWidget { background:#f3f6f8; color:#13232c; font-family:"Noto Sans",sans-serif; font-size:14px; }
QLabel#title { font-size:22px; font-weight:650; color:#102a36; margin-bottom:2px; }
QLabel#subtitle { color:#495f6b; font-size:13px; }
QLabel#heads { color:#495f6b; font-size:12px; }
QLineEdit, QPlainTextEdit, QComboBox, QListWidget { color:#13232c; background:#ffffff; border:1px solid #bccad3; padding:10px 12px; border-radius:8px; selection-background-color:#0d7480; selection-color:#ffffff; }
QPlainTextEdit { font-size:14px; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QListWidget:focus { border:2px solid #0d7480; }
QPushButton, QToolButton { color:#13232c; background:#e4ecf0; border:1px solid #b5c5cf; padding:9px 12px; border-radius:8px; }
QPushButton:hover, QToolButton:hover { background:#d4e2e9; }
QPushButton:focus, QToolButton:focus, QCheckBox:focus, QRadioButton:focus { border:2px solid #0d7480; }
QPushButton#send { color:#ffffff; background:#0d7480; border:0; font-weight:650; }
QPushButton#send:disabled { color:#5a707c; background:#cdd9e0; }
QCheckBox, QRadioButton { color:#13232c; spacing:8px; padding:4px 2px; }
QCheckBox::indicator { width:18px; height:18px; }
QGroupBox { border:1px solid #c3d1da; border-radius:8px; margin-top:10px; padding-top:12px; color:#13232c; }
QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 6px; color:#495f6b; }
QLabel#state { color:#0b5660; background:#dff1f3; padding:10px 12px; border-radius:8px; font-size:13px; }
QFrame#sheet { background:#f3f6f8; border:1px solid #c3d1da; border-radius:14px; }
'''

BUBBLE_DARK_STYLE = (
    "QToolButton#floatingBubble{color:#102126;background:#79d4d9;border:2px solid #d4f5f4;"
    "border-radius:17px;font-weight:650;padding:5px}"
    "QToolButton#floatingBubble:focus{border:3px solid #102126}"
)
BUBBLE_LIGHT_STYLE = (
    "QToolButton#floatingBubble{color:#ffffff;background:#0d7480;border:2px solid #102a36;"
    "border-radius:17px;font-weight:650;padding:5px}"
    "QToolButton#floatingBubble:focus{border:3px solid #e66a24}"
)

CHOOSER_LIST_DARK_STYLE = (
    "QListWidget { background:#1c2d3c; color:#e3edf2; border:1px solid #537184; }"
    "QListWidget::item { padding:9px; }"
    "QListWidget::item:selected { background:#24586b; color:#ffffff; }"
    "QListWidget::item:hover { background:#2a6172; color:#ffffff; }"
    "QListWidget::item:focus { border:2px solid #79d4d9; }"
    "QListWidget::item:disabled { background:#263440; color:#a5b4be; }"
)
CHOOSER_LIST_LIGHT_STYLE = (
    "QListWidget { background:#ffffff; color:#13232c; border:1px solid #b5c5cf; }"
    "QListWidget::item { padding:9px; }"
    "QListWidget::item:selected { background:#0d7480; color:#ffffff; }"
    "QListWidget::item:hover { background:#dff1f3; color:#102a36; }"
    "QListWidget::item:focus { border:2px solid #0d7480; }"
    "QListWidget::item:disabled { background:#edf2f5; color:#697c87; }"
)

# Backwards-compatible default constant for imports and tests.
STYLE = DARK_STYLE


def detect_theme_mode() -> str:
    """Return 'light' or 'dark' based on the user's current XFCE/Herizon theme."""
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    marker = xdg_cfg / "herizon" / "theme-mode"
    try:
        val = marker.read_text(encoding="utf-8").strip().lower()
        if val in ("light", "dark"):
            return val
    except OSError:
        pass
    xsettings = xdg_cfg / "xfce4" / "xfconf" / "xfce-perchannel-xml" / "xsettings.xml"
    try:
        xml = xsettings.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'name="ThemeName"[^>]*value="([^"]+)"', xml)
        if m:
            name = m.group(1).strip().lower()
            if name and not any(tok in name for tok in ("dark", "noir", "night", "black")):
                return "light"
            return "dark"
    except OSError:
        pass
    return "dark"


def current_style() -> str:
    return LIGHT_STYLE if detect_theme_mode() == "light" else DARK_STYLE


def current_bubble_style() -> str:
    return BUBBLE_LIGHT_STYLE if detect_theme_mode() == "light" else BUBBLE_DARK_STYLE


def current_chooser_list_style() -> str:
    return CHOOSER_LIST_LIGHT_STYLE if detect_theme_mode() == "light" else CHOOSER_LIST_DARK_STYLE


def style_window(window, layout):
    mode = detect_theme_mode()
    window._herizon_theme_mode = mode
    window.setStyleSheet(LIGHT_STYLE if mode == "light" else DARK_STYLE)
    layout.setContentsMargins(24, 22, 24, 22)
    layout.setSpacing(12)
    try:
        from PySide6.QtCore import QTimer
        if getattr(window, "_herizon_theme_timer", None) is None:
            timer = QTimer(window)
            timer.setInterval(2000)
            def _refresh():
                cur = detect_theme_mode()
                if cur != getattr(window, "_herizon_theme_mode", None):
                    window._herizon_theme_mode = cur
                    window.setStyleSheet(LIGHT_STYLE if cur == "light" else DARK_STYLE)
            timer.timeout.connect(_refresh)
            timer.start()
            window._herizon_theme_timer = timer
    except Exception:
        pass


def show_window(window):
    from PySide6.QtGui import QIcon
    window.setWindowIcon(QIcon.fromTheme('herizon-logo'))
    window.adjustSize()
    screen = window.screen()
    if screen is not None:
        geometry = window.frameGeometry()
        geometry.moveCenter(screen.availableGeometry().center())
        window.move(geometry.topLeft())
    window.show()
