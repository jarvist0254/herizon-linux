"""Native desktop command discovery and voice review controls."""
from PySide6.QtCore import Qt, QEvent, Signal, QObject
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QToolButton, QVBoxLayout, QMenu
)


class CommandPicker(QListWidget):
    def __init__(self, entry, parent):
        super().__init__(parent)
        self.entry = entry
        self.setAccessibleName('Herizon commands')
        self.setAccessibleDescription('Use up and down, Enter or Tab to insert, Escape to close.')
        self.setFocusPolicy(Qt.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setMaximumHeight(110)
        self.setMinimumHeight(32)
        self.itemClicked.connect(self.insert_command)
        self.hide()
        entry.installEventFilter(self)
        entry.textChanged.connect(self.search)

    def search(self):
        value = self.entry.text()
        if not value.startswith('/') or value.endswith(' ') or '\n' in value or not self.entry.isEnabled():
            self.hide()
            return
        from li.rc_commands import COMMANDS
        needle = value[1:].casefold()
        self.clear()
        for c in sorted(COMMANDS, key=lambda c: not c.name[1:].startswith(needle)):
            if needle not in (c.name[1:]+' '+c.goal).casefold():
                continue
            text = c.name+'   '+c.goal
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole,c.name)
            item.setData(Qt.AccessibleTextRole,text)
            item.setToolTip(c.syntax+'\n'+c.example)
            self.addItem(item)
        self.setVisible(bool(self.count()))
        if self.count():
            self.setCurrentRow(0)

    def insert_command(self, item):
        if item is None:
            return
        command = item.data(Qt.UserRole)
        self.hide()
        self.entry.setText(command+' ')
        self.entry.moveCursor(QTextCursor.End)
        self.entry.setFocus()

    def eventFilter(self, obj, event):
        if obj is self.entry and event.type()==QEvent.KeyPress and self.isVisible():
            key=event.key()
            if key==Qt.Key_Escape:
                self.hide()
                return True
            if key in (Qt.Key_Up,Qt.Key_Down):
                self.setCurrentRow((self.currentRow()+(1 if key==Qt.Key_Down else -1))%self.count())
                self.scrollToItem(self.currentItem())
                return True
            if key in (Qt.Key_Tab, Qt.Key_Return, Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
                self.insert_command(self.currentItem())
                return True
        return super().eventFilter(obj,event)


class VoiceTools(QObject):
    status = Signal(str)

    def __init__(self, panel):
        super().__init__(panel)
        self.panel=panel
        self.session=None
        self.job=None
        self.source=self.sink=None
        self.listening=False
        self._epoch=0
        self.muted=False
        self.last=''
        self._noca_review=False
        self.button=QToolButton()
        self.button.setText('Mic')
        self.button.setAccessibleName('Record voice message')
        self.button.setToolTip('Start voice input. Press again to finish and review. Alt+R')
        self.button.setFocusPolicy(Qt.StrongFocus)
        self.button.setShortcut('Alt+R')
        self.button.clicked.connect(self.record)
        self.status.connect(self.indicate,Qt.QueuedConnection)
        self.options=panel.menu_button.menu().addMenu('Audio controls')
        self.options.addAction('Microphone and output…',self.devices)
        self.options.addAction('Read latest answer',self.play)
        self.options.addAction('Stop voice',self.stop)
        self.options.addAction('NOCA voice review',self.noca_review)
        mute=self.options.addAction('Mute voice')
        mute.setCheckable(True)
        mute.toggled.connect(self.mute)

    def noca_review(self):
        w=self.panel
        if self.listening or self.job is not None or not w._enabled or self.muted or w._inflight_request is not None:
            w.state_label.setText('Finish current request first.')
            return
        if w.entry.text():
            w.state_label.setText('Clear draft first.')
            w.entry.setFocus()
            return
        self._noca_review=True
        self.record()

    def choose_noca(self,raw):
        from li.rc_voice_picker import CHOICES,CAUTION,draft
        from PySide6.QtWidgets import QLabel,QPushButton
        w=self.panel
        if not w.isVisible() or w._closed:return
        dlg=QDialog(w)
        dlg.setWindowTitle('Review NOCA request')
        layout=QVBoxLayout(dlg)
        layout.addWidget(QLabel('Transcript (English)'))
        output=QPlainTextEdit()
        output.setAccessibleName('Unedited speech transcript')
        output.setPlainText(raw or 'No clear speech.')
        output.setReadOnly(True)
        output.setMaximumHeight(88)
        layout.addWidget(output)
        note=QLabel(CAUTION)
        note.setWordWrap(True)
        layout.addWidget(note)
        choices=QComboBox()
        choices.setAccessibleName('Choose a NOCA operation')
        choices.addItem('Choose an operation',None)
        for name,detail in CHOICES.items():choices.addItem(detail,name)
        layout.addWidget(choices)
        buttons=QDialogButtonBox(QDialogButtonBox.Cancel)
        insert=buttons.addButton('Insert draft',QDialogButtonBox.ActionRole)
        insert.clicked.connect(dlg.accept)
        insert.setEnabled(False)
        for button in buttons.buttons():
            button.setAutoDefault(False)
            button.setDefault(False)
        choices.currentIndexChanged.connect(lambda _:insert.setEnabled(bool(draft(choices.currentData()))))
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        dlg.resize(min(450,w.width()),dlg.sizeHint().height())
        epoch=self._epoch
        if dlg.exec() and epoch==self._epoch and w.isVisible() and w._enabled and not w._closed and not w.entry.text() and w._inflight_request is None:
            command=draft(choices.currentData())
            if command:
                w.entry.setText(command)
                w.entry.moveCursor(QTextCursor.End)
                w.entry.setFocus()
                w.state_label.setText('Review text. Not sent.')
        else:
            w.state_label.setText('Nothing sent.')
        dlg.deleteLater()

    def indicate(self, state):
        if self.panel._closed:
            return
        if state=='capture_complete':
            if self.listening:self.record()
            return
        if state!='idle' and (self.job is not None or self.listening or state=='muted'):
            self.panel.state_label.setText(str(state).capitalize())

    def ensure(self):
        if not self.session:
            if self.panel._closed:raise RuntimeError('Client closed')
            from li.rc_voice import VoiceSession
            self.session=VoiceSession(on_status=self.status.emit)
        return self.session

    def launch(self,name,op):
        if self.panel._closed or self.job is not None:return
        self.job=self.panel._start_job('voice-'+name,op)

    def record(self):
        if self.job is not None:
            self.stop()
            return
        if self.listening:
            self.listening=False
            self.button.setText('Stop')
            self.launch('asr',self.session.finish_capture)
        elif not self.muted and self.panel._enabled and self.panel._inflight_request is None:
            self.panel.state_label.setText('Starting microphone…')
            self.button.setText('Stop')
            epoch=self._epoch
            def capture():
                voice=self.ensure()
                if epoch!=self._epoch:return
                voice.start_capture(self.source)
                if epoch!=self._epoch:voice.cancel()
            self.launch('record',capture)
        else:
            self.panel.state_label.setText('Unmute voice and finish the current request first.')

    def complete(self, job, name, result, error):
        if self.job!=job:
            return
        self.job=None
        w=self.panel
        self.button.setText('Mic')
        if error:
            self._noca_review=False
            self.listening=False
            w.state_label.setText('Voice unavailable. Type instead. '+str(error))
        elif name=='record':
            self.listening=True
            self.button.setText('Done')
            w.state_label.setText('Listening. Done or Esc.')
        elif name=='asr':
            if self._noca_review:
                self._noca_review=False
                self.choose_noca(result.text)
                return
            if not result.text.strip():
                w.state_label.setText('No clear speech. Please try again.')
                return
            w.entry.moveCursor(QTextCursor.End)
            w.entry.insertPlainText((' ' if w.entry.text() else '')+result.text)
            w.entry.setFocus()
            w.state_label.setText('Review text. Not sent.')
        elif name=='devices':
            self.choose_devices(*result)
        elif name=='play':
            w.state_label.setText('Speaking · Esc to stop')

    def devices(self):
        def query():
            from li.rc_voice import audio_devices
            return audio_devices('sources'),audio_devices('sinks')
        self.launch('devices',query)

    def choose_devices(self,sources,sinks):
        dialog=QDialog(self.panel)
        dialog.setWindowTitle('Voice devices')
        layout=QFormLayout(dialog)
        boxes=[]
        for label,values,prev in [('Microphone',sources,self.source),('Output',sinks,self.sink)]:
            box=QComboBox()
            box.setAccessibleName(label)
            box.addItem('System default',None)
            for value in values:box.addItem(value,value)
            box.setCurrentIndex(max(0,box.findData(prev)))
            box.setMinimumContentsLength(15)
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            layout.addRow(label,box)
            boxes.append(box)
        buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec():self.source,self.sink=[b.currentData() for b in boxes]
        dialog.deleteLater()

    def play(self):
        if self.last and not self.listening and not self.muted:
            text=self.last
            self.launch('play',lambda:self.ensure().speak(text,self.sink))
        else:self.panel.state_label.setText('Check mute and microphone, then choose a reply to read.')

    def stop(self):
        self._noca_review=False
        self._epoch+=1
        self.listening=False
        self.job=None
        self.button.setText('Mic')
        if self.session:self.panel._start_job('voice-stop',self.session.cancel)
        self.panel.state_label.setText('Voice stopped')

    def mute(self, value):
        self.muted=value
        if value:self.stop()
        if self.session:self.session.mute(value)

    def close(self):
        self._epoch+=1
        if self.session:self.session.close()


def show_help(parent):
    from li.rc_commands import help_text
    dialog=QDialog(parent)
    dialog.setWindowTitle('Herizon commands')
    layout=QVBoxLayout(dialog)
    view=QPlainTextEdit()
    view.setReadOnly(True)
    view.setAccessibleName('Command reference')
    view.setPlainText(help_text())
    layout.addWidget(view)
    dialog.resize(parent.size())
    dialog.exec()
    dialog.deleteLater()


def confirm_forget(parent,sid):
    dialog=QMessageBox(parent)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setWindowTitle('Delete saved conversation?')
    dialog.setText('Permanently delete conversation '+str(sid)+'? This cannot be undone.')
    dialog.setStandardButtons(QMessageBox.Yes|QMessageBox.Cancel)
    dialog.setDefaultButton(QMessageBox.Cancel)
    return dialog.exec()==QMessageBox.Yes

