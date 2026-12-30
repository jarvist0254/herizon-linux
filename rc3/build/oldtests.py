"""Run the archived Build 17 native tests unchanged against installed files."""
from lab import request,ROOT
import sys,io,tarfile,base64,re,json,hashlib
vm,tag=sys.argv[1:3]
assert re.fullmatch('[a-z0-9-]+',tag)
old=ROOT.parents[1]/'review17r11/tests'
test=io.BytesIO()
pinned={}
with tarfile.open(fileobj=test,mode='w:gz') as f:
    for item in [*sorted(old.glob('test_*.py')),old/'r8-native-find.json']:
        assert not item.is_symlink() and item.parent.resolve()==old.resolve()
        pinned[item.name]=hashlib.sha256(item.read_bytes()).hexdigest()
        f.add(item,arcname=item.name,recursive=False)
assert len(pinned)==4
tar='/p0/'+tag+'.tar.gz'
status,b=request(vm,'send',path=tar,data=base64.b64encode(test.getvalue()).decode())
assert status==0
dest=ROOT/'evidence'/tag
dest.mkdir()
(dest/'pins.json').write_text(json.dumps(pinned,indent=2))
cmd=f"""set -e
mkdir -m 700 -p /tmp/lab
test -O /tmp/lab && test ! -L /tmp/lab || exit 1
mkdir /tmp/{tag}; cd /tmp/{tag}; tar -xzf {tar}
export PYTHONPATH=/opt/herizon:/opt/herizon/python QT_QPA_PLATFORM=offscreen XDG_SESSION_TYPE=x11 XDG_SESSION_ID=$(loginctl show-user "$USER" -p Display --value)
python3 -B -m unittest discover -s . -p 'test_*.py' -v 2>&1
"""
rc,data=request(vm,'user',cmd=cmd)
(dest/'tests.log').write_bytes(data)
sys.stdout.buffer.write(data[-1600:])
raise SystemExit(rc)
