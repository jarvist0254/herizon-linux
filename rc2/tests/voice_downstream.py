import io,wave,subprocess,time,sys,json
import numpy as np
from li.rc_voice import transcribe_pcm
from li.os_controller import CommandCenter
c=CommandCenter();c.preferences.set_core_enabled(True);c.preferences.set_privacy_paused(False)
p=subprocess.Popen([sys.executable,'-m','li.os_assistance_service'])
try:
 for i in range(60):
  time.sleep(.25)
  if p.poll() is not None:raise RuntimeError('service exited')
  if c.status().get('ai_enabled'):break
 for phrase in ['what time is it','tell me about ram and storage']:
  raw=subprocess.run(['/usr/bin/espeak-ng','-v','en-us+f3','-s','160','-p','70','--stdout',phrase],stdout=subprocess.PIPE,check=True).stdout
  with wave.open(io.BytesIO(raw),'rb') as f:rate=f.getframerate();a=np.frombuffer(f.readframes(f.getnframes()),dtype='<i2').astype(np.float32)
  n=int(len(a)*16000/rate);pcm=np.interp(np.arange(n)*rate/16000,np.arange(len(a)),a).astype('<i2').tobytes()
  t=time.monotonic();asr=transcribe_pcm(pcm);assert asr.needs_review and asr.text
  print('ASR',repr(phrase),repr(asr.text),asr.confidence,'seconds',round(time.monotonic()-t,2),flush=True)
  # This is an explicit synthetic test acceptance, not spoken approval.
  t=time.monotonic();result=c.request(asr.text)
  print('ORCHESTRATOR',round(time.monotonic()-t,2),json.dumps(result,default=str)[:1800],flush=True)
finally:
 p.terminate();p.wait(20)
