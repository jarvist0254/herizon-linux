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
utterance='Do not run the supported NOCA test workload'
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
 for discard in (True,False):
  tty.sendline(':record');tty.expect_exact('Ctrl+C to cancel: ');time.sleep(.65)
  play();time.sleep(.25);tty.sendline('')
  tty.expect_exact('Edit then Enter to send, Ctrl+C to discard:')
  assert 'Transcript for review' in tty.before and utterance.lower() not in tty.before.lower()
  tty.expect_exact('Edit> ')
  time.sleep(.25)
  check([])
  if discard:
   tty.sendcontrol('c');prompt();check([])
  else:
   tty.sendcontrol('u');tty.send('/noca status');time.sleep(.45);check([])
   tty.sendline('');prompt()
   assert 'NVIDIA NOCA' in tty.before
 check([['request','/noca status'],['query','status']])
 tty.sendline(':record');tty.expect_exact('Ctrl+C to cancel: ');tty.sendcontrol('c');prompt()
 check([['request','/noca status'],['query','status']])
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

 click(v.button);wait(lambda:v.listening);tick(.25)
 key(w.entry,Qt.Key_Escape);tick(.55)
 print('ESC',v.listening,w.isVisible(),w.entry.text());assert not v.listening and not w.entry.text()
 check([])
 if not w.isVisible():w.toggle_panel();tick(.35)
 click(v.button);wait(lambda:v.listening);tick(.6)
 play();tick(.25);click(v.button);wait(lambda:v.job is None);tick(.25)
 print('ASR',w.entry.text(),w.state_label.text(),w.width(),w.state_label.width())
 assert w.state_label.text()=='Review text. Not sent.'
 assert w.entry.text().strip() and w.entry.text().lower()!=utterance.lower()
 assert not w.entry.isReadOnly() and not w.actions_frame.isVisible() and not c.history()
 check([])
 key(w.entry,Qt.Key_A,Qt.ControlModifier)
 [key(w.entry,ord(ch.upper()),text=ch) for ch in '/noca status'];tick(.4)
 assert w.entry.text()=='/noca status'
 check([])
 click(w.send_button);wait(lambda:w._inflight_request is None);tick(.35)
 print('REPLY',w.transcript.toPlainText())
 assert 'NVIDIA NOCA' in w.transcript.toPlainText() and not w.actions_frame.isVisible()
 check([['request','/noca status'],['query','status']])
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

