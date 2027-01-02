"""Native desktop command discovery and voice review controls."""
import threading
from PySide6.QtCore import Qt, QEvent, Signal, QObject, QTimer, QProcess
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QToolButton, QVBoxLayout, QMenu, QLabel,
    QHBoxLayout, QProgressBar, QWidget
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
        self._attempt=None
        self._stopping=None
        self.muted=False
        self.last=''
        self._noca_review=False
        self.button=QToolButton()
        self.button.setText('Mic')
        self.button.setAccessibleName('Record voice message')
        self.button.setToolTip('Speak for up to 7 seconds. Done to review, Esc to cancel. Alt+R')
        self.button.setFocusPolicy(Qt.StrongFocus)
        self.button.setShortcut('Alt+R')
        self.button.clicked.connect(self.record)
        self.feedback=QWidget()
        rail=QHBoxLayout(self.feedback)
        rail.setContentsMargins(0,0,0,0)
        self.meter=QProgressBar()
        self.meter.setRange(0,100)
        self.meter.setFixedSize(56,10)
        self.meter.setTextVisible(False)
        self.meter.setAccessibleName('Microphone input level')
        rail.addWidget(self.meter)
        self.message=QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.setStyleSheet('font-size:12px;')
        rail.addWidget(self.message,1)
        self.sound=QToolButton()
        self.sound.setText('Input settings')
        self.sound.setAccessibleName('Open Input Devices in Volume Control')
        self.sound.clicked.connect(self.sound_settings)
        rail.addWidget(self.sound)
        self.feedback.hide()
        self.tick=QTimer(self)
        self.tick.setInterval(140)
        self.tick.timeout.connect(self.update_meter)
        self.input_label=''
        self.status.connect(self.indicate,Qt.QueuedConnection)
        self.options=panel.menu_button.menu().addMenu('Audio controls')
        self.options.addAction('Microphone and output…',self.devices)
        self.options.addAction('Read latest answer',self.play)
        self.options.addAction('Stop voice',self.stop)
        self.options.addAction('Choose NOCA operation…',self.manual_noca)
        self.options.addAction('NOCA voice review (picker only)',self.noca_review)
        mute=self.options.addAction('Mute voice')
        mute.setCheckable(True)
        mute.toggled.connect(self.mute)
        self.options.addAction('Open Input Devices…',self.sound_settings)

    def sound_settings(self):
        opened=QProcess.startDetached('/usr/bin/pavucontrol',['--tab=4'])
        if not (opened[0] if isinstance(opened,tuple) else opened):
            self.panel.state_label.setText('Open Volume Control and check Input Devices.')

    def explain(self,text):
        self.tick.stop()
        self.meter.hide()
        self.message.setText(text)
        self.sound.show()
        self.feedback.show()
        self.panel.state_label.setText(text)

    def update_meter(self):
        if not self.listening or not self.session:
            self.tick.stop()
            return
        left,peak,ended=self.session.capture_meter()
        if ended:
            self.record()
            return
        self.meter.setValue(min(100,round((peak/18000)**.5*100)))
        self.message.setText(f'{left}s left · {self.input_label}')

    def clear_feedback(self):
        self.tick.stop()
        self.feedback.hide()

    def manual_noca(self):
        w=self.panel
        if self.listening or self.job is not None or not w._enabled or w._inflight_request is not None:
            w.state_label.setText('Finish the current request first.')
            return
        if w.entry.text():
            w.state_label.setText('Clear the draft before choosing an operation.')
            w.entry.setFocus()
            return
        self.choose_noca(None)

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
        from li.rc_voice_picker import CHOICES,CAUTION,draft,review,permitted
        from PySide6.QtWidgets import QLabel,QPushButton
        w=self.panel
        if not w.isVisible() or w._closed:return
        dlg=QDialog(w)
        dlg.setWindowTitle('Review NOCA request')
        layout=QVBoxLayout(dlg)
        if raw is None:
            allowed=True
            note=QLabel('Choose an operation to insert a draft. No microphone is used. Review the command before sending.')
        else:
            layout.addWidget(QLabel('Transcript (English)'))
            output=QPlainTextEdit()
            output.setAccessibleName('Unedited speech transcript')
            output.setPlainText(raw or 'No clear speech.')
            output.setReadOnly(True)
            output.setMaximumHeight(88)
            layout.addWidget(output)
            summary,allowed=review(raw)
            hint=CAUTION if allowed else 'Nothing will be sent. Close this window and use Choose NOCA operation to start again.'
            note=QLabel(summary+'\n'+hint)
        note.setWordWrap(True)
        layout.addWidget(note)
        choices=QComboBox()
        choices.setEnabled(allowed)
        choices.setAccessibleName('Choose a NOCA operation')
        choices.addItem('Choose an operation',None)
        for name,detail in CHOICES.items():
            if raw is None or permitted(raw,name):
                choices.addItem(detail,name)
        layout.addWidget(choices)
        buttons=QDialogButtonBox(QDialogButtonBox.Cancel)
        insert=buttons.addButton('Insert draft',QDialogButtonBox.ActionRole)
        insert.clicked.connect(dlg.accept)
        insert.setEnabled(False)
        for button in buttons.buttons():
            button.setAutoDefault(False)
            button.setDefault(False)
        choices.currentIndexChanged.connect(lambda _:insert.setEnabled(allowed and bool(draft(choices.currentData()))))
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        dlg.resize(min(450,w.width()),dlg.sizeHint().height())
        epoch=self._epoch
        if dlg.exec() and allowed and epoch==self._epoch and w.isVisible() and w._enabled and not w._closed and not w.entry.text() and w._inflight_request is None:
            command=draft(choices.currentData())
            if command and (raw is None or permitted(raw,choices.currentData())):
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
        if state not in ('idle','listening') and (self.job is not None or self.listening or state=='muted'):
            label = 'Mic off. Checking input…' if state == 'checking_input' else str(state).capitalize()
            self.panel.state_label.setText(label)

    def ensure(self):
        if not self.session:
            if self.panel._closed:raise RuntimeError('Client closed')
            from li.rc_voice import VoiceSession
            self.session=VoiceSession(on_status=self.status.emit)
        return self.session

    def launch(self,name,op):
        if self.panel._closed or self.job is not None or self._stopping is not None:return
        self.job=self.panel._start_job('voice-'+name,op)

    def record(self):
        if self._stopping is not None:return
        if self.job is not None:
            self.stop()
            return
        self.clear_feedback()
        if self.listening:
            self.listening=False
            self.button.setText('Stop')
            self.panel.state_label.setText('Stopping microphone…')
            self.launch('asr',self.session.finish_capture)
        elif not self.muted and self.panel._enabled and self.panel._inflight_request is None:
            self.panel.state_label.setText('Starting microphone…')
            self.button.setText('Stop')
            token=self._attempt=threading.Event()
            voice=self.ensure()
            def capture():
                return voice.start_capture(self.source,self.sink,cancelled=token)
            self.launch('record',capture)
        else:
            self.panel.state_label.setText('Unmute voice and finish the current request first.')

    def complete(self, job, name, result, error):
        if name=='stop' and job==self._stopping:
            self._stopping=None
            self.button.setText('Mic')
            self.button.setEnabled(True)
            if self.panel.isVisible() and self.panel._enabled and self.panel._inflight_request is None:
                self.panel.state_label.setText(str(error) if error else 'Voice stopped')
            return
        if self.job!=job:
            return
        self.job=None
        w=self.panel
        self.button.setText('Mic')
        if error:
            self._noca_review=False
            self.listening=False
            if name in ('record','asr'):
                self.explain(str(error))
            else:
                w.state_label.setText(str(error))
        elif name=='record':
            self.listening=True
            self.button.setText('Done')
            self.input_label=result or 'Microphone'
            self.sound.hide()
            self.meter.show()
            self.feedback.show()
            self.tick.start()
            self.update_meter()
            if not self.listening:return
            w.state_label.setText('Say “check status” or “show menu options”. Done or Esc.' if self._noca_review else 'Listening · Done or Esc')
        elif name=='asr':
            epoch=self._epoch
            w.state_label.setText('Review transcript. Nothing sent.')
            raw=choose_transcript(w,result,self._noca_review)
            if raw is None or epoch!=self._epoch or not w.isVisible() or w._closed or not w._enabled:
                self._noca_review=False
                w.state_label.setText('Voice cancelled. Nothing sent.')
                return
            if self._noca_review:
                self._noca_review=False
                self.choose_noca(raw)
                return
            if not raw.strip():
                self.explain('No clear speech. Check input level or choose a mic in Audio controls.')
                return
            from li.rc_voice_picker import dictation_safe
            if not dictation_safe(raw) or (w.entry.text() and not dictation_safe(w.entry.text()+' '+raw)):
                w.state_label.setText('Use the NOCA picker or type commands manually. Nothing sent.')
                return
            w.entry.moveCursor(QTextCursor.End)
            w.entry.insertPlainText((' ' if w.entry.text() else '')+raw)
            w.entry.setFocus()
            w.state_label.setText('Review text. Not sent.')
        elif name=='devices':
            self.choose_devices(*result)
        elif name=='play':
            w.state_label.setText('Speaking · Esc to stop')

    def devices(self):
        if self.job is not None or self.listening:
            self.panel.state_label.setText('Finish recording first.')
            return
        def query():
            from li.rc_voice import audio_devices,microphone_options
            return *microphone_options(),audio_devices('sinks')
        self.launch('devices',query)

    def choose_devices(self,rows,default,output,sinks):
        from li.rc_voice import select_microphone,mic_label,VoiceError
        dialog=QDialog(self.panel)
        dialog.setWindowTitle('Voice devices')
        layout=QFormLayout(dialog)
        mic,out=QComboBox(),QComboBox()
        mic.addItem('Automatic',None)
        mic.addItem('System default','@DEFAULT_SOURCE@')
        for row in rows:
            mic.addItem(mic_label(row),row['name'])
            mic.setItemData(mic.count()-1,row['name'],Qt.ToolTipRole)
        out.addItem('System default',None)
        for value in sinks:out.addItem(value,value)
        for label,box,prev in [('Microphone',mic,self.source),('Output',out,self.sink)]:
            box.setAccessibleName(label)
            if prev and box.findData(prev)<0:
                box.addItem('Disconnected · '+str(prev)[:60],prev)
            box.setCurrentIndex(max(0,box.findData(prev)))
            box.setMinimumContentsLength(24)
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            layout.addRow(label,box)
        detail=QLabel()
        detail.setTextFormat(Qt.PlainText)
        detail.setWordWrap(True)
        layout.addRow(detail)
        def describe():
            try:
                row=select_microphone(rows,default,out.currentData() or output,mic.currentData())
                text='Mic will use '+mic_label(row)+'.'
            except VoiceError as exc:
                text=str(exc)
            detail.setText(text+'\n\nAutomatic looks for a mic paired with the headset output. '
                'Headphones without a mic need a separate input. For a wired jack or Bluetooth, '
                'check Input Devices and Configuration in Volume Control.')
        mic.currentIndexChanged.connect(describe)
        out.currentIndexChanged.connect(describe)
        describe()
        buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        dialog.resize(min(460,self.panel.screen().availableGeometry().width()-24),dialog.sizeHint().height())
        if dialog.exec():
            self.source,self.sink=mic.currentData(),out.currentData()
            self.clear_feedback()
            self.panel.state_label.setText('Audio selection saved for this window.')
        dialog.deleteLater()

    def play(self):
        if self.last and not self.listening and not self.muted:
            text=self.last
            self.launch('play',lambda:self.ensure().speak(text,self.sink))
        else:self.panel.state_label.setText('Check mute and microphone, then choose a reply to read.')

    def stop(self):
        self.clear_feedback()
        self._noca_review=False
        self._epoch+=1
        self.listening=False
        self.job=None
        if self._attempt:self._attempt.set()
        if self._stopping is not None:return
        if self.session:
            self.button.setEnabled(False)
            self.button.setText('Stop')
            self.panel.state_label.setText('Stopping voice…')
            self._stopping=self.panel._start_job('voice-stop',self.session.cancel)
        else:
            self.button.setText('Mic')
            self.panel.state_label.setText('Voice stopped')

    def mute(self, value):
        self.muted=value
        if value:self.stop()
        if self.session:self.session.mute(value)

    def close(self):
        self.clear_feedback()
        self._epoch+=1
        if self._attempt:self._attempt.set()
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


