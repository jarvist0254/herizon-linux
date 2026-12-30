"""Operate the disposable QA machine's own virtual keyboard/display."""
import json,os,re,secrets,sys,time
from pathlib import Path
from PIL import Image
from lab import request,ROOT

def qmp(vm,op,**kw):
    rc,raw=request(vm,'qmp',command={'execute':op,'arguments':kw})
    obj=json.loads(raw)
    assert rc==0 and 'return' in obj,obj
    return obj['return']
def frame_file(vm):
    # The OS disk and the host's VMs can contend for writes. Keep the
    # uncompressed last frame on the host's separate temporary volume.
    assert re.fullmatch('(?:clean|lab)[a-z0-9-]+',vm)
    if os.name!='nt':
        return ROOT/'work'/vm/'display.ppm'
    host=Path(os.environ['LOCALAPPDATA']).resolve()
    folder=host/'Temp'/'Herizon-rc3-20261225'/'console'
    assert host.drive.upper()=='C:' and folder.resolve()==folder
    folder.mkdir(exist_ok=True,parents=True)
    frame=folder/(vm+'.ppm')
    assert frame.resolve()==frame and not frame.is_symlink()
    return frame
def screen(vm,name):
    assert re.fullmatch('[a-zA-Z0-9_-]+',name)
    wd=ROOT/'work'/vm
    dest=ROOT/'evidence'/vm
    dest.mkdir(exist_ok=True)
    frame=frame_file(vm)
    qmp(vm,'screendump',filename=frame.as_posix())
    with Image.open(frame) as im:
        im.save(dest/(name+'.png'))
        im.thumbnail((1024,800))
        im.save(wd/'display.png')
def key(vm,char):
    qmp(vm,'send-key',keys=[dict(type='qcode',data=k) for k in char.split('-')],**{'hold-time':50})
    time.sleep(.085)
def click(vm,x,y):
    with Image.open(ROOT/'work'/vm/'display.png') as im:
        # Caller uses the pixel grid in the most recent console thumbnail.
        w,h=im.size
    assert 0<=x<w and 0<=y<h
    qmp(vm,'input-send-event',events=[dict(type='abs',data=dict(axis=a,value=round(v*32767))) for a,v in [('x',x/w),('y',y/h)]])
    time.sleep(.27)
    for val in (True,False):
        qmp(vm,'input-send-event',events=[dict(type='btn',data=dict(button='left',down=val))])
        time.sleep(.14)
    time.sleep(.34)

def type_text(vm,value):
    codes=dict(zip(' /.-_=;:|>&@,','spc slash dot minus shift-minus equal semicolon shift-semicolon shift-backslash shift-dot shift-7 shift-2 comma'.split()))
    for ch in value:
        assert ch.isalnum() or ch in codes
        key(vm,codes.get(ch,('shift-' if ch.isupper() else '')+ch.lower()))

def guest_password(vm):
    """Temporary test-only password for the disposable review3 install."""
    assert re.fullmatch('clean[a-z0-9-]+',vm)
    origin=ROOT/'work'/vm
    boot=json.loads((origin/'boot.json').read_text())
    disk=next(x for x in boot if 'new.qcow2,format=' in x)
    folder=Path(disk.split(',')[0][5:]).parent
    assert folder.parent==ROOT/'work' and folder.name.startswith('clean')
    path=folder/'temp-guest.key'
    if not path.exists():
        with path.open('x') as f:f.write(secrets.token_hex(8))
    return path.read_text()

if __name__=='__main__':
    vm=sys.argv[1]
    for a in sys.argv[2:]:
        if a.startswith('@'):screen(vm,a[1:])
        elif a.startswith('+'):time.sleep(float(a[1:]))
        elif a.startswith('type='):type_text(vm,a[5:])
        elif a.startswith('click='):click(vm,*map(int,a[6:].split(',')))
        elif a=='ownerkey':type_text(vm,guest_password(vm))
        elif a in ('lablive','labinstalled'):
            assert vm.startswith('clean')
            # The test CD stays at IDE index 3 even without the boot ISO.
            drive='sr1'
            type_text(vm,'sudo tar xf /dev/'+drive+' -C / && sudo -b python3 -B /p0/guest.py')
            key(vm,'ret')
        elif a=='testlogin':
            # Only a disposable overlay with an explicitly named VM QA account.
            assert vm.startswith('lab')
            pw=secrets.token_hex(8)
            cmd='test "$(id -u review3)" = 1000 && test "$(findmnt -n -o SOURCE /)" = /dev/vda1 && printf "%s\\n" review3:'+pw+' | chpasswd'
            rc,data=request(vm,'admin',cmd=cmd)
            assert rc==0
            for char in pw:key(vm,char)
            key(vm,'ret')
        else:key(vm,a)
