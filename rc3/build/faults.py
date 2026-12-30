"""Disposable, offline QA overlay only. Exercise the installed unmodified entrypoint.
Temporarily remove the verified guest fixture from its expected location and
restore that exact inode, even on a test failure. Never run on physical hardware.
"""
import hashlib,json,os,pwd,stat,signal,subprocess as sp,time
from pathlib import Path
assert os.getuid()==0 and Path('/dev/vport0p1').is_char_device()
assert sp.check_output(['systemd-detect-virt','--vm'],text=True).strip() in ('qemu','kvm','microsoft')
assert Path('/sys/class/virtio-ports/vport0p1/name').read_text().strip()=='org.herizon.lab'
assert set(os.listdir('/sys/class/net'))=={'lo'}
owner=pwd.getpwuid(1000)
assert owner.pw_name=='review3'
env=dict(HOME=owner.pw_dir,USER=owner.pw_name,LOGNAME=owner.pw_name,
         XDG_RUNTIME_DIR='/run/user/1000',XAUTHORITY=owner.pw_dir+'/.Xauthority',
         DISPLAY=':0',DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1000/bus',
         PATH='/usr/local/bin:/usr/bin:/bin:/usr/sbin',LANG='C.UTF-8',TERM='xterm-256color')
def user(*args):
    return sp.run(['/usr/sbin/runuser','-u',owner.pw_name,'--',*args],
                  cwd=owner.pw_dir,env=env,capture_output=True,text=True,timeout=155)
env.update(XDG_SESSION_ID=user('loginctl','show-user','review3','-p','Display','--value').stdout.strip(),
           XDG_SESSION_TYPE='x11')
assert env['XDG_SESSION_ID']
unit='herizon-assistance.service'
def system(*args):
    r=user('systemctl','--user',*args,unit)
    assert not r.returncode,(r.stdout,r.stderr)
    return r.stdout.strip()
def ask(label,q):
    start=time.monotonic()
    p=user('/usr/local/bin/herizon','--new','--prompt',q,'--json')
    result=json.loads(p.stdout)
    print(json.dumps(dict(label=label,question=q,rc=p.returncode,elapsed=round(time.monotonic()-start,2),
                          result=result)),flush=True)
    return result
def parent():
    return int(system('show','--property=MainPID','--value'))
def children():
    expected=Path('/opt/herizon/llama/llama-server').resolve(strict=True)
    main=parent()
    result=[]
    for process in Path('/proc').glob('[0-9]*'):
        try:
            if (process.stat().st_uid==owner.pw_uid and (process/'exe').resolve(strict=True)==expected
                and int((process/'stat').read_text().split(') ')[1].split()[1])==main):
                result.append(int(process.name))
        except (OSError,ValueError):continue
    return result
root=Path('/opt/herizon/controller')
model=root/'Qwen3-0.6B-Q8_0.gguf'
aside=root/'.test-only-model-offline'
digest='9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031'
def identity():
    assert model.resolve()==model and model.is_file() and model.stat().st_uid==0
    with model.open('rb') as f:assert hashlib.file_digest(f,'sha256').hexdigest()==digest
    return model.stat().st_ino
prior=identity()
assert not os.path.lexists(aside)
assert system('is-active')=='active'
try:
    ask('before-kill','Hi')
    before=children()
    assert len(before)==1,before
    os.kill(before[0],signal.SIGKILL)
    time.sleep(.35)
    recovered=ask('after-worker-crash','Explain the purpose of a sundial in one sentence.')
    after=children()
    print(json.dumps(dict(verified_processes=before,replacement=after)),flush=True)
    assert recovered['route']=='local_model' and after and not set(before)&set(after),recovered
    system('stop')
    ask('service-stopped','hi')
    ask('stopped-diagnosis','/doctor')
    os.rename(model,aside)
    try:
        system('start')
        time.sleep(1)
        ask('missing-greeting','hi')
        ask('missing-name','your name?')
        ask('missing-novel','Why do ocean waves break near a beach?')
        ask('missing-diagnosis','/doctor')
    finally:
        assert not os.path.lexists(model)
        os.rename(aside,model)
        assert identity()==prior
    ask('asset-restored','hello there')
    original=parent()
    system('kill','--signal=SIGKILL','--kill-whom=main')
    time.sleep(3.3)
    print(json.dumps(dict(service_before=original,service_after=parent())),flush=True)
    resumed=ask('daemon-restart','What does a bicycle chain do?')
    assert original!=parent() and resumed['route']=='local_model' and children(),resumed
    ask('diagnosis-final','/doctor')
    print(json.dumps({'result':'FINISHED'}),flush=True)
finally:
    if not model.exists() and aside.exists():os.rename(aside,model)
    assert identity()==prior
    if user('systemctl','--user','is-active',unit).stdout.strip()!='active':
        system('start')
