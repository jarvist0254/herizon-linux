from baseline import *
import os,pexpect
p=start()
children=[]
tty=None
try:
 for exe in ('pipewire','pipewire-pulse','wireplumber'):
  children.append(subprocess.Popen([exe],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL));time.sleep(1)
 subprocess.run(['pactl','load-module','module-null-sink','sink_name=voicefixture'],check=True)
 subprocess.run(['pactl','load-module','module-remap-source','master=voicefixture.monitor','source_name=fixture_mic'],check=True)
 tty=pexpect.spawn('/usr/bin/herizon',['--voice','--source','fixture_mic','--sink','voicefixture'],encoding='utf-8',timeout=23,echo=False,cwd='/')
 tty.logfile_read=sys.stdout
 def prompt():tty.expect_exact('herizon> ')
 prompt()
 tty.sendline(':devices');prompt()
 assert 'fixture_mic' in tty.before
 tty.sendline(':record');tty.expect_exact('Ctrl+C to cancel: ');time.sleep(.7)
 subprocess.run(['paplay','--device=voicefixture','v2-01.wav'],check=True,timeout=12)
 time.sleep(.3);tty.sendline('')
 tty.expect_exact('Edit then Enter to send, Ctrl+C to discard:')
 assert 'what time is it' in tty.before.lower()
 assert c.history()==[]
 tty.sendline('')
 prompt()
 assert 'Local time:' in tty.before
 tty.sendline(':play');prompt()
 tty.sendline(':stop');prompt()
 tty.sendline(':mute');prompt()
 tty.sendline(':unmute');prompt()
 tty.sendline('/exit');tty.expect(pexpect.EOF)
 print('VOICE TERMINAL PASS')
finally:
 if tty is not None and tty.isalive():tty.close(force=True)
 for ch in reversed(children):ch.terminate()
 for ch in children:
  try:ch.wait(4)
  except subprocess.TimeoutExpired:ch.kill();ch.wait()
 stop(p)
