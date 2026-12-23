from baseline import *
from PySide6.QtWidgets import QApplication
from li.desktop_bubble import DesktopBubble
app=QApplication([])
p=start()
children=[]
def tick(duration):
 end=time.monotonic()+duration
 while time.monotonic()<end:
  app.processEvents(); time.sleep(.005)
def wait_for(f):
 end=time.monotonic()+25
 while not f():
  tick(.035)
  assert time.monotonic()<end
try:
 for exe in ('pipewire','pipewire-pulse','wireplumber'):
  children.append(subprocess.Popen([exe],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL));time.sleep(1)
 subprocess.run(['pactl','load-module','module-null-sink','sink_name=voicefixture'],check=True)
 subprocess.run(['pactl','load-module','module-remap-source','master=voicefixture.monitor','source_name=fixture_mic'],check=True)
 w=DesktopBubble(c,state_dir='/tmp/lab/window')
 w.toggle_panel(); wait_for(lambda:w._enabled)
 v=w.voice
 v.source='fixture_mic'
 v.sink='voicefixture'
 v.button.click();wait_for(lambda:v.listening);tick(.6)
 subprocess.run(['paplay','--device=voicefixture','v2-01.wav'],check=True,timeout=12)
 tick(.3);v.button.click();wait_for(lambda:v.job is None)
 print('recognized',w.entry.text())
 assert 'what time is it' in w.entry.text().lower() and not w.transcript.toPlainText() and not c.history()
 w.send_button.click();wait_for(lambda:w._inflight_request is None)
 print(w.transcript.toPlainText())
 assert 'Local time:' in w.transcript.toPlainText() and not w.actions_frame.isVisible()
 v.play();tick(.3);v.stop()
 v.button.click();wait_for(lambda:v.listening);v.stop();tick(.25)
 assert not v.listening and not w.entry.text()
 w._shutdown_client()
 print('VOICE GUI PASS')
finally:
 for ch in reversed(children):ch.terminate()
 for ch in children:
  try:ch.wait(4)
  except subprocess.TimeoutExpired:ch.kill();ch.wait()
 stop(p)
