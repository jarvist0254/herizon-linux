"""Black-box Herizon desktop trials in a disposable, offline VM.
AT-SPI reads visible controls. X11 sends physical key and pointer events.
No import of Herizon or direct changes to chat, jobs, history or permissions.
"""
from pathlib import Path
import os,subprocess as sp,sys,json,time,re,hashlib,traceback
import gi
gi.require_version('Atspi','2.0')
from gi.repository import Atspi,GLib
from PIL import ImageGrab
assert os.getuid()!=0
Atspi.init()
desktop=Atspi.get_desktop(0)
def flush():
    context=GLib.MainContext.default()
    for i in range(80):
        if not context.pending():break
        context.iteration(False)
def children(n):
    return [n.get_child_at_index(i) for i in range(n.get_child_count())]
def showing(n):
    return n and n.get_state_set().contains(Atspi.StateType.SHOWING)
def enabled(n):
    return n and n.get_state_set().contains(Atspi.StateType.ENABLED)
def txt(n):
    return Atspi.Text.get_text(n,0,-1).replace('\u2029','\n').replace('\u2028','\n')
def widget(n,depth=4):
    if not n or depth<0:return
    yield n
    if depth and n.get_role_name() not in ('text','list','label','button','image'):
        for item in children(n):
            if showing(item):yield from widget(item,depth-1)
def windows():
    flush()
    return [n for a in children(desktop) if a and a.get_name()=='Herizon'
            for n in children(a) if showing(n)]
def find(name):
    return next((n for x in windows() for n in widget(x) if n.get_name()==name),None)
def wait(query,seconds=12):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        flush()
        try:
            n=query()
            if n:return n
        except GLib.Error:pass
        time.sleep(.09)
    raise TimeoutError(str(query))
def xdo(*args):
    return sp.check_output(['xdotool',*map(str,args)],timeout=6,text=True).strip()