def choose_transcript(parent,result,noca=False):
    from li.rc_voice_picker import suggestion
    raw=result.text or ''
    alt=suggestion(result,noca=noca)
    if not alt:return raw
    dialog=QMessageBox(parent)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setWindowTitle('Review voice input')
    dialog.setText('Original\n'+raw+'\n\nPossible transcript\n'+alt+'\n\nChoose text to review. Nothing has been sent.')
    original=dialog.addButton('Keep original',QMessageBox.AcceptRole)
    alternate=dialog.addButton('Use suggestion',QMessageBox.ActionRole)
    cancel=dialog.addButton(QMessageBox.Cancel)
    dialog.setDefaultButton(original)
    dialog.setEscapeButton(cancel)
    dialog.exec()
    clicked=dialog.clickedButton()
    dialog.deleteLater()
    if clicked is original:return raw
    if clicked is alternate:return alt
    return None


def confirm_project(parent,response):
    from PySide6.QtWidgets import QLabel
    action=response.get('project_action')
    if action not in ('run','save') or not parent.isVisible():return False
    label='Run in sandbox' if action=='run' else 'Save new file'
    dialog=QDialog(parent)
    dialog.setWindowTitle('Review Python · '+label)
    layout=QVBoxLayout(dialog)
    note=QLabel('Run this draft once in isolation. No Desktop save.' if action=='run'
                else 'Create a new file on the Desktop. No overwrite or execution.')
    note.setWordWrap(True)
    layout.addWidget(note)
    view=QPlainTextEdit()
    view.setReadOnly(True)
    view.setAccessibleName('Complete project review and source')
    view.setPlainText(response['answer'])
    view.setLineWrapMode(QPlainTextEdit.NoWrap)
    layout.addWidget(view)
    buttons=QDialogButtonBox(QDialogButtonBox.Cancel)
    approve=buttons.addButton(label,QDialogButtonBox.AcceptRole)
    approve.setAutoDefault(False)
    cancel=buttons.button(QDialogButtonBox.Cancel)
    cancel.setDefault(True)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    size=parent.screen().availableGeometry()
    dialog.resize(min(780,size.width()-40),min(590,size.height()-70))
    cancel.setFocus()
    ok=dialog.exec()==QDialog.Accepted and parent.isVisible() and not parent._closed
    dialog.deleteLater()
    return ok


def confirm_forget(parent,sid):
    dialog=QMessageBox(parent)
    dialog.setTextFormat(Qt.PlainText)
    dialog.setWindowTitle('Delete saved conversation?')
    dialog.setText('Permanently delete conversation '+str(sid)+'? This cannot be undone.')
    dialog.setStandardButtons(QMessageBox.Yes|QMessageBox.Cancel)
    dialog.setDefaultButton(QMessageBox.Cancel)
    return dialog.exec()==QMessageBox.Yes

