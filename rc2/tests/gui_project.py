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
 (Path.home()/'Desktop').mkdir(exist_ok=True)
 rejector.stop()
 from PySide6.QtWidgets import QMessageBox
 for accept in [False,True]:
  w.entry.setText('/goal suprise me with a 300 line python script saved on desktop.')
  w.send_button.click();wait()
  key=calls[-1]['project_id']
  def click():
   d=app.activeModalWidget()
   if isinstance(d,QMessageBox):
    print('REVIEW',d.text(),accept,flush=True)
    d.button(QMessageBox.Yes if accept else QMessageBox.Cancel).click()
  rejector.timeout.disconnect();rejector.timeout.connect(click);rejector.start(25)
  w.entry.setText('/run '+key);w.send_button.click();wait()
  f=Path.home()/'Desktop/task_report.py'
  print(w.transcript.toPlainText()[-430:],flush=True)
  assert f.exists()==accept
  if accept:assert 'Verified complete:' in w.transcript.toPlainText()
 print('PASS GUI')
finally:stop(p)
