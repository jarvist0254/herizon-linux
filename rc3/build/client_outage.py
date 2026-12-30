"""Client recovery on an isolated, installed P0 guest, without patching any product file.

Usage from the private root: python -B tools/client_outage.py cleaninst16 gui g-outage
"""
from pathlib import Path
import json,re,sys,subprocess as sp
D=Path(__file__).resolve().parents[1]/'evidence'
sys.path.insert(0,str(D.parent/'tools'))
from interact import read,send,request,ROOT
from chat_audit import report,fetch,txt
vm,kind,tag=sys.argv[1:]
assert __debug__ and re.fullmatch('cleaninst[0-9]+',vm) and re.fullmatch('[tg]-outage[0-9]*',tag)
assert kind in ('pty','gui')
dest=D/tag
dest.mkdir()
job=kind+'-'+tag
folder=job if kind=='gui' else 'chat-'+tag
driver='gui_e2e.py' if kind=='gui' else 'pty_chat.py'
# The user only submits text and asks for status. No code execution or writes are approved.
turns=['/new','My dog is named Hazel.',{'q':'hi','pause':9},'your name?','What is the difference between a mile and a kilometer?',
       'Make a Python script that reads an integer and prints twice its value.','run it','/doctor',
       {'q':'your name?','pause':9},'What is my dog called?','/doctor','Why does a wheel need an axle?']
conf=dict(client=kind,turns=turns)
if kind=='pty':conf.update(args=['--new'])
raw=json.dumps(conf,indent=2).encode()
(dest/'suite.json').write_bytes(raw)
send(vm,tag+'.json',raw)
send(vm,driver,(ROOT/'tools'/driver).read_bytes())
# Keep supervision active. Temporarily move the verified guest asset within
# its root-owned directory. The guest is disposable and the bytes never change.
guest="""set -eu
test "$(id -u)" = 0
test "$(getent passwd 1000 | cut -d: -f1)" = review3
test "$(findmnt / -n -o SOURCE)" = /dev/vda1
test "$(cat /sys/class/virtio-ports/vport0p1/name)" = org.herizon.lab
test "$(ls /sys/class/net)" = lo
test ! -e /tmp/@FOLDER
test ! -e /tmp/@JOB.log
python3 -Bu - <<'GUEST'
import json,time,subprocess as sp,sys,os,hashlib
from pathlib import Path
assert __debug__ and Path('/dev/vport0p1').is_char_device()
assert sp.check_output(['systemd-detect-virt','--vm'],text=True).strip() in ('qemu','kvm','microsoft')
env=dict(HOME='/home/review3',USER='review3',LOGNAME='review3',XDG_RUNTIME_DIR='/run/user/1000',
         XAUTHORITY='/home/review3/.Xauthority',DISPLAY=':0',DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1000/bus',
         PATH='/usr/local/bin:/usr/bin:/bin:/usr/sbin',LANG='C.UTF-8',TERM='xterm-256color',
         XDG_SESSION_TYPE='x11',XDG_SESSION_ID=sp.check_output(['loginctl','show-user','review3','-p','Display','--value'],text=True).strip())
assert env['XDG_SESSION_ID']
prefix=['/usr/sbin/runuser','-u','review3','--']
unit='herizon-assistance.service'
model=Path('/opt/herizon/controller/Qwen3-0.6B-Q8_0.gguf')
def verify():
    assert model.resolve()==model and model.is_file() and model.stat().st_uid==0
    with model.open('rb') as f:sha=hashlib.file_digest(f,'sha256').hexdigest()
    assert sha=='9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031'
    print(json.dumps(dict(time=time.time(),model_sha256=sha,inode=model.stat().st_ino)))
    return model.stat().st_ino
def service(action):
    p=sp.run(prefix+['systemctl','--user',action,unit],cwd=env['HOME'],env=env,
             capture_output=True,text=True,timeout=30,check=True)
    print(json.dumps(dict(time=time.time(),action=action,rc=p.returncode,out=p.stdout.strip(),err=p.stderr.strip())))
def wait_turn(n):
    end=time.monotonic()+110
    while time.monotonic()<end and proc.poll() is None:
        read=sp.run(prefix+['/usr/bin/head','-c','131072','/tmp/@FOLDER/turns.jsonl'],
                    cwd=env['HOME'],env=env,capture_output=True,timeout=5)
        if sum(b'"query":' in line for line in read.stdout.splitlines())>=n:
            print(json.dumps(dict(time=time.time(),turn=n)))
            return
        time.sleep(.25)
    raise RuntimeError('Driver failed before turn '+str(n))
service('is-active')
inode=verify()
assert not any(str(model)==r.split()[4] for r in Path('/proc/self/mountinfo').read_text().splitlines())
# The virtio helper and the service manager have different mount namespaces.
# A bind mount only visible to the helper does not exercise server failure.
def service_pid():
    return int(sp.check_output(prefix+['systemctl','--user','show',unit,'-p','MainPID','--value'],env=env))
def check_views(present):
    live=service_pid()
    ui=int(sp.check_output(['pgrep','-u','1000','-fx','/usr/bin/python3 -m li.desktop_bubble']))
    for pid in (os.getpid(),ui,live):
        assert pid>1
        process=Path('/proc')/str(pid)
        view=(process/'root'/str(model)[1:])
        assert view.parent.samefile(model.parent)
        if present:
            assert view.samefile(model) and view.stat().st_ino==inode
        else:
            try:view.stat()
            except FileNotFoundError:pass
            else:raise RuntimeError('Still available to '+str(pid))
        print(json.dumps(dict(time=time.time(),pid=pid,mount=os.readlink(process/'ns/mnt'),present=present)))
    return live
old=check_views(True)
assert model.parent.stat().st_uid==0 and not model.parent.stat().st_mode&0o022
held=model.with_name('.p0-hold-@TAG')
assert not os.path.lexists(held)
with open('/tmp/@JOB.log','xb') as log:
    proc=sp.Popen(prefix+[sys.executable,'-Bu','/p0/@DRIVER','/p0/@TAG.json','/tmp/@FOLDER'],
                  stdout=log,stderr=sp.STDOUT,cwd=env['HOME'],env=env)
try:
    wait_turn(2)
    model.rename(held)
    assert held.stat().st_ino==inode and not os.path.lexists(model)
    service('restart')
    service('is-active')
    assert check_views(False)!=old
    assert sp.run(['pgrep','-u','1000','-x','llama-server']).returncode==1
    wait_turn(8)
    service('is-active')
    check_views(False)
finally:
    if os.path.lexists(held):
        assert held.stat().st_ino==inode and not os.path.lexists(model)
        held.rename(model)
    assert verify()==inode
    service('start')
    service('is-active')
    check_views(True)
print(json.dumps(dict(client_exit=proc.wait(timeout=150))))
GUEST
"""
for tok,val in [('FOLDER',folder),('JOB',job),('DRIVER',driver),('TAG',tag)]:
    guest=guest.replace('@'+tok,val)
