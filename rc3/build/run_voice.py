"""Replay speech as audio through an isolated VM-only virtual microphone."""
import json,sys,re,subprocess
from lab import ROOT,request
from interact import send,read


def run(vm,tag,kind):
    assert re.fullmatch(r'(?:lab|clean)[a-z0-9-]+',vm)
    assert re.fullmatch(r'[a-z0-9-]+',tag) and kind in ('terminal','gui')
    dest=ROOT/'evidence'/tag
    dest.mkdir()
    names=['noca_speech.py','voice_e2e.py','voice_gui_e2e.py','gui_e2e.py']
    for item in names:
        send(vm,'terra/'+item,(ROOT/'tools'/item).read_bytes())
    name='voice-'+tag
    task='python3 -Bu voice_e2e.py' if kind=='terminal' else 'python3 -Bu voice_gui_e2e.py gui-voice-'+tag
    suffix="" if kind=='terminal' else f"""
mv -T gui-voice-{tag} /tmp/{name}
cd /tmp
tar czf {name}.tar.gz {name} {name}.log
"""
    cmd=f"""set -eu
test "$(id -u)" = 1000
test -c /dev/vport0p1
test "$(cat /sys/class/virtio-ports/vport0p1/name)" = org.herizon.lab
test ! -e /tmp/{name}.log
test ! -e /tmp/{name}
test -z "$(ls /sys/class/net | grep -vx lo || true)"
mkdir -m 700 -p /tmp/terra
test -O /tmp/terra && test ! -L /tmp/terra || exit 1
cd /tmp/terra
cp -T --remove-destination /p0/terra/noca_speech.py noca_speech.py
for script in gui_e2e.py voice_e2e.py voice_gui_e2e.py; do cp -T --remove-destination /p0/terra/$script $script; done
export XDG_SESSION_ID=$(loginctl show-user "$USER" -p Display --value) XDG_SESSION_TYPE=x11
test -n "$XDG_SESSION_ID"
export P0_PLAYBACK_TRIAL={tag}
set +e
{task} > /tmp/{name}.log 2>/tmp/{name}.err
rc=$?
set -e
{suffix}
exit "$rc"
"""
    rc,data=request(vm,'user',timeout=440,cmd=cmd)
    if data:print(data[-300:])
    for leaf in ('log','err'):
        (dest/('console.'+leaf)).write_bytes(read(vm,name+'.'+leaf))
    if kind=='gui':
        (ROOT/'work'/(name+'.tar.gz')).write_bytes(read(vm,name+'.tar.gz'))
        subprocess.run([sys.executable,'-B',str(ROOT/'tools/unpack.py'),tag,'voice'],check=True)
        events=dest/name/'events.jsonl'
    else:events=dest/'console.log'
    rows=[json.loads(row) for row in events.read_bytes().splitlines()]
    print(tag,'exit',rc,rows[-1],flush=True)
    return rc


if __name__=='__main__':
    raise SystemExit(run(*sys.argv[1:]))
