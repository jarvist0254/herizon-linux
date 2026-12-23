from baseline import *
from PySide6.QtWidgets import QApplication
from li.desktop_bubble import DesktopBubble
import threading,hashlib
app=QApplication([])
p=start()
orig=c.request
completed=[]
stream=[]
def trace(t,*a,**kw):
    before=time.monotonic()
    parts=[]
    callback=kw.get('on_delta',a[0] if a else None)
    def record(s):
        parts.append(s)
        stream.append(s)
        callback(s)
    r=orig(t,on_delta=record) if callback else orig(t)
    answer=r.get('answer','')
    print(json.dumps(dict(session=r.get('session_id','main'),turn=r.get('turn_id',len(completed)),
        question=t,answer=answer,route=r.get('heads'),reason=r.get('state'),
        tokens=r.get('usage'),chunks=len(parts),raw_equals_final=''.join(parts).strip()==answer if parts else None,
        ms=int((time.monotonic()-before)*1000)),ensure_ascii=False),flush=True)
    completed.append(r)
    return r
c.request=trace
def tick(wait=.03):
    end=time.monotonic()+wait
    while time.monotonic()<end:
        app.processEvents()
        time.sleep(.003)
def until(pred):
    end=time.monotonic()+95
    while not pred():
        tick()
        assert time.monotonic()<end, w.state_label.text()
    tick()
try:
    w=DesktopBubble(c,state_dir='/tmp/lab/window')
    w.toggle_panel()
    until(lambda:not w._signals and w._enabled)
    def send(text,toggle=False):
        before=len(completed)
        stream.clear()
        w.entry.setText(text)
        w._send()
        if toggle:
            until(lambda:bool(stream) or len(completed)>before)
            print('CLOSE_WHILE_STREAMING',bool(stream) and len(completed)==before)
            w.close();tick();w.toggle_panel()
        until(lambda:w._inflight_request is None)
        assert len(completed)==before+1,(before,len(completed))
        r=completed[-1]
        body=w.transcript.toPlainText()
        assert body.count('You: ')==len(completed),body[:1200]
        assert body.count('Herizon: ')==len(completed),body[:1200]
        assert r.get('answer') and r['answer'].strip() in body
        return r
    send('hi')
    demo=send('demonstrate your abilities')
    ram=send('Explain the difference between RAM and storage',True)
    for _ in range(10):
        same=w.transcript.toPlainText()
        w.close();tick();w.toggle_panel();tick()
        assert same==w.transcript.toPlainText()
    print('REOPEN_PASS',10)
    send('What does ls -la do?')
    follow=send('Which one loses its contents without power?')
    stop(p);p=start()
    send('How many days are there in a week?')
    if hasattr(c,'session_id'):
        assert 'ls -la' in demo['answer'] and 'Nothing ran' in demo['answer']
        assert 'RAM' in follow['answer'] and ram.get('usage',{}).get('completion_tokens',0)>5
        assert 'Hi. I can explain commands' not in w.transcript.toPlainText()
        assert len(c.history())==12,len(c.history())
    print('PASS',flush=True)
finally:
    stop(p)

