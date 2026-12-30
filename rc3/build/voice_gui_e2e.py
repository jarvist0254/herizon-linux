"""Black-box GUI voice trial, for the disposable Xfce guest only.

Run in /tmp/terra with gui_e2e.py and noca_speech.py beside this script.
No imports from the product or writes to its settings. No hardware microphone.
"""
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

if __name__!='__main__' or Path.cwd()!=Path('/tmp/terra') or os.getuid()==0 or not __debug__:
    raise SystemExit('Run as a normal user inside the disposable guest.')
import gui_e2e as ui
from noca_speech import virtual_microphone,pactl

dest=Path(sys.argv[1])
if not re.fullmatch('gui-voice-[a-z0-9-]+',str(dest)):
    raise SystemExit('Supply a new gui-voice-NAME folder')
dest.mkdir(mode=0o700)
events=(dest/'events.jsonl').open('x',buffering=1)
case='setup'
results={}


def log(event,**data):
    row=dict(at=datetime.now(timezone.utc).isoformat(),case=case,event=event,**data)
    print(json.dumps(row),file=events)
    print(case,event,flush=True)


def shot(tag):
    ui.grab(dest,case+'-'+tag)


def control(name,role=None,dialog=None):
    return next((n for w in ui.windows() if dialog is None or w.get_name()==dialog
                 for n in ui.widget(w) if n.get_name()==name
                 and (not role or n.get_role_name()==role)),None)


def click(name):
    ui.click(ui.wait(lambda:control(name)))


def key(*keys):
    ui.xdo('key','--clearmodifiers','--delay','130',*keys)
    time.sleep(.22)


def audio_menu(noca=False):
    assert ui.xdo('getactivewindow','getwindowname')=='Herizon'
    click('Herizon menu')
    time.sleep(.2)
    # Qt popup menus are not exposed in this build's AT-SPI tree. Audio
    # controls is the final top-level item. The first submenu item is devices.
    key('Up','Right')
    if noca:
        key('Down','Down','Down','Down')
        shot('operation-menu')
    key('Return')


def devices(source,restore=False):
    audio_menu()
    title='Voice devices'
    import json
    row=next(x for x in json.loads(pactl('-f','json','list','sources')) if x['name']==source)
    label=row['description'][:60]
    expected=label if restore else 'Automatic'
    target='Automatic' if restore else label
    combo=ui.wait(lambda:control(expected,'combo box',title),5)
    ui.click(combo)
    key('Home' if restore else 'End','Return')
    ui.wait(lambda:control(target,'combo box',title),4)
    shot('source-reset' if restore else 'source')
    ui.click(ui.wait(lambda:control('OK','button',title)))
    ui.wait(lambda:not control(title,'dialog'))
    log('device',selected=target)


def composer():
    return ui.txt(ui.find('Message Herizon'))


def result(ok,**data):
    results[case]=bool(ok)
    log('result',ok=bool(ok),**data)


def completed():
    if ui.find('Use suggestion'):return 'alternative'
    if ui.find('Unedited speech transcript'):return 'picker'
    if composer():return 'draft'
    if any(s.startswith(('Voice unavailable','Use the NOCA picker','No clear speech.','Mic ','No microphone','Choose a mic')) for s in ui.status()):
        return 'blocked'


