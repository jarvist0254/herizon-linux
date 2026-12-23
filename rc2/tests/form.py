import os,sys,time,threading,subprocess,json,pexpect,hashlib
from pathlib import Path
log=Path('/tmp/lab/review.jsonl')
def observe(f,event,arg):
 if event!='call':return
 file=f.f_code.co_filename
 if not file.startswith('/opt/herizon/li/'):return
 name=f.f_code.co_name
 mod=file.rsplit('/',1)[-1]
 if (mod,name) in {('rc_sessions.py','request'),('rc_noca.py','query'),('os_controller.py','execute'),('rc_sessions.py','forget'),('rc_project.py','commit'),('rc_noca.py','_run'),('os_controller.py','_operation')}:
  with log.open('a') as out:print(json.dumps([name,f.f_locals.get('text',f.f_locals.get('args',''))]),file=out)
def instrument():
 sys.setprofile(observe);threading.setprofile(observe)
if sys.argv[1]=='child':
 sys.argv=[sys.argv[0],'--voice','--source','fixture_mic','--sink','voicefixture']
 from li.rc_terminal import main
 instrument()
 raise SystemExit(main())
from baseline import *
mode=sys.argv[1]
def events():
 return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
def check(expected):
 actual=[row for row in events() if row[0]!='_operation']
 print('TRACE',actual)
 assert actual==expected,events()
children=[];tty=None
utterance='Run the supported NOCA test workload'
def play():
 subprocess.run(['paplay','--device=voicefixture','misheard.wav'],check=True,timeout=9)
def setup():
 for m in ['rc_terminal.py','rc_widgets.py','desktop_bubble.py','rc_sessions.py','rc_noca.py','rc_voice.py']:
  print(m,hashlib.sha256((Path('/opt/herizon/li')/m).read_bytes()).hexdigest())
 for exe in ('pipewire','pipewire-pulse','wireplumber'):
  children.append(subprocess.Popen([exe],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL));time.sleep(1)
 for args in (['module-null-sink','sink_name=voicefixture'],['module-remap-source','master=voicefixture.monitor','source_name=fixture_mic']):
  subprocess.run(['pactl','load-module',*args],check=True)
 subprocess.run(['espeak-ng','-v','en-us+m1','-s','155','-w','misheard.wav',utterance],check=True)
 print('SPOKEN',utterance)
def cli():
 global tty
 tty=pexpect.spawn('/usr/bin/python3',['-B','-u','voice_review.py','child'],encoding='utf-8',timeout=25,echo=True,dimensions=(24,80),env=dict(os.environ,TERM='dumb'))
 tty.logfile_read=sys.stdout
 def prompt():tty.expect_exact('herizon> ')
 prompt()
 for selection,final in [('',None),('test','no'),('test','send')]:
  tty.sendline(':noca');tty.expect_exact('Ctrl+C to cancel: ');time.sleep(.65)
  play();time.sleep(.25);tty.sendline('')
  tty.expect_exact('Type an operation, or Enter to discard: ')
  assert 'Transcript for review' in tty.before and 'English recognition' in tty.before
  check([])
  tty.sendline(selection)
  if final:
   tty.expect_exact('Confirm> ')
   assert '/noca '+selection in tty.before
   check([])
   tty.sendline(final)
  prompt()
  if final!='send':
   check([]);assert 'Discarded' in tty.before
  else:assert 'filled and verified three synthetic fields' in tty.before
 check([['request','/noca test'],['query','test'],['_run','']])
 tty.sendline(':record');tty.expect_exact('Ctrl+C to cancel: ');tty.sendcontrol('c');prompt()
 check([['request','/noca test'],['query','test'],['_run','']])
 tty.sendline('/exit');tty.expect(pexpect.EOF)
 tty.close();assert tty.exitstatus==0
