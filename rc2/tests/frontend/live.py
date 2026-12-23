import subprocess,sys,time,os,pexpect,json
from li.os_controller import CommandCenter
c=CommandCenter()
c.preferences.set_core_enabled(True)
c.preferences.set_privacy_paused(False)
p=subprocess.Popen([sys.executable,'-m','li.os_assistance_service'])
try:
 for n in range(50):
  time.sleep(.2)
  assert p.poll() is None
  if c.status().get('ai_enabled'):break
 print('service',c.status().get('service_state'))
 assert c.status()['ai_enabled']
 child=pexpect.spawn('/usr/bin/herizon',['--new','--no-color'],encoding='utf8',timeout=80,echo=False)
 child.logfile_read=sys.stdout
 def prompt():child.expect_exact('herizon> ')
 prompt()
 assert c.session_id=='main'
 for t in ['/status','/doctor','/plan open terminal']:
  child.sendline(t)
  prompt()
 assert '/run ' in child.before,child.before
 import re
 aid=re.search('/run ([^\\s]+)',child.before).group(1)
 child.sendline('/run '+aid)
 child.expect('Enter to cancel: ')
 child.sendline()
 prompt()
 assert 'Cancelled' in child.before
 child.sendline('What does ls -la do?')
 prompt()
 assert 'Traceback' not in child.before
 child.sendline('Write three short sentences about clouds.')
 time.sleep(.35)
 child.sendcontrol('c')
 prompt()
 assert 'Cancelled' in child.before
 child.sendline('/resume main')
 prompt()
 assert c.session_id=='main'
 child.sendline('/exit')
 child.expect(pexpect.EOF)
 child.close()
 assert child.exitstatus==0
 print('LIVE PASS')
finally:
 c.close()
 p.terminate();p.wait(15)

