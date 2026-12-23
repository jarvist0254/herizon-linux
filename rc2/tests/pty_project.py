from baseline import *
import pty, os, select, re, hashlib
home=Path.home()
dest=home/'Desktop'
dest.mkdir()
p=start()
pid,fd=pty.fork()
if pid==0:os.execv('/usr/bin/herizon',['herizon'])
buf=b''
def wait(pattern):
 global buf
 limit=time.monotonic()+80
 while time.monotonic()<limit:
  m=re.search(pattern,buf)
  if m:
   print(buf[:m.end()].decode(errors='replace'),flush=True)
   buf=buf[m.end():]
   return m
  if select.select([fd],[],[],.5)[0]:buf+=os.read(fd,16384)
 raise AssertionError(buf[-700:])
def send(s):os.write(fd,s.encode()+b'\r')
try:
 wait(b'herizon> ')
 for t in ['hi','gow are you?','what can you do?','make a short python script.. save to desktop.','suprise me 300 line script.','im not sure what to say','nice to meet you.']:
  send(t);wait(b'herizon> ')
 for approve in [False,True]:
  send('/goal suprise me with a 300 line python script saved on desktop.')
  key=wait(rb'/run ([a-f0-9]{24})')[1].decode()
  wait(b'herizon> ')
  send('/run '+key)
  word=wait(rb'Type "(approve [a-f0-9]{6})"')[1].decode()
  wait(b'Enter to cancel: ')
  send(word if approve else '')
  wait(b'herizon> ')
  target=dest/'task_report.py'
  assert target.exists()==approve
  send('/run '+key);wait(b'No pending proposal');wait(b'herizon> ')
 b=target.read_bytes()
 print('PASS PTY',len(b.splitlines()),len(b),hashlib.sha256(b).hexdigest(),flush=True)
 send('/exit');os.waitpid(pid,0)
finally:
 os.close(fd);stop(p)
