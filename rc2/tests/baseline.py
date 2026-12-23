from li.os_controller import CommandCenter
from pathlib import Path
import subprocess,sys,time,signal,json
c=CommandCenter()
c.preferences.set_core_enabled(True)
c.preferences.set_privacy_paused(False)
def start():
 p=subprocess.Popen([sys.executable,'-m','li.os_assistance_service'])
 for i in range(35):
  time.sleep(.2)
  if p.poll()!=None:raise RuntimeError(p.returncode)
  if c.status().get('ai_enabled'):break
 print('status',c.status().get('service_state'),flush=True)
 return p
def stop(p):
 p.terminate();p.wait(20)
def ask(t,i):
 a=time.monotonic()
 r=c.request(t)
 print(i,t,round(time.monotonic()-a,3),str(r)[:780],flush=True)
if __name__=='__main__':
 p=start()
 try:
  for i,t in enumerate(['hi','demonstrate your abilities','Explain the difference between RAM and storage','What does ls -la do?','Which one loses its contents without power?','hello','demonstrate your abilities']):ask(t,i)
 finally:stop(p)
