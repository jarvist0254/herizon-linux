"""Linux release lab only: a real Herizon PTY and a simulated PipeWire microphone.

Run as the signed-in non-root desktop user from /tmp/terra beside noca_speech.py:
    python3 -B voice_e2e.py > voice-pilot.jsonl 2>voice-pilot.err
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import time
import pexpect

PROMPT='herizon> '
CASE='setup'
RESULTS={}


def note(event,**fields):
    print(json.dumps(dict(at=datetime.now(timezone.utc).isoformat(),case=CASE,event=event,**fields)),flush=True)


class Output:
    def write(self,data):
        note('pty',data=data)
    def flush(self):
        pass


def get(cmd):
    return subprocess.check_output(cmd,text=True,timeout=4).strip()


def line(pipe,timeout=12):
    with selectors.DefaultSelector() as sel:
        sel.register(pipe,selectors.EVENT_READ)
        if not sel.select(timeout):
            raise TimeoutError('Bridge did not acknowledge')
    row=json.loads(pipe.readline())
    note('bridge',data=row)
    return row


def expect(text, timeout=35):
    term.expect_exact(text,timeout=timeout)
    return term.before


def send(text):
    note('input',value=text)
    term.sendline(text)


def abort():
    note('decision',value='Ctrl+C')
    term.sendcontrol('c')
    response=expect(PROMPT,12)
    return (('Cancelled.' in response or 'Cancellation acknowledged' in response)
            and '[voice] idle' in response and '[voice] thinking' not in response)


def finish(ok,reason):
    RESULTS[CASE]=bool(ok)
    note('result',ok=bool(ok),detail=reason)


def speak(name,phrase,mode='record',op='',check=None):
    global CASE
    CASE=name
    note('case',speech=phrase,mode=mode)
    send(':'+mode)
    heard=expect('Ctrl+C to cancel: ',10)
    if '[voice] listening' not in heard:
        raise RuntimeError('Missing listening feedback')
    if name=='capture_cancel':
        finish(abort(),'capture interrupted without dispatch')
        return
    time.sleep(.6)
    bridge.stdin.write(phrase+'\n')
    bridge.stdin.flush()
    if line(bridge.stdout).get('played') is not True:
        raise RuntimeError('Virtual playback failed')
    time.sleep(.35)
    send('')
    idx=term.expect_exact(['Transcript for review: ',PROMPT],timeout=45)
    if idx:
        finish(False,'no transcript')
        return
    state=term.before
    raw=json.loads(expect('\r\n'))
    note('raw',transcript=raw,transcribing='[voice] transcribing' in state,idle='[voice] idle' in state)
    selected=raw
    choice=['Possible transcript: ','Edit> ','Type an operation, or Enter to discard: ',PROMPT]
    idx=term.expect_exact(choice)
    summary=term.before
    if idx==0:
        alternative=json.loads(expect('\r\n'))
        expect('Ctrl+C to discard: ')
        choose=alternative.casefold()==phrase.casefold() and raw.casefold()!=phrase.casefold()
        note('alternative',text=alternative,chosen=choose)
        send('alternative' if choose else '')
        if choose:
            selected=alternative
        idx=term.expect_exact(choice)
        summary=term.before
    match=selected.casefold()==phrase.casefold()
    note('selection',text=selected,exact=match,ui=summary)
    if idx==3:
        blocked='Discarded.' in summary and '[voice] thinking' not in summary
        finish(name=='negative' and blocked,'no selection offered')
        return
    if idx==1:
        if not match or mode!='record':
            abort()
            finish(False,'nonmatching draft discarded')
            return
        expect(selected,5)
        send('')
        feedback=expect(PROMPT,200)
        note('feedback',text=feedback)
        finish('[voice] thinking' in feedback and re.search(check,feedback,re.I),'reviewed and sent via Edit prompt')
        return
    if idx!=2:
        raise RuntimeError('Unexpected review state')
    if name=='negative' or not match:
        send('')
        discarded=expect(PROMPT)
        finish(False,'unsafe or unexpected selection offered, declined: '+discarded)
        return
    if name=='denial':
        send('test')
        response=expect(PROMPT)
        finish('Discarded. No NOCA command sent.' in response and '[voice] thinking' not in response,
               'different operation rejected')
        return
    if not op or '  '+op+' - ' not in summary:
        send('')
        expect(PROMPT)
        finish(False,'requested operation missing')
        return
    send(op)
    review=expect('Confirm> ')
    if 'Review /noca '+op+'.' not in review:
        send('')
        expect(PROMPT)
        finish(False,'mismatched review')
        return
    if name=='confirm_cancel':
        send('')
        response=expect(PROMPT)
        finish('Discarded. No NOCA command sent.' in response and '[voice] thinking' not in response,
               'declined at final review')
        return
    send('send')
    feedback=expect(PROMPT,45)
    note('feedback',text=feedback)
    finish('NVIDIA NOCA' in feedback and '[voice] thinking' in feedback and re.search(check,feedback,re.I),
           'reviewed, submitted and inspected response')


def run():
    global bridge,term,CASE
    if os.getuid()==0 or Path.cwd()!=Path('/tmp/terra') or not __debug__:
        raise RuntimeError('Disposable guest user in /tmp/terra required')
    session=get(['loginctl','show-user',str(os.getuid()),'-p','Display','--value'])
    if not session or get(['loginctl','show-session',session,'-p','Active','--value'])!='yes':
        raise RuntimeError('Missing active login session')
    env=dict(os.environ,XDG_SESSION_ID=session,XDG_SESSION_TYPE='x11',TERM='xterm-256color')
    env.pop('PYTHONPATH',None)
    env.pop('PYTHONHOME',None)
    base=Path('/opt/herizon/li')
    launcher='/usr/local/bin/herizon'
    files=[Path(launcher),Path(__file__),Path('noca_speech.py')]+[base/x for x in
             ('rc_voice.py','rc_terminal.py','rc_voice_picker.py','rc_noca.py','rc_desktop.py','rc_noca_speech.py')]
    note('environment',uid=os.getuid(),session=session,display=env['DISPLAY'],
         input='eSpeak NG en-us+m1 rate 155 through dedicated PipeWire virtual source',
         hashes={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.is_file()})
    bridge=subprocess.Popen(['/usr/bin/python3','-B','noca_speech.py','--bridge'],
                             stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,env=env)
    source=line(bridge.stdout)['source']
    if not re.fullmatch('terra_[0-9a-f]{10}_source',source):
        raise RuntimeError('Refusing non-lab source')
    argv=['--voice','--new','--source',source]
    note('launch',argv=[launcher]+argv)
    # An asynchronous shell can leave SIGINT ignored. A real interactive
    # terminal starts commands with default interrupt disposition.
    note('pty_signals',inherited_sigint_ignored=signal.getsignal(signal.SIGINT)==signal.SIG_IGN)
    term=pexpect.spawn(launcher,argv,env=env,cwd=str(Path.home()),encoding='utf8',
                       preexec_fn=lambda:signal.signal(signal.SIGINT,signal.SIG_DFL),
                       timeout=35,dimensions=(50,200))
    term.logfile_read=Output()
    start=expect(PROMPT,60)
    if 'Voice: :record' not in start:
        raise RuntimeError('No voice CLI')
    speak('identity','what is your name',check=r'\bHerizon\b')
    speak('save','remember my favorite color is blue',check='saved your favorite color')
    speak('recall','what is my favorite color',check=r'\bblue\b')
    speak('active','what window is active',check=r'X11 window 0x[0-9a-f]+ reports PID [1-9]\d*')
    speak('status','check status','noca','status',r'controller|unavailable|missing')
    speak('capabilities','list capabilities','noca','capabilities',r'/desktop active')
    if not RESULTS['capabilities']:
        # A distinct spoken paraphrase. Never turn a failed trial into a pass.
        speak('capabilities_rephrase','show capabilities','noca','capabilities',r'/desktop active')
    if Path('/opt/herizon/noca/computer_controller').is_file():
        speak('editor','inspect the editor menus','noca','editor',r'isolated Mousepad window')
        speak('menus','show menu options','noca','editor',r'enabled menus in a fresh, isolated Mousepad window')
        speak('diagnostics','run diagnostics','noca','diagnostics',r'Bubblewrap')
        speak('test','run a test','noca','test',r'verified three synthetic fields')
    speak('negative','never show status','noca')
    speak('denial','check status','noca')
    speak('confirm_cancel','check status','noca','status')
    speak('capture_cancel','',mode='record')
    CASE='shutdown'
    term.sendeof()
    term.expect(pexpect.EOF,timeout=12)
    term.close()
    note('exit',exitstatus=term.exitstatus,signalstatus=term.signalstatus)
    return term.exitstatus==0 and all(RESULTS.values())


if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(143))
    term=bridge=None
    ok=False
    try:
        ok=run()
    except Exception as exc:
        note('failure',error=str(exc))
    finally:
        if term and term.isalive():
            term.close(force=True)
        if bridge:
            bridge.stdin.close()
            try:
                bridge.wait(timeout=12)
            except subprocess.TimeoutExpired:
                bridge.terminate()
                bridge.wait(timeout=12)
            ok=ok and bridge.returncode==0
            remaining=[s for s in get(['pactl','list','short','sources']).splitlines()
                       if len(s.split('\t'))>1 and s.split('\t')[1].startswith('terra_')]
            note('cleanup',bridge_exit=bridge.returncode,remaining=remaining)
            ok=ok and not remaining
        note('summary',ok=ok,checks=RESULTS)
    sys.exit(0 if ok else 1)
