"""Drive the real packaged clients in an isolated, already-running P0 VM.

python -B tools/interact.py cleaninst tty-project installed-project
See tests/conversations.json for prompts and authorized VM-only approvals.
"""
import base64, json, re, sys, time, subprocess
from pathlib import Path
from lab import ROOT, request


def send(vm, name, raw):
    rc, n = request(vm,'send',path='/p0/'+name,data=base64.b64encode(raw).decode())
    if rc or int(n)!=len(raw):
        raise RuntimeError('QA staging failed for '+name)


def read(vm, name):
    rc, data = request(vm,'fetch',path='/tmp/'+name)
    if rc:
        raise RuntimeError('Missing guest artifact '+name)
    return data


def run(vm, name, tag):
    assert re.fullmatch(r'(?:clean|lab)[a-z0-9-]+',vm) and re.fullmatch('[a-z0-9-]+',tag)
    cases=json.loads((ROOT/'tests/conversations.json').read_text(encoding='utf-8'))
    case=cases[name]
    kind=case['client']
    assert kind in ('pty','gui')
    src='gui_e2e.py' if kind=='gui' else 'pty_chat.py'
    dest=ROOT/'evidence'/tag
    dest.mkdir()
    raw=json.dumps(case,ensure_ascii=False,indent=2).encode()
    (dest/'suite.json').write_bytes(raw)
    send(vm,tag+'.json',raw)
    send(vm,src,(ROOT/'tools'/src).read_bytes())
    job=kind+'-'+tag
    work=job if kind=='gui' else 'chat-'+tag
    cmd=f"""set -eu
test "$(id -u)" = 1000
test ! -e /tmp/{work}
test ! -e /tmp/{job}.log
export XDG_SESSION_ID=$(loginctl show-user "$USER" -p Display --value) XDG_SESSION_TYPE=x11
test -n "$XDG_SESSION_ID"
nohup python3 -Bu /p0/{src} /p0/{tag}.json /tmp/{work} >/tmp/{job}.log 2>&1 </dev/null &
echo $!
"""
    rc,out=request(vm,'user',cmd=cmd)
    assert rc==0 and out.strip().isdigit(),out[:240]
    pid=int(out)
    print(vm,name,tag,'pid',pid,flush=True)
    deadline=time.monotonic()+max(220,210*len(case['turns']))
    while time.monotonic()<deadline:
        # A single host monitor, retaining failure output even on an early exit.
        rc,data=request(vm,'user',cmd=f"""tail -c 650 /tmp/{job}.log
if test ! -e /proc/{pid}/cmdline || ! grep -Fqa /p0/{tag}.json /proc/{pid}/cmdline; then exit 2; fi""")
        # A failed user program may print a traceback as a legitimate result.
        # Stop only when the driver exits or writes its own final marker.
        if rc or (kind.upper().encode()+b'_FINISHED') in data.splitlines():
            break
        time.sleep(4)
    log=read(vm,job+'.log')
    (dest/'console.log').write_bytes(log)
    if kind=='gui':
        rc,output=request(vm,'user',cmd=f'cd /tmp && tar czf {job}.tar.gz {job} {job}.log')
        assert rc==0,output[:300]
        (ROOT/'work'/(job+'.tar.gz')).write_bytes(read(vm,job+'.tar.gz'))
        subprocess.run([sys.executable,'-B',str(ROOT/'tools/unpack.py'),tag,kind],check=True)
        turns=dest/job/'turns.jsonl'
    else:
        for filename in ('tty.log','turns.jsonl'):
            (dest/filename).write_bytes(read(vm,work+'/'+filename))
        turns=dest/'turns.jsonl'
    if kind.upper().encode()+b'_FINISHED' not in log:
        sys.stdout.buffer.write(log[-750:])
        raise RuntimeError('Client trial did not finish')
    rows=[v for line in turns.read_bytes().splitlines() if (v:=json.loads(line)).get('query')]
    assert len(rows)==len(case['turns'])
    print(tag,len(rows),'interactions captured, not scored',flush=True)


if __name__=='__main__':
    run(*sys.argv[1:])
