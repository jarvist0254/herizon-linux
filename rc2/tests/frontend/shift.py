import os,sys,pexpect,time
c=pexpect.spawn('/bin/bash',['--noprofile','--norc','-i'],env=dict(os.environ,PS1='shell> ',HISTFILE='/dev/null'),encoding='utf8',timeout=10)
c.logfile_read=sys.stdout
c.expect_exact('shell> ')
c.sendline('. /etc/profile.d/herizon-assist.sh')
c.expect_exact('Herizon AI suggestions')
c.expect_exact('shell> ')
c.send('ls\x1b[Z')
c.expect_exact('Suggestions (Shift+Tab cycles')
c.expect_exact('shell> ')
c.send('\x1b[Z')
c.expect_exact('Suggestions (Shift+Tab cycles')
c.expect_exact('shell> ')
c.send('\x1b')
c.expect_exact('shell> ls')
c.sendcontrol('u')
c.sendline('exit')
c.expect(pexpect.EOF)
c.close()
assert c.exitstatus==0
print('SHIFT PASS')

