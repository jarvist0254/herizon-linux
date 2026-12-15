"""Shared quiet dark chrome for Herizon's system windows."""
STYLE = '''
QWidget { background:#182630; color:#e5edf3; font-family:"Noto Sans",sans-serif; font-size:14px; }
QLabel#title { font-size:22px; font-weight:650; color:#e5edf3; margin-bottom:2px; }
QLabel#subtitle { color:#a8bac4; font-size:13px; }
QLabel#heads { color:#a8bac4; font-size:12px; }
QLineEdit, QPlainTextEdit, QComboBox { color:#e5edf3; background:#0e1b23; border:1px solid #40545e; padding:10px 12px; border-radius:8px; selection-background-color:#177c88; }
QPlainTextEdit { font-size:14px; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border:2px solid #79d4d9; }
QPushButton, QToolButton { color:#e5edf3; background:#263943; border:1px solid #465d68; padding:9px 12px; border-radius:8px; }
QPushButton:hover, QToolButton:hover { background:#304a55; }
QPushButton:focus, QToolButton:focus, QCheckBox:focus { border:2px solid #79d4d9; }
QPushButton#send { color:#102126; background:#79d4d9; border:0; font-weight:650; }
QPushButton#send:disabled { color:#e5edf3; background:#42545c; }
QCheckBox { color:#e5edf3; spacing:8px; padding:4px 2px; }
QCheckBox::indicator { width:18px; height:18px; }
QLabel#state { color:#b5eff0; background:#20343c; padding:10px 12px; border-radius:8px; font-size:13px; }
QFrame#sheet { background:#182630; border:1px solid #40545e; border-radius:14px; }
'''


def style_window(window, layout):
    window.setStyleSheet(STYLE)
    layout.setContentsMargins(24, 22, 24, 22)
    layout.setSpacing(12)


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
