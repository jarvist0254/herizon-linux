"""Development VM only. Exercise the signed-in service, never a model-generated command."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

if __name__ != '__main__' or sys.argv[1:] != ['--reviewed-open-mousepad-on-lab1']:
    raise SystemExit('Requires explicit approval to open and close one Mousepad window on lab1.')
if Path.cwd() != Path('/tmp/terra') or not __debug__:
    raise SystemExit('Run only in the approved test overlay.')

from li.os_controller import CommandCenter
from li import rc_desktop, rc_noca, rc_voice_picker


def log(event, data):
    print(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'event': event,
                      'data': data}, ensure_ascii=True), flush=True)


def editors():
    result = {}
    for window in rc_desktop._windows():
        try:
            path = Path('/proc',str(window.pid),'exe').resolve(strict=True)
        except (OSError,ValueError):
            continue
        if path == Path('/usr/bin/mousepad'):
            result[window.window_id] = window.pid
    return result


def xdo(*args):
    return subprocess.check_output(['/usr/bin/xdotool', *args],timeout=4,text=True).strip()


def send(text):
    cmd = rc_desktop.route(text) or text
    if cmd.startswith('/noca '):
        result = rc_noca.query(cmd.split(' ',1)[1])
    else:
        assert cmd.startswith('/desktop ')
        result = desktop.query(cmd.split(' ',1)[1])
    log(text,result)
    return result


log('module hashes', {m.__name__:hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
                      for m in (rc_desktop,rc_noca,rc_voice_picker)})
owner=CommandCenter()
desktop=rc_desktop.Desktop(owner)
try:
    send('noca')
    send('/noca status')
    send('/noca capabilities')
    assert send('what window is active?')['ok']
    assert not send('open calculator')['ok']
    assert not editors()
    assert subprocess.run(['/usr/bin/pgrep','-x','mousepad']).returncode == 1
    p=send('open the text editor')
    assert p['state']=='review' and not editors()
    assert send('cancel desktop action')['state']=='cancelled'
    assert not send('/desktop approve '+p['token'])['ok']
    assert not editors()
    p=send('please launch Mousepad')
    assert p['state']=='review' and 'Mousepad' in p['answer'] and not editors()
    # Explicit test invocation is the reviewer's authority for this exact launch.
    result=send('/desktop approve '+p['token'])
    for _ in range(30):
        if editors(): break
        time.sleep(.1)
    current=editors()
    log('independent /proc + X11',current)
    assert len(current)==1
    window,pid=next(iter(current.items()))
    assert int(xdo('getwindowpid',window))==pid
    try:
        assert result['state']=='observed' and result['pid']==pid and result['window_id']==window
        assert result['activation']=='new_window'
        assert not send('/desktop approve '+p['token'])['ok']
        log('active after launch',send('which app is in focus?'))
    finally:
        assert editors()==current
        xdo('windowclose',window)
        for _ in range(35):
            if not editors():break
            time.sleep(.1)
        log('editor windows remaining', editors())
        assert not editors()
finally:
    desktop.cancel()
    owner.close()
