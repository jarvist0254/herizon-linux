#!/usr/bin/python3
"""Herizon's offline, unprivileged desktop starting point."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

INTRO = (
    "Welcome to Herizon Linux. Start with your files, make the desktop comfortable, "
    "or check this computer. This guide works without an internet connection."
)
GUIDE = """HERIZON LINUX - START HERE

Herizon Voice
Open Voice from Start here or Herizon Chat. Select Listen, say "open files"
and select Finish. English speech stays local. To look up a fact, say
"research planet Mars", enable Online research and review the text before
selecting Search online. Turn it off to stop a lookup.

Your files and apps
Open Files to find your home folder, Documents and Downloads. Double-click a file
to open it. LibreOffice Writer opens .doc and .docx documents; use Save As to choose
the format you need. Removable drives appear in the Files sidebar. Eject a drive
before unplugging it. A live session needs installation or configured persistence
to keep changes after shutdown; check your session before relying on saved work.

Using the keyboard
Tab moves forward between controls; Shift+Tab moves back. Space activates a
checkbox or button, and Enter activates the focused button. Alt+Tab switches
windows. In this guide, use the arrow keys to select a tab. The scrollable sections
also work on a small screen. Press Escape to close this window.

Make the desktop comfortable
The Accessibility tab opens Xfce's own settings for keyboard assistance, fonts,
appearance, displays, pointer and audio. Change one setting at a time and check
that it works for you. Your existing preferences stay in place until you change
them. Screen Reader and On-screen Keyboard are available when their apps are
installed. An unavailable button names the missing app; this guide never
downloads packages automatically.

Language and keyboard
Open &Language and keyboard for the offline language guide and keyboard layout
settings. A keyboard layout and an application's display language are separate
choices. Some language support may require additional packages.

Local assistance
Use the Chat launcher or the Herizon menu to open the local assistant. Basic
desktop tasks keep working if local inference is unavailable. Use Herizon Settings
to review assistance, privacy, and native search choices. Hiding chat and pausing
assistance are separate controls. Read a proposed command or system change before
approving it. This welcome guide does not change your account or security policy.

If something does not work
Run Computer checkup to see current service and package readiness, then open
the full offline manual for help. A checkup result describes this computer now;
it is not a guarantee for every device. Updates or extra apps can need an internet
connection and the normal administrator authentication prompt. Save your work
before signing out, restarting or shutting down from the desktop menu.