def gui():
 from PySide6.QtWidgets import QApplication
 from PySide6.QtGui import QKeyEvent,QMouseEvent
 from PySide6.QtCore import QEvent,QPointF
 from PySide6.QtCore import Qt
 from li.desktop_bubble import DesktopBubble
 app=QApplication([])
 def tick(seconds):
  end=time.monotonic()+seconds
  while time.monotonic()<end:app.processEvents();time.sleep(.01)
 def wait(f):
  end=time.monotonic()+25
  while not f():
   tick(.04);assert time.monotonic()<end
 instrument()
 w=DesktopBubble(c,state_dir='/tmp/lab/window')
 w.toggle_panel();wait(lambda:w._enabled);w.resize(w.minimumWidth(),w.height());tick(.2)
 v=w.voice;v.source='fixture_mic';v.sink='voicefixture'
 def click(widget):
  center=QPointF(widget.rect().center())
  for typ in (QEvent.MouseButtonPress,QEvent.MouseButtonRelease):
   app.sendEvent(widget,QMouseEvent(typ,center,QPointF(widget.mapToGlobal(center.toPoint())),Qt.LeftButton,Qt.LeftButton if typ==QEvent.MouseButtonPress else Qt.NoButton,Qt.NoModifier))
 def key(widget,code,mod=Qt.NoModifier,text=''):
  for event in (QEvent.KeyPress,QEvent.KeyRelease):
   app.sendEvent(widget,QKeyEvent(event,code,mod,text))

 from PySide6.QtWidgets import QDialog,QPushButton,QComboBox,QPlainTextEdit
 from PySide6.QtCore import QTimer
 action=next(x for x in v.options.actions() if x.text()=='NOCA voice review')
 w.entry.setText('draft');action.trigger();tick(.12);assert w.entry.text()=='draft' and not v.listening and v.job is None
 w.entry.clear();action.trigger();wait(lambda:v.listening)
 key(w.entry,Qt.Key_Escape);tick(.5)
 assert not v.listening and not v._noca_review
 check([])
 failures=[];observed=[]
 def decide(choice):
  dlg=app.activeModalWidget()
  if dlg is None:
   QTimer.singleShot(40,lambda:decide(choice));return
  try:
   box=dlg.findChild(QComboBox);view=dlg.findChild(QPlainTextEdit)
   insert=next(x for x in dlg.findChildren(QPushButton) if x.text()=='Insert draft')
   assert box.currentData() is None and not insert.isEnabled() and view.isReadOnly()
   assert not insert.isDefault() and not insert.autoDefault()
   observed.append(view.toPlainText())
   if choice:
    box.setCurrentIndex(box.findData(choice));assert insert.isEnabled()
    insert.click()
   else:dlg.reject()
  except Exception as ex:
   failures.append(repr(ex)); print('ERROR',repr(box.currentData()),insert.isEnabled(),view.isReadOnly(),insert.isDefault(),insert.autoDefault());dlg.reject()
 for row in [json.loads(x) for x in Path('corpus.jsonl').read_text().splitlines()[1:]]:
  QTimer.singleShot(5,lambda:decide(None))
  v.choose_noca(row['transcript'])
  assert not failures and not w.entry.text() and observed[-1]==(row['transcript'] or 'No clear speech.'),failures
 print('raw transcripts with no default or dispatch',len(observed))
 check([])
 for op in ('cancel','capabilities','diagnostics','test','status'):
  QTimer.singleShot(5,lambda:decide(op))
  v.choose_noca('approve yes run the noca test')
  assert w.entry.text()=='/noca '+op
  check([]);w.entry.clear()
 action.trigger();wait(lambda:v.listening);tick(.65);play();tick(.3)
 QTimer.singleShot(60,lambda:decide('test'))
 click(v.button);wait(lambda:v.job is None);tick(.2)
 print('ASR',observed[-1],'draft',w.entry.text())
 assert w.entry.text()=='/noca test' and not failures and not c.history() and not w.actions_frame.isVisible()
 check([])
 click(w.send_button);wait(lambda:w._inflight_request is None);tick(.35)
 print('REPLY',w.transcript.toPlainText())
 assert 'filled and verified three synthetic fields' in w.transcript.toPlainText() and not w.actions_frame.isVisible()
 check([['request','/noca test'],['query','test'],['_run','']])
 w._shutdown_client()
p=start()
try:
 setup()
 if mode=='gui':gui()
 else:cli()
 print(mode,'PASS',events())
finally:
 if tty is not None and tty.isalive():tty.close(force=True)
 for ch in reversed(children):ch.terminate()
 for ch in children:
  try:ch.wait(4)
  except subprocess.TimeoutExpired:ch.kill();ch.wait()
 stop(p)

