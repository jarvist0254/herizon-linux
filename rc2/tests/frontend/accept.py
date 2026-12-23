from li.rc_terminal import rc
import subprocess, re, sys, time, pexpect, os
from pathlib import Path
from li.os_controller import CommandCenter
for state in ['failed','uncertain','cancelled','refused','error']:
 assert rc({'state':state})!=0
 assert subprocess.run([sys.executable,'-B','-c','from li.rc_terminal import rc; import sys; sys.exit(rc(dict(state=sys.argv[1])))',state]).returncode==3
assert rc({'state':'observed'})==0
print('RC PASS')
def terminals():
 return [int(p.parent.name) for p in Path('/proc').glob('[0-9]*/comm') if p.read_text().strip().startswith('xfce4-terminal')]
def windows():
 return subprocess.check_output(['xwininfo','-root','-tree'],text=True)
c=CommandCenter()
c.preferences.set_core_enabled(True)
c.preferences.set_privacy_paused(False)
p=subprocess.Popen([sys.executable,'-m','li.os_assistance_service'])
try:
 for _ in range(50):
  time.sleep(.2)
  if c.status().get('ai_enabled'):break
 assert c.status().get('ai_enabled')
 assert not terminals()
 child=pexpect.spawn('/usr/bin/herizon',['--no-color'],encoding='utf8',timeout=22,echo=False)
 child.logfile_read=sys.stdout
 def prompt():child.expect_exact('herizon> ')
 prompt()
 for permit in [False,True]:
  child.sendline('/plan open terminal')
  prompt()
  proposal=re.search('/run ([a-f0-9]+)',child.before).group(1)
  child.sendline('/run '+proposal)
  child.expect('Type "(approve [0-9a-f]+)"')
  assert '"capability_id": "apps.open"' in child.before and '"stable_id": "terminal"' in child.before
  approval=child.match.group(1)
  child.expect_exact('Enter to cancel: ')
  assert not terminals()
  child.sendline(approval if permit else 'no')
  prompt()
  if not permit:
   assert 'Cancelled' in child.before and not terminals()
   child.sendline('/run '+proposal)
   prompt()
   assert 'No pending' in child.before and not terminals()
  else:
   for _ in range(20):
    time.sleep(.2)
    if terminals():break
   print('terminal pids', terminals())
   assert terminals()
   time.sleep(.65)
   if Path('/usr/bin/xwininfo').exists():
    found=[line for line in windows().splitlines() if 'xfce4-terminal' in line.lower()]
    print('Terminal X window',found[:2])
    assert found
   assert 'observed' in child.before
 child.sendline('/run '+proposal)
 prompt()
 assert 'No pending' in child.before and len(terminals())==1
 child.sendline('/exit')
 child.expect(pexpect.EOF)
 child.close()
 assert child.exitstatus==0
 print('APPROVAL PASS')
finally:
 c.close();p.terminate();p.wait(15)

