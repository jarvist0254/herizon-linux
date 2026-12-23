"""Herizon Voice. Runs only in the signed-in desktop user's session."""
import json
from pathlib import Path
import subprocess
import sys
from PySide6.QtCore import QProcess, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QLineEdit, QPushButton, QLabel, QCheckBox, QComboBox, QPlainTextEdit, QDialog)
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import actions
from wittlet_speech import prepare_speech_text

class Voice(QWidget):
    def __init__(self):
        super().__init__()
        self.job=None
        self.player=None
        self.locked=set()
        self.results=[]
        self.kind=""
        self.setWindowTitle("Herizon Voice")
        self.setWindowIcon(QIcon.fromTheme("audio-input-microphone"))
        area=QApplication.primaryScreen().availableGeometry()
        self.resize(min(690,area.width()-32),min(590,area.height()-54))
        layout=QVBoxLayout(self)
        layout.setContentsMargins(14,8,14,8) if area.height()<600 else layout.setContentsMargins(22,20,22,20)
        layout.setSpacing(8)
        self.setStyleSheet("""
         QWidget {font-family:"Noto Sans"}
         QLabel#heading {font-size: 26px; font-weight: bold}
         QLineEdit,QPlainTextEdit {padding: 8px}
         QPushButton {min-height: 34px; padding: 2px 10px}
         QPushButton#listen {background:#09686d; color:white; border-radius:7px; font-weight:bold}
         QPushButton#listen:checked {background:#99342e}
         QPushButton:focus,QLineEdit:focus,QComboBox:focus {border:2px solid #29999a}
         QPushButton#listen:focus {border:3px solid #fbc36b}
         QLabel#state {background:#143a4b;color:#f0ffff;padding:9px 12px;border-radius:6px}
         QPlainTextEdit {border:1px solid palette(mid);border-radius:6px}
         QLineEdit {border:1px solid palette(mid);border-radius:5px}
        """)
        def row(*widgets):
            r=QHBoxLayout()
            for w in widgets:r.addWidget(w)
            layout.addLayout(r)
        heading=QLabel("Herizon Voice")
        heading.setObjectName("heading")
        self.help_button=QPushButton("Commands")
        self.help_button.clicked.connect(self.commands)
        row(heading,self.help_button)
        layout.itemAt(0).layout().setStretch(0,1)
        self.notice=QLabel("Select Listen, then speak one command in English. Audio stays on this computer.")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.listen=QPushButton("Listen  ·  Alt+V")
        self.listen.setObjectName("listen")
        self.listen.setCheckable(True)
        self.listen.clicked.connect(self.record)
        self.spoken=QCheckBox("Speak replies")
        self.spoken.setChecked(True)
        self.spoken.toggled.connect(lambda on: None if on else self.silence())
        self.cancel=QPushButton("Stop")
        self.cancel.clicked.connect(self.stop)
        row(self.listen,self.spoken,self.cancel)
        self.field=QLineEdit()
        self.field.setMaxLength(300)
        self.field.setAccessibleName("Recognized speech or typed command")
        self.field.setPlaceholderText("Open files, volume up, or research planet Mars")
        self.run=QPushButton("Run command")
        self.run.clicked.connect(self.command)
        self.field.returnPressed.connect(self.command)
        row(self.field,self.run)
        self.internet=QCheckBox("Online research")
        self.internet.setToolTip("Only the reviewed query goes online. Switch off to stop research.")
        self.internet.toggled.connect(self.toggle)
        self.provider=QComboBox()
        self.provider.addItems(["Wikipedia","Wiby"])
        self.provider.setAccessibleName("Research source")
        self.provider.currentTextChanged.connect(self.source_changed)
        self.search=QPushButton("Search online")
        self.search.clicked.connect(self.lookup)
        row(self.internet,self.provider,self.search)
        self.policy=QLabel()
        self.policy.setWordWrap(True)
        layout.addWidget(self.policy)
        self.status=QLabel()
        self.status.setObjectName("state")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setAccessibleName("Reply and sources")
        layout.addWidget(self.output,1)
        self.output.setMinimumHeight(54)
        self.links=QComboBox()
        self.links.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.links.setMinimumContentsLength(12)
        self.links.setAccessibleName("Research result")
        self.browse=QPushButton("Open source")
        self.browse.clicked.connect(self.open_link)
        row(self.links,self.browse)
        self.toggle(False)
        self.status.setText("Ready. Microphone off.")
        self.output.setPlainText("Try “open calculator”, “what time is it” or “open sound settings”.\n\nFor a fact check, enable Online research, say “research planet Mars”, review the text and select Search online.")
        QShortcut(QKeySequence("Alt+V"),self,activated=self.listen.click)
        QShortcut(QKeySequence("Escape"),self,activated=self.stop)

    def commands(self):
        d=QDialog(self)
        d.setWindowTitle("What can I say?")
        box=QVBoxLayout(d)
        text=QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("Say “search GitHub for a project” or “update Debian” to open a review window.\n\nSay OPEN followed by one of these names\n\n"+", ".join(actions.APPS)+
            "\n\nFOLDERS\nOpen "+", open ".join(actions.FOLDERS)+
            "\n\nSOUND\nVolume up, volume down, mute, unmute\n\nDESKTOP\nWhat time is it? What day is it? Disk space. Take a screenshot.\n\nRESEARCH\nSay “research” or “look up” followed by a topic. Check the text, enable research, then press Search online. Escape stops the current task.\n\nOnly exact local commands run. No shell commands, file deletion, or administrator actions.")
        box.addWidget(text)
        d.resize(505,470)
        d.exec()

    def silence(self):
        if self.player:
            self.player.kill()
            self.player.waitForFinished(400)
            self.player.deleteLater()
            self.player=None

    def say(self,text):
        self.silence()
        if not self.spoken.isChecked():return
        line=prepare_speech_text(text).get("text","")
        if not line:return
        self.player=QProcess(self)
        self.player.start("/usr/bin/espeak-ng",["-v","en-us","-s","158","--stdin"])
        self.player.write(line.encode())
        self.player.closeWriteChannel()

    def ready(self):
        active=self.job is not None
        recording=self.kind=="listen"
        self.listen.setEnabled(not active or recording)
        self.listen.setChecked(recording)
        self.listen.setText("Finish listening" if recording else "Listen  ·  Alt+V")
        self.field.setEnabled(not active)
        self.run.setEnabled(not active)
        self.provider.setEnabled(self.internet.isChecked() and not active)
        self.search.setEnabled(self.internet.isChecked() and not active and self.provider.currentText() not in self.locked)
        self.help_button.setEnabled(not active)

    def reset_links(self):
        self.results=[]
        self.links.clear()
        self.links.hide()
        self.browse.hide()

    def source_changed(self,*_):
        self.reset_links()
        self.output.clear()
        self.ready()

    def toggle(self,on):
        if not on:
            self.stop()
            self.reset_links()
            self.output.clear()
            self.status.setText("Online research off.")
        else:
            self.status.setText("Review your topic before sending.")
        self.policy.setText("Only Search online sends the text above to the selected provider. Review it first. Opening a source uses your browser." if on else
            "Offline assistant. Research resets to off when you close this window. Other apps keep their own network access.")
        self.ready()

    def stop(self):
        job=self.job
        self.job=None
        self.kind=""
        if job:
            job.kill()
            job.waitForFinished(500)
            job.deleteLater()
        self.silence()
        self.ready()
        self.status.setText("Stopped. Microphone off.")

    def start(self,kind,exe,args,timeout,payload=None):
        if self.job:return
        self.silence()
        proc=QProcess(self)
        self.job=proc
        self.kind=kind
        self.ready()
        proc.finished.connect(lambda code,_:self.finished(proc,code))
        proc.errorOccurred.connect(lambda err:self.finished(proc,1) if err==QProcess.FailedToStart else None)
        timer=QTimer(proc)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda:self.expire(proc))
        timer.start(timeout)
        proc.start(exe,args)
        if payload is not None:
            proc.write(payload)
            proc.closeWriteChannel()

    def expire(self,proc):
        if self.job is not proc:return
        if self.kind=="listen":
            self.record()
            return
        self.stop()
        self.status.setText("Timed out. No automatic retry.")

    def record(self):
        if self.kind=="listen":
            proc=self.job
            self.job=None
            proc.kill()
            proc.waitForFinished(500)
            data=bytes(proc.readAllStandardOutput())
            proc.deleteLater()
            self.kind=""
            self.ready()
            if len(data)<6400 or len(data)>320000:
                self.status.setText("No usable input. Check Sound Settings → Input Devices.")
                return
            self.status.setText("Microphone off. Recognizing locally…")
            self.start("speech","/usr/bin/python3",["-I","-B",str(HERE/"recognize.py")],18000,data)
        elif not self.job:
            self.field.clear()
            self.reset_links()
            self.output.clear()
            self.status.setText("Listening for up to 7 seconds. Tap Finish or press Escape to discard.")
            self.start("listen","/usr/bin/parec",["--raw","--format=s16le","--channels=1","--rate=16000","--latency-msec=60"],7000)

    def finished(self,proc,code):
        if self.job is not proc:return
        kind=self.kind
        self.job=None
        self.kind=""
        raw=bytes(proc.readAllStandardOutput())
        proc.deleteLater()
        self.ready()
        if kind=="listen":
            self.status.setText("Microphone unavailable. Check Sound Settings or type a command.")
            return
        if kind=="lookup" and not self.internet.isChecked():return
        if kind=="lookup" and code==29:
            self.locked.add(self.provider.currentText())
            self.ready()
            self.status.setText("Provider rate limit reached. This source is paused for this session.")
            return
        if code:
            self.status.setText("Research unavailable. No automatic retry." if kind=="lookup" else "Could not recognize speech. Try typing.")
            return
        try:
            result=json.loads(raw)
            if kind=="speech":
                self.field.setText(result["text"])
                if not result["text"] or result["confidence"]<0.75:
                    self.status.setText("Unclear speech. Check the text before continuing.")
                    return
                self.command()
            else:
                self.show_sources(result)
        except (KeyError,ValueError,TypeError):
            self.status.setText("Incomplete response. Nothing was run.")

    def command(self):
        if self.job:return
        from software_intent import review_target
        target=review_target(self.field.text())
        if target:
            opened=QProcess.startDetached(*target)[0]
            self.status.setText("Review the request in the new window." if opened else "Could not open software tools.")
            return
        mode,name=actions.classify(self.field.text())
        self.reset_links()
        self.output.clear()
        if mode=="offline":
            self.internet.setChecked(False)
            self.status.setText("Online research off.")
            self.say("Online research off.")
            return
        if mode=="research":
            self.status.setText("Review your topic, then select Search online." if self.internet.isChecked() else "Online research is off. Nothing sent.")
            return
        if mode!="local":
            self.status.setText("No matching command. Try Commands for examples.")
            return
        try:
            answer=actions.execute(name)
        except (OSError,subprocess.SubprocessError):
            self.status.setText("Action unavailable. Check the application or sound device.")
            return
        self.status.setText("Local command • "+name)
        self.output.setPlainText(answer)
        if name!="mute":self.say(answer)

    def lookup(self):
        if self.job or not self.internet.isChecked() or not self.search.isEnabled():return
        text=self.field.text().strip()
        mode,value=actions.classify(text)
        if mode=="research":text=value
        from haven_guard import private_outbound as sensitive
        from haven_precautions import caution
        if sensitive(text) or caution(text):
            self.field.clear()
            self.status.setText("Private information blocked. Nothing was sent.")
            return
        if len(text)<2:
            self.status.setText("Enter a topic first.")
            return
        self.reset_links()
        self.output.clear()
        self.status.setText("Checking "+self.provider.currentText()+"…")
        request=dict(text=text,enabled=True,provider=self.provider.currentText())
        self.start("lookup","/usr/bin/python3",["-I","-B",str(HERE/"research.py")],12000,json.dumps(request).encode())

    def show_sources(self,rows):
        if not self.internet.isChecked():return
        self.results=rows
        if not rows:
            self.status.setText("No results for that topic.")
            return
        via=self.provider.currentText()
        self.status.setText("From "+via+" • Check the sources before relying on excerpts.")
        self.output.setPlainText("\n\n".join(f"{n}. {r['title']}\n{r['snippet']}\n{r['url']}" for n,r in enumerate(rows,1)))
        self.links.addItems([r["title"][:35] for r in rows])
        self.links.show()
        self.browse.show()
        self.say(via+" reports. "+rows[0]["snippet"])

    def open_link(self):
        i=self.links.currentIndex()
        if self.internet.isChecked() and 0<=i<len(self.results):
            url=QUrl(self.results[i]["url"])
            if url.scheme() in ("https","http") and url.host() and not url.userInfo():
                QDesktopServices.openUrl(url)

    def closeEvent(self,event):
        self.stop()
        super().closeEvent(event)

if __name__=="__main__":
    app=QApplication(sys.argv)
    app.setApplicationName("Herizon Voice")
    window=Voice()
    window.show()
    sys.exit(app.exec())

