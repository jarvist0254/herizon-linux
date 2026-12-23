from baseline import *
from li import rc_noca
import threading
for cancel in ('stop','stop noca','cancel noca','/noca cancel','noca stop'):
 result=[]
 t=threading.Thread(target=lambda:result.append(c.request('/noca test')))
 t.start()
 for i in range(200):
  if rc_noca._active:break
  time.sleep(.01)
 assert rc_noca._active
 r=c.request(cancel);t.join(timeout=7)
 print(cancel,r['answer'],result,flush=True)
 assert result and 'cancel' in result[0]['answer'].lower() and not rc_noca._active
print('PASS stop')
