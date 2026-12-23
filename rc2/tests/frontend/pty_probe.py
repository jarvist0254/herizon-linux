import json, subprocess, sys, os, re
from pathlib import Path
import pexpect
def call(args, code=0, stdin=''):
 p=subprocess.run(['/usr/bin/herizon',*args],text=True,input=stdin,capture_output=True,timeout=22)
 print(args,p.returncode,p.stdout[:150],p.stderr[:150])
 assert p.returncode==code,(p.stdout[-300:],p.stderr[-300:])
 assert '\x1b' not in p.stdout
 if '--json' in args:
  data=json.loads(p.stdout)
  assert data['code']==code
  return data
call(['--version'])
call(['--help'])
call(['--json','--prompt','/help'])
call(['--json','--prompt','/nonesuch'],2)
call(['--json','--prompt','/run untrusted'],4)
call(['--json','--prompt','/goal test'],4)
call(['--json','--prompt','/memory remember anything'],4)
call(['--json','--prompt','/goal list'])
call(['--json','--prompt','/memory'])
call(['--json','--prompt','/forget main'],4)
call(['--json'],0,'/history\n')
sid=call(['--new','--json'])['session_id']
assert sid!='main'
assert call(['--json','--prompt','/history'])['session_id']=='main'
assert call(['--json','--resume',sid,'--prompt','/history'])['session_id']==sid
child=pexpect.spawn('/usr/local/bin/herizon',['--no-color'],encoding='utf-8',timeout=15,echo=False)
child.logfile_read=sys.stdout
def prompt():
 child.expect_exact('herizon> ')
prompt()
child.send('/he\t')
child.sendline()
prompt()
assert '/help' in child.before
child.send('\x1b[200~/help\nstatus\x1b[201~')
assert child.expect_exact(['herizon> ',pexpect.TIMEOUT],timeout=.45)==1
child.sendline()
prompt()
assert '/status' in child.before
child.sendline('/help\\')
child.expect_exact('... ')
child.sendline('status')
prompt()
assert '/status' in child.before
child.sendline('/zzz\u2603')
prompt()
assert 'Traceback' not in child.before
child.setwinsize(24,48)
child.sendline('/new')
prompt()
assert 'New conversation' in child.before
child.sendline('/resume main')
prompt()
assert 'Resumed' in child.before
child.sendline('/forget '+sid)
child.expect('Enter to cancel: ')
child.sendline()
prompt()
assert 'Cancelled' in child.before
child.sendline('/forget '+sid)
child.expect('Type "(delete [a-f0-9]+)"')
challenge=child.match.group(1)
child.expect('Enter to cancel: ')
child.sendline(challenge)
prompt()
assert 'Deleted' in child.before
child.sendcontrol('c')
prompt()
child.sendline('/history')
prompt()
child.send('\x1b[A\r')
prompt()
child.sendcontrol('d')
child.expect(pexpect.EOF)
child.close()
assert child.exitstatus==0,child.exitstatus
print('PTY PASS')