rc,out=request(vm,'admin',cmd=guest,timeout=420)
(dest/'cycle.log').write_bytes(out)
print(out.decode('utf-8','replace')[-1100:])
log=read(vm,job+'.log')
(dest/'console.log').write_bytes(log)
if kind=='gui':
    ok,info=request(vm,'user',cmd=f'cd /tmp && tar czf {job}.tar.gz {job} {job}.log')
    assert ok==0,info[:300]
    (ROOT/'work'/(job+'.tar.gz')).write_bytes(read(vm,job+'.tar.gz'))
    sp.run([sys.executable,'-B',str(ROOT/'tools/unpack.py'),tag,kind],check=True)
else:
    for filename in ('tty.log','turns.jsonl'):
        (dest/filename).write_bytes(read(vm,folder+'/'+filename))
assert rc==0 and (kind.upper().encode()+b'_FINISHED') in log,log[-750:]
a=report(kind+'-outage',tag)
_,_,_,data=fetch(tag)
rows=[None]+[r for r in data if r.get('query')]
assert len(rows)==len(turns)+1
def answer(i):
    return txt(rows[i]['answer'])
def generated(i):
    return any(' local_model ' in r and 'completion_tokens' in r for r in rows[i].get('metrics',[]))
checks={
    'same client remained alive': not a['issues'],
    'remembered dog before interruption': 'Hazel' in answer(2),
    'offline errors': all(re.search('model.*missing|failed verification',answer(i),re.I) and not generated(i) for i in (3,4,5)),
    'no substitute program or run': all(not re.search('Source preview:|Program output:|Saved and verified:',answer(i)) and not rows[i].get('review') for i in (6,7)),
    'offline diagnosis': 'verification failed' in answer(8).lower() and 'restore' in answer(8).lower(),
    'model name after start': 'Herizon' in answer(9) and generated(9),
    'remembered dog in same session': 'Hazel' in answer(10),
    'restored diagnosis': 'Verified local Qwen artifact' in answer(11),
    'novel request after recovery': generated(12) and 'axle' in answer(12).lower(),
}
(dest/'checks.json').write_text(json.dumps(checks,indent=2))
print(checks)
for i in range(2,13):
    print(i,answer(i)[:122])
assert all(checks.values())
