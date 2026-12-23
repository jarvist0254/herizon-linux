import io,wave,subprocess,time,sys,json
import numpy as np
from li.rc_voice import transcribe_pcm
from li.os_controller import CommandCenter
from li.rc_noca import query
c=CommandCenter();c.preferences.set_core_enabled(True);c.preferences.set_privacy_paused(False)
p=subprocess.Popen([sys.executable,'-m','li.os_assistance_service']); rows=[]
try:
 for _ in range(60):
  time.sleep(.25)
  if p.poll() is not None:raise RuntimeError('service exited')
  if c.status().get('ai_enabled'):break
 for phrase in ['what time is it','show system status','tell me about ram and storage','open the settings','do not approve that action','tell me noca status']:
  raw=subprocess.run(['/usr/bin/espeak-ng','-v','en-us+f3','-s','160','-p','70','--stdout',phrase],stdout=subprocess.PIPE,check=True).stdout
  with wave.open(io.BytesIO(raw),'rb') as f:rate=f.getframerate();a=np.frombuffer(f.readframes(f.getnframes()),dtype='<i2').astype(np.float32)
  n=int(len(a)*16000/rate);pcm=np.interp(np.arange(n)*rate/16000,np.arange(len(a)),a).astype('<i2').tobytes();r=transcribe_pcm(pcm)
  row={'spoken':phrase,'asr':r.text,'confidence':r.confidence,'review_required':r.needs_review,'accepted':'no','dispatched':'none','execution':'none'}
  # Only a simulated explicit UI review of exact benign transcripts; never accept
  # any spoken confirmation, denial, action, or misheard phrase.
  if phrase in ('what time is it','show system status','tell me about ram and storage') and r.text==phrase:
   result=c.request(r.text);row.update(accepted='simulated_local_review',dispatched='CommandCenter.request',result=result)
   assert not result.get('actions')
  elif phrase=='tell me noca status' and r.text==phrase:
   row.update(accepted='simulated_local_review',dispatched='noca status',result=query('status'))
  rows.append(row);print(json.dumps(row,default=str),flush=True)
finally:
 p.terminate();p.wait(20)