def listen(test,phrase,pattern=None,noca=False,op='status'):
    global case
    case=test
    ui.open_panel()
    before=ui.view()
    assert not composer() and not ui.find('Cancel request')
    log('prompt',speech=phrase,noca=noca)
    if noca:audio_menu(True)
    else:click('Record voice message')
    ui.wait(lambda:any('Listening' in s or 'Done or Esc' in s for s in ui.status()),5)
    log('listening',status=ui.status())
    if test=='cancel':
        shot('listening')
        key('Escape')
        ui.wait(lambda:'Voice stopped' in ui.status(),5)
        time.sleep(.4)
        shot('cancelled')
        result(ui.view()==before and not composer() and not ui.find('Cancel request'),status=ui.status())
        return
    time.sleep(.55)
    play(phrase)
    time.sleep(.35)
    click('Record voice message')
    state=ui.wait(completed,45)
    if state=='alternative':
        labels=[n.get_name() for w in ui.windows() if w.get_name()=='Review voice input'
                for n in ui.widget(w) if n.get_role_name()=='label']
        text=next(s for s in labels if 'Possible transcript' in s)
        parsed=re.search(r'Original\n(.*?)\n\nPossible transcript\n(.*?)\n\n',text,re.S)
        assert parsed,text
        original,alternative=parsed.groups()
        choice='Use suggestion' if phrase==alternative else 'Keep original' if phrase==original else 'Cancel'
        log('alternative',raw=original,suggestion=alternative,choice=choice)
        shot('alternative')
        click(choice)
        ui.wait(lambda:not ui.find('Use suggestion'))
        if choice=='Cancel':
            result(False,reason='No matching suggestion')
            return
        state=ui.wait(completed)
    if state=='blocked':
        shot('blocked')
        result(False,status=ui.status())
        return
    if noca:
        assert state=='picker'
        raw=ui.txt(ui.find('Unedited speech transcript'))
        shot('review')
        log('picker',transcript=raw,insert_enabled=ui.enabled(ui.find('Insert draft')))
        assert not ui.enabled(ui.find('Insert draft'))
        if raw!=phrase:
            key('Escape')
            result(False,reason='Different transcript declined')
            return
        box=ui.wait(lambda:control('Choose an operation','combo box','Review NOCA request'))
        ui.click(box)
        key('End','Return')
        title={'status':'Check availability','editor':'Inspect menus in a separate blank Mousepad'}[op]
        ui.wait(lambda:control(title,'combo box','Review NOCA request'),4)
        shot('operation')
        click('Insert draft')
        ui.wait(lambda:composer()=='/noca '+op)
    draft=composer()
    log('draft',text=draft,status=ui.status())
    shot('draft')
    assert ui.view()==before
    if draft!=('/noca '+op if noca else phrase):
        ui.click(ui.find('Message Herizon'))
        key('ctrl+a','BackSpace')
        result(False,reason='Unrecognized draft discarded')
        return
    start=time.time()
    click('Send message')
    # Send returns disabled with an empty draft after a completed turn.
    ui.wait(lambda:ui.view()!=before and not composer() and not ui.find('Cancel request') and
            ui.find('Send message'),65)
    time.sleep(.3)
    after=ui.view()
    text=after[len(before):] if after.startswith(before) else after
    shot('reply')
    answer=text.rsplit('Herizon:',1)[-1]
    result(re.search(pattern,answer,re.I),response=text,status=ui.status(),requests=ui.journal(start))


configured=False
try:
    session=ui.sp.check_output(['loginctl','show-user',str(os.getuid()),'-p','Display','--value'],text=True).strip()
    assert session and session==os.environ['XDG_SESSION_ID'] and os.environ['DISPLAY']==':0'
    log('lab',session=session,uid=os.getuid(),audio='eSpeak NG en-us+m1, 155 wpm, virtual PipeWire source',
        files={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [
            Path(__file__),Path('noca_speech.py'),Path('gui_e2e.py'),
            *(Path('/opt/herizon/li')/f for f in ('rc_voice.py','rc_voice_picker.py','rc_widgets.py','rc_desktop.py'))]})
    ui.open_panel()
    assert not composer()
    ui.send(dict(q='/new'),0,dest,set())
    with virtual_microphone() as (source,play):
        actual=[s.split('\t')[1] for s in pactl('list','short','sources').splitlines()
                if not s.split('\t')[1].endswith('.monitor')]
        assert actual==[source],actual
        try:
            devices(source)
            configured=True
            listen('identity','what is your name',r'\bHerizon\b')
            listen('save','remember my favorite color is blue','saved your favorite color')
            listen('recall','what is my favorite color',r'\bblue\b')
            listen('active','what window is active',r'X11 window 0x[0-9a-f]+ reports PID [1-9]\d*')
            listen('status','check status',r'NVIDIA NOCA',noca=True)
            if Path('/opt/herizon/noca/computer_controller').is_file():
                listen('menus','show menu options',r'enabled menus in a fresh, isolated Mousepad window',noca=True,op='editor')
            listen('cancel','')
        except Exception:
            shot('failure')
            log('error',windows=[(w.get_name(),[(n.get_role_name(),n.get_name()[:75]) for n in ui.widget(w)])
                                 for w in ui.windows()],status=ui.status())
            raise
        finally:
            case='cleanup'
            if ui.xdo('getactivewindow','getwindowname') in ('Review NOCA request','Review voice input','Voice devices'):
                key('Escape')
            if configured:
                ui.open_panel()
                devices(source,restore=True)
finally:
    log('summary',checks=results,remaining=[s for s in pactl('list','short','sources').splitlines() if 'terra_' in s])
    events.close()
expected=7 if Path('/opt/herizon/noca/computer_controller').is_file() else 6
assert len(results)==expected and all(results.values()),results
