from baseline import *
from li.rc_commands import *
import threading
p=start()
def test(command,client=c):
 r=client.request(command)
 print(command, r.get('state'),r.get('code'),len(r.get('actions',[])),str(r.get('answer'))[:180].replace('\n',' '),flush=True)
 return r
try:
 for x in ['/help','/help find','/status','/model','/heads','/capabilities','/settings','/doctor','/explain ls -la','/find "sample file"','Find my sample file in the approved test folder','/goal list','/memory','/noca status','/noca capabilities','/noca diagnostics','/noca test','/noca cancel','/cancel','/clear','/history','/exit','/wrong','/plan open terminal','/plan open text editor','/run bad','/resume ../../etc','/plan open terminal; touch /tmp/mustnotexist','/explain ls; touch /tmp/mustnotexist','/find "../forbidden"','/help foo','/new']:
  r=test(x)
  if x.startswith('/plan ') and r.get('actions'):
   ident=r['actions'][0]['id']
   assert test('/run '+ident)['actions']
   c.cancel_proposal(ident)
   assert test('/run '+ident)['code']==4
 sid=c.session_id
 assert sid!='main'
 other=CommandCenter()
 assert test('/resume '+sid,other)['session_id']==sid
 test('What does ls -la do?')
 assert other.history()==c.history() and len(other.history())==2
 assert not test('/resume main',other).get('history') or other.session_id=='main'
 assert test('/resume '+sid,other)['history']==c.history()
 with c._lease(sid):assert test('hi',other)['error']
 assert c.forget(sid)['error']
 assert test('/forget '+sid).get('confirm_forget')
 assert not c.forget(sid)['error']
 assert test('/resume '+sid)['error']
 assert not Path('/tmp/mustnotexist').exists()
 test('/new')
 test('what time is it')
 test('tell me about ram and storage')
 before=c.history()
 test('my password is DUMMY-DO-NOT-KEEP')
 assert c.history()==before
 c.set_retain_conversations(False)
 test('What does ls -la do?')
 assert c.history()==[]
 c.set_retain_conversations(True)
 assert c.history()==before
 print('SESSION PASS')
finally:stop(p)
