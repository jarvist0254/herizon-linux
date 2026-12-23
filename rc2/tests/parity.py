from baseline import *
from li.desktop_bubble import DesktopBubble
from li.rc_commands import COMMANDS,help_text
from PySide6.QtWidgets import QApplication,QDialog
from PySide6.QtCore import QTimer
import os,shutil
app=QApplication([])
p=start()
rejector=QTimer();rejector.timeout.connect(lambda: app.activeModalWidget().reject() if isinstance(app.activeModalWidget(),QDialog) else None);rejector.start(25)
calls=[]
orig=c.request
def record(t,*a,**kw):
 r=orig(t,*a,**kw);calls.append(r);return r
c.request=record
def tick():
 app.processEvents()
 d=app.activeModalWidget()
 if isinstance(d,QDialog):d.reject()
 time.sleep(.012)
def wait():
 end=time.monotonic()+35
 for _ in range(6):tick()
 while w._signals or w._inflight_request is not None:
  tick()
  assert time.monotonic()<end
 for _ in range(4):tick()
try:
 w=DesktopBubble(c,state_dir='/tmp/lab/window')
 w.toggle_panel();wait()
 cases={'/find':' "sample file"','/resume':' main','/forget':' main','/run':' invalid-id','/noca':' status','/goal':' list','/plan':' open terminal','/explain':' ls -la'}
 for cmd in COMMANDS:
  name=cmd.name
  text=name+cases.get(name,'')
  w.entry.setText(text)
  count=len(calls)
  w.send_button.click()
  wait()
  assert len(calls)==count+1,(text,len(calls),count)
  gui=calls[-1]
  cli=subprocess.run(['herizon','--approval','never','--prompt',text,'--json'],capture_output=True,text=True,cwd='/',timeout=35)
  data=json.loads(cli.stdout)
  print(name,gui.get('state'),gui.get('code'),cli.returncode,str(data)[:98],flush=True)
  assert '\x1b' not in cli.stdout
  if name not in ('/find','/run','/noca','/forget','/plan','/exit'):assert not gui.get('error') and not cli.returncode,(name,gui,cli.stderr)
  if name=='/help':assert help_text()==gui['answer'] and help_text() in data.values()
  if name in ('/run','/forget'):assert cli.returncode==4
  if name=='/plan':assert gui['actions'] and 'Nothing has been launched' in gui['answer']
 print('PARITY PASS',len(COMMANDS))
finally:stop(p)