Open this guide again from the Herizon menu: Welcome to Herizon.
Terminal fallback: herizon-welcome --text
"""

# Absolute, fixed argument vectors: no shell and no user-supplied command strings.
ACTIONS = {
    "voice": ("Herizon &Voice", "Speak desktop commands offline or review an online lookup", ("/usr/bin/herizon-voice",), ()) ,
    "files": ("Open &Files", "Browse your files and removable drives", ("/usr/bin/exo-open", "--launch", "FileManager"), ()),
    "manual": ("Offline &Manual", "Open the full manual stored on this computer", ("/usr/local/bin/herizon-manual",), ()),
    "settings": ("Desktop sett&ings", "Open the Xfce settings manager", ("/usr/bin/xfce4-settings-manager",), ()),
    "locale": ("&Language and keyboard", "Open the offline language and keyboard guide", ("/usr/bin/python3", "/usr/lib/herizon/locale/launcher.py"), ("/usr/lib/herizon/locale/launcher.py",)),
    "checkup": ("Computer c&heckup", "Open a terminal and inspect this computer", ("/usr/bin/xfce4-terminal", "-H", "-x", "/usr/bin/herizon-checkup"), ("/usr/bin/herizon-checkup",)),
    "accessibility": ("Keyboard assista&nce", "Open sticky, slow and bounce key settings", ("/usr/bin/xfce4-accessibility-settings",), ()),
    "appearance": ("&Fonts and appearance", "Choose readable fonts and an installed theme", ("/usr/bin/xfce4-appearance-settings",), ()),
    "display": ("&Display settings", "Adjust display resolution and scale", ("/usr/bin/xfce4-display-settings",), ()),
    "pointer": ("&Mouse and touchpad", "Adjust pointer speed and button settings", ("/usr/bin/xfce4-mouse-settings",), ()),
    "keyboard": ("&Keyboard settings", "Adjust keyboard repeat and layout", ("/usr/bin/xfce4-keyboard-settings",), ()),
    "audio": ("A&udio settings", "Choose audio devices and adjust volume", ("/usr/bin/pavucontrol",), ()),
    "reader": ("Screen &reader", "Start Orca if it is installed", ("/usr/bin/orca",), ()),
    "onscreen": ("&On-screen keyboard", "Start Onboard if it is installed", ("/usr/bin/onboard",), ()),
}


def availability(key):
    _title, _description, command, required = ACTIONS[key]
    if not Path(command[0]).is_file() or not os.access(command[0], os.X_OK):
        return False, "Unavailable on this installation: " + Path(command[0]).name
    for path in required:
        if not Path(path).is_file():
            return False, "Unavailable on this installation: " + Path(path).name
    return True, "Ready"


def build_window():
    from PySide6.QtCore import QProcess, Qt
    from PySide6.QtGui import QKeySequence, QShortcut
    from PySide6.QtWidgets import (
        QApplication, QHBoxLayout, QLabel, QPushButton, QScrollArea,
        QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
    )

    from PySide6.QtGui import QPainter,QColor,QLinearGradient,QPolygonF,QPainterPath
    from PySide6.QtCore import QPointF,QRectF
    class Panorama(QWidget):
        def __init__(self):
            super().__init__()
            self.setFixedHeight(108)
            self.setAccessibleName("Herizon Linux by JE Horizon")
        def paintEvent(self,event):
            p=QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            w,h=self.width(),self.height()
            clip=QPainterPath()
            clip.addRoundedRect(QRectF(0,0,w,h),10,10)
            p.setClipPath(clip)
            sky=QLinearGradient(0,0,w,h)
            for x,c in [(0,"#102942"),(.37,"#15445c"),(.7,"#468a99"),(.88,"#ffb879"),(1,"#eb8966")]:
                sky.setColorAt(x,QColor(c))
            p.fillRect(self.rect(),sky)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#fff3cc"))
            p.drawEllipse(QPointF(w*.827,52),29,29)
            for c,points in [
                ("#517e88",[(.40,105),(.59,62),(.66,74),(.73,48),(.765,59),(.79,57),(.84,70),(.96,37),(1,44)]),
                ("#255d70",[(.31,108),(.57,78),(.62,51),(.64,47),(.67,33),(.71,56),(.735,59),(.79,81),(.88,68),(.91,70),(1,51)]),
                ("#123d55",[(0,96),(.28,101),(.56,70),(.63,84),(.66,77),(.72,92),(.82,86),(.90,64),(.92,65),(1,36)]),
                ("#0b2b43",[(0,107),(.34,95),(.45,99),(.61,89),(.81,103),(.94,82),(1,78)])]:
                p.setBrush(QColor(c))
                p.drawPolygon(QPolygonF([QPointF(x*w,y) for x,y in points]+[QPointF(w,h),QPointF(0,h)]))
            f=self.font()
            f.setPixelSize(min(32,max(18,int(w*.054))))
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor("#ffffff"))
            p.drawText(22,54,"Herizon Linux")
            f.setPixelSize(15)
            f.setBold(False)
            p.setFont(f)
            p.drawText(24,78,"by JE Horizon")
            p.end()
    class WelcomeWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Welcome to Herizon")
            self.setAccessibleName("Welcome to Herizon")
            self.resize(680, 540)
            self.setMinimumSize(340, 280)
            outer = QVBoxLayout(self)
            outer.setContentsMargins(16,14,16,12)
            outer.setSpacing(9)
            outer.addWidget(Panorama())
            self.setStyleSheet("""
                QTabWidget::pane {border:0;}
                QTabBar::tab {padding:9px 12px; border-bottom:3px solid transparent;}
                QTabBar::tab:selected {border-bottom-color:#29999a; font-weight:bold;}
                QTabBar::tab:focus {background:palette(highlight);color:palette(highlighted-text);}
                QPushButton {text-align:left; padding:8px 12px; border-radius:7px;
                  background:palette(base); color:palette(text);border:2px solid transparent;}
                QPushButton:hover {border-color:#359999;}
                QPushButton:focus,QPushButton:pressed {background:palette(highlight); color:palette(highlighted-text);}
                QScrollArea {border:0;}
                QTextBrowser {padding:12px; border:0;}
            """)
            self.tabs = QTabWidget()
            self.tabs.setAccessibleName("Welcome guide sections")
            outer.addWidget(self.tabs, 1)
            self.buttons = {}
            self._actions_tab("&Start here", ("files", "voice", "manual", "settings", "locale", "checkup"),
                              "")
            self._actions_tab("&Accessibility", ("accessibility", "appearance", "display", "pointer", "keyboard", "audio", "reader", "onscreen"),
                              "Use the desktop's own settings to make text, input and audio comfortable. "
                              "Missing optional apps are listed below their buttons.")
            guide = QTextBrowser()
            guide.setAccessibleName("Offline everyday tasks and keyboard guide")
            guide.setReadOnly(True)
            guide.setOpenExternalLinks(False)
            guide.setOpenLinks(False)
            guide.setPlainText(GUIDE)
            self.tabs.addTab(guide, "Everyday &tasks")
            self.status = QLabel("Tab moves between controls. Esc closes this window.")
            self.status.setWordWrap(True)
            self.status.setAccessibleName("Welcome action status")

            footer = QHBoxLayout()
            footer.addWidget(self.status,1)
            close = QPushButton("&Close")
            close.setAccessibleName("Close Welcome to Herizon")
            close.clicked.connect(self.close)
            footer.addWidget(close)
            outer.addLayout(footer)
            self.close_shortcut = QShortcut(QKeySequence("Escape"), self)
            self.close_shortcut.activated.connect(self.close)
            # Keep every control reachable on 640x480 and with larger system fonts.
            screen = QApplication.primaryScreen()
            if screen:
                area = screen.availableGeometry()
                self.resize(min(760, area.width()-24), min(564, area.height()-56))
            self.tabs.tabBar().setFocus()

        def _actions_tab(self, title, keys, explanation):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setAccessibleName(title.replace("&", "") + " actions")
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            panel = QWidget()
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(0,4,0,4)
            layout.setSpacing(5)
            note = QLabel(explanation)
            note.setWordWrap(True)
            if explanation: layout.addWidget(note)
            for key in keys:
                label, description, _command, _required = ACTIONS[key]
                button = QPushButton(label)
                button.setAccessibleName(label.replace("&", ""))
                
                button.clicked.connect(lambda _checked=False, selected=key: self.launch(selected))
                available, reason = availability(key)
                button.setAccessibleDescription(description if available else reason)
                if not available:
                    button.setText(label + " (unavailable)")
                # Leave unavailable actions focusable so keyboard/screen-reader users
                # can discover why the action is unavailable by activating it.
                button.setToolTip(description if available else reason)
                from PySide6.QtGui import QIcon
                from PySide6.QtCore import QSize
                icons=dict(files="folder",voice="audio-input-microphone",manual="help-browser",
                    settings="preferences-system",locale="preferences-desktop-locale",checkup="utilities-system-monitor",
                    accessibility="preferences-desktop-accessibility",appearance="preferences-desktop-theme",
                    display="video-display",pointer="input-mouse",keyboard="input-keyboard",
                    audio="audio-volume-high",reader="audio-headphones",onscreen="input-keyboard")
                from PySide6.QtWidgets import QStyle
                standard=QStyle.StandardPixmap
                fallback=dict(files=standard.SP_DirIcon,voice=standard.SP_MediaVolume,manual=standard.SP_DialogHelpButton,
                    settings=standard.SP_ComputerIcon,locale=standard.SP_FileDialogDetailedView,checkup=standard.SP_DialogApplyButton)
                icon=QIcon.fromTheme(icons[key])
                if icon.pixmap(23,23).isNull():
                    icon=button.style().standardIcon(fallback.get(key,standard.SP_ArrowRight))
                button.setIcon(icon)
                button.setMinimumHeight(45)
                button.setIconSize(QSize(23,23))
                row=QHBoxLayout()
                row.setSpacing(16)
                row.addWidget(button,4)
                detail = QLabel(description if available else reason)
                detail.setWordWrap(True)
                row.addWidget(detail,5)
                layout.addLayout(row)
                self.buttons[key] = button
            layout.addStretch(1)
            scroll.setWidget(panel)
            self.tabs.addTab(scroll, title)

        def launch(self, key):
            ready, reason = availability(key)
            if not ready:
                self.status.setText(reason + ". Open the offline manual for help.")
                return
            command = ACTIONS[key][2]
            try:
                result = QProcess.startDetached(command[0], list(command[1:]))
                launched = result[0] if isinstance(result, tuple) else result
            except (OSError, RuntimeError):
                launched = False
            if launched:
                self.status.setText("Opened " + ACTIONS[key][0].replace("&", "") + ".")
            else:
                self.status.setText("Could not open " + ACTIONS[key][0].replace("&", "") + ". Try Computer checkup.")

    return WelcomeWindow()


def main(argv=None):
    parser = argparse.ArgumentParser(description=INTRO)
    parser.add_argument("--text", action="store_true", help="print the offline guide without a graphical desktop")
    parser.add_argument("--check", action="store_true", help="report local action availability as JSON without opening apps")
    args = parser.parse_args(argv)
    if args.text:
        print(GUIDE)
        return 0
    if args.check:
        print(json.dumps({key: dict(zip(("available", "message"), availability(key))) for key in ACTIONS}, sort_keys=True))
        return 0
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("The graphical welcome guide needs PySide6. Run herizon-welcome --text for offline help.", file=sys.stderr)
        return 1
    app = QApplication.instance() or QApplication(["herizon-welcome"])
    app.setApplicationName("Herizon Welcome")
    app.setDesktopFileName("herizon-welcome")
    window = build_window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
