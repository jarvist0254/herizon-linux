from baseline import *
import threading
hits=[]
def inspect(f,event,arg):
 if event!='call':return
 file=f.f_code.co_filename
 name=f.f_code.co_name
 if file.endswith('/li/rc_noca.py') and name=='query':hits.append(f.f_locals['args'])
 if file.endswith('/li/os_controller.py') and name=='execute':hits.append('execute')
p=start()
try:
 sys.setprofile(inspect);threading.setprofile(inspect)
 for text in ['do not run the supported NOCA test workload','never run noca test','please do not cancel the NOCA test','noca test no wait stop','stop','stop the current NOCA operation','/noca cancel','/noca status']:
  hits.clear()
  result=c.request(text)
  print(text,'calls',hits,'actions',len(result.get('actions',[])),str(result.get('answer'))[:220],flush=True)
  assert hits==({'stop the current NOCA operation':['cancel'],'/noca cancel':['cancel'],'/noca status':['status']}.get(text,[]))
  assert not result.get('actions')
 print('NEGATION PASS')
finally:stop(p)