def click(n):
    flush()
    assert showing(n) and enabled(n),n.get_name()
    r=n.get_extents(Atspi.CoordType.SCREEN)
    assert min(r.width,r.height)>3 and min(r.x,r.y)>=0
    xdo('mousemove',r.x+r.width//2,r.y+r.height//2,'click','1')
def open_panel():
    if not find('Message Herizon'):
        click(wait(lambda:find('Open Herizon chat')))
    wait(lambda:find('Message Herizon'))
    window=xdo('search','--onlyvisible','--name','^Herizon$').splitlines()
    assert len(window)==1,window
    xdo('windowactivate','--sync',window[0])
    assert xdo('getactivewindow','getwindowname')=='Herizon'
    time.sleep(.25)
    return window[0]
def view():
    return txt(find('Conversation with Herizon'))
def status():
    return [n.get_name() for w in windows() if w.get_name()=='Herizon'
            for n in children(w) if showing(n) and n.get_role_name()=='label' and n.get_name()]
def grab(dest,caption):
    image=ImageGrab.grab()
    image.save(dest/(caption+'.png'),compress_level=2)
def journal(since):
    # Only opaque operation IDs and counts. No payloads or environment.
    r=sp.run(['journalctl','--user','--no-pager','-u','herizon-assistance.service','--since',
              '@'+format(since,'.6f'),'-o','cat'],capture_output=True,text=True,timeout=5)
    return [line for line in r.stdout.splitlines() if line.startswith('Herizon request ')]
def review(w,row,path,prefix,known):
    # The test only authorizes the exact Python preview in this disposable VM.
    name=w.get_name()
    valid={'Review Python · Run in sandbox':'Run in sandbox','Review Python · Save new file':'Save new file'}
    if name not in valid:raise RuntimeError('Unexpected dialog '+name)
    label=valid[name]
    body=wait(lambda:find('Complete project review and source'))
    response=txt(body)
    grab(path,prefix+'-review')
    part=re.search(r'Source preview:\n(.*?)\nEnd of source\.',response,re.S)
    sha=re.search(r'SHA-256 ([a-f0-9]{64})',response)
    approved=(row.get('action')=='approve' and row.get('button')==label and part and sha
              and hashlib.sha256((part[1]+'\n').encode()).hexdigest()==sha[1] and sha[1] in known)
    if approved:
        click(wait(lambda:find(label)))
    else:
        xdo('key','Escape')
    time.sleep(.25)
    if row.get('action')=='approve' and not approved:
        raise RuntimeError('Test authorization did not match reviewed bytes or action')
    return dict(dialog=name,preview=response,approved=bool(approved))
def send(row,seq,dest,known):
    q=row['q']
    prefix='%02d'%seq
    panel=open_panel()
    before=view()
    if row.get('action')=='reopen':
        grab(dest,prefix+'-before-hide')
        xdo('key','--clearmodifiers','alt+F4')
        wait(lambda:not find('Message Herizon'))
        time.sleep(.22)
        grab(dest,prefix+'-hidden')
        open_panel()
        assert view()==before,'conversation changed across reopen'
        grab(dest,prefix+'-reopened')
    entry=wait(lambda:find('Message Herizon'))
    assert txt(entry)=='','Composer not empty'
    click(entry)
    assert xdo('getactivewindow')==panel
    xdo('type','--clearmodifiers','--delay','16','--',q)
    time.sleep(.18)
    assert txt(entry)==q,(txt(entry),q)
    if q.startswith('/') or row.get('capture'):grab(dest,prefix+'-typed')
    send=wait(lambda:find('Send message'))
    wait(lambda:enabled(send),seconds=20)
    start=time.monotonic()
    utc=time.time()
    click(send)
    partial=[]
    decision=None
    cancelled=False
    while time.monotonic()-start<195:
        flush()
        reviews=[w for w in windows() if w.get_name().startswith('Review Python')]
        if reviews and not decision:
            decision=review(reviews[0],row,dest,prefix,known)
            continue
        cancel=find('Cancel request')
        current=view()
        if cancel:
            if row.get('action')=='interrupt' and time.monotonic()-start>.50 and not cancelled:
                click(cancel)
                cancelled=True
            if current!=before:
                s=current[len(before):] if current.startswith(before) else current
                if not partial or partial[-1]['text']!=s:
                    partial.append(dict(seconds=round(time.monotonic()-start,2),text=s))
                    if len(partial)==3:grab(dest,prefix+'-stream')
        elif find('Send message') and not txt(entry):
            if current!=before or q.startswith(('/clear','/reset','/new','/resume')):
                time.sleep(.26)
                if not find('Cancel request'):break
        time.sleep(.12)
    else:raise TimeoutError(q)
    if row.get('action')=='approve' and not decision:raise AssertionError('Missing review for '+q)
    if row.get('action')=='interrupt' and not cancelled:raise AssertionError('No in-progress request')
    # A successful app launch may transfer focus to the new window.
    focused=xdo('getactivewindow','getwindowname')
    if focused!='Herizon':
        grab(dest,prefix+'-effect')
        open_panel()
    after=view()
    added=after[len(before):].strip() if after.startswith(before) else after
    if added.startswith('You: '+q):added=added[len('You: '+q):].lstrip()
    answer=added.removeprefix('Herizon: ').strip()
    grab(dest,prefix+'-result')
    return dict(query=q,answer=answer,status=status(),review=decision,partial=partial,
                elapsed=round(time.monotonic()-start,2),time=utc,focus=focused,
                metrics=journal(utc),reopened=row.get('action')=='reopen')
def main():
    suite=json.loads(Path(sys.argv[1]).read_text())
    dest=Path(sys.argv[2])
    assert dest.parent==Path('/tmp') and dest.name.startswith('gui-')
    dest.mkdir()
    output=(dest/'turns.jsonl').open('x',buffering=1)
    try:
        ids=[]
        known=set()
        token=None
        initial=open_panel()
        print('NORMAL USER',os.getuid(),'Herizon panel',initial,flush=True)
        (dest/'initial.txt').write_text(view())
        for i,row in enumerate(suite['turns'],1):
            if isinstance(row,str):row=dict(q=row)
            q=row['q']
            if row.get('pause'):time.sleep(row['pause'])
            if '<first>' in q:q=q.replace('<first>',ids[0])
            if '<last>' in q:q=q.replace('<last>',ids[-1])
            if '<token>' in q:
                if not token:raise RuntimeError('No reviewed desktop proposal')
                q=q.replace('<token>',token)
            print('SEND',i,q,flush=True)
            result=send({**row,'q':q},i,dest,known)
            print(json.dumps(result,ensure_ascii=False),file=output)
            answer=result['answer']
            print('REPLY',i,result['elapsed'],len(result['partial']),repr(answer[:140]),flush=True)
            for goal in re.findall(r'\bp-[0-9a-f]{12}\b',answer):
                if goal not in ids:ids.append(goal)
            if 'Source preview:' in answer:
                known.update(re.findall(r'SHA-256 ([0-9a-f]{64})\b',answer))
            found=re.search(r'/desktop approve ([0-9a-f]{12})\b',answer)
            if found:token=found[1]
        (dest/'visible.txt').write_text(view())
        print('GUI_FINISHED',flush=True)
    except Exception:
        grab(dest,'failure')
        traceback.print_exc()
        raise
    finally:output.close()
if __name__=='__main__':main()
