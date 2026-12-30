"""Offline RC3 test overlay, normal system boot, QMP and private virtio console."""
import base64, json, os, pathlib, psutil, re, socket, struct, subprocess as sp, sys, tarfile, threading, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
Q=Path('E:/red-team-ai/haven-field/vendor-staging/qemu-x86-conservative-20261009')
QA=ROOT.parents[1]/'rc2-aplus/qa'
def listener():
    s=socket.socket()
    s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
    s.bind(('127.0.0.1',0))
    s.listen(1)
    s.settimeout(25)
    return s
def receive(s):
    def read(n):
        data=bytearray()
        while len(data)<n:
            part=s.recv(min(n-len(data),131072))
            if not part:raise EOFError
            data.extend(part)
        return bytes(data)
    count=struct.unpack('!I',read(4))[0]
    if count>128*1024**2:raise ValueError(count)
    return read(count)
def start(name):
    assert re.fullmatch('[a-z0-9-]+',name) and psutil.virtual_memory().available>8*2**30
    base=ROOT.parent/'installed-vms4/bios-1.2.4.1-rc.3.qcow2'
    assert base.is_file() and not base.is_symlink()
    orig=base.stat()
    wd=ROOT/'work'/name
    wd.mkdir()
    os.chdir(wd)
    with tarfile.open('input.tar','x') as t:
        for f in ('guest.py','setup.sh'):
            t.add(ROOT/'tools'/f,arcname='p0/'+f)
    sp.run([Q/'qemu-img.exe','create','-q','-f','qcow2','-F','qcow2','-b',str(base),'trial.qcow2'],check=True)
    portal=listener()
    monitor=listener()
    cpu=sys.argv[3] if len(sys.argv)>3 else 'qemu64'
    assert cpu in ('qemu64','max','host','Haswell-v4')
    cmd=[Q/'qemu-system-x86_64.exe','-name','herizon-'+name,'-machine','q35','-accel','whpx','-cpu',cpu,'-m','6144','-smp','4',
         '-display','none','-vga','std','-nic','none','-no-reboot','-serial','stdio',
         '-qmp','tcp:127.0.0.1:'+str(monitor.getsockname()[1]),
         '-device','virtio-serial-pci','-chardev','socket,id=lab,host=127.0.0.1,port='+str(portal.getsockname()[1])+',server=off',
         '-device','virtserialport,chardev=lab,name=org.herizon.lab','-device','qemu-xhci','-device','usb-tablet',
         '-kernel',str(QA/'vmlinuz'),'-initrd',str(QA/'initrd.img'),
         '-append','root=/dev/vda1 rw console=tty0 console=ttyS0 init=/bin/bash loglevel=4 quiet',
         '-drive','file=trial.qcow2,format=qcow2,if=virtio','-drive','file=input.tar,format=raw,if=virtio,readonly=on']
    Path('boot.json').write_text(json.dumps(list(map(str,cmd)),indent=2))
    p=sp.Popen(cmd,stdout=sp.PIPE,stdin=sp.PIPE,stderr=sp.STDOUT,creationflags=sp.CREATE_NO_WINDOW)
    shell=threading.Event()
    def logs():
        with open('serial.log','xb',buffering=0) as log:
            last=b''
            while b:=p.stdout.read1(4096):
                log.write(b)
                last=(last+b)[-1900:]
                if b':/#' in last or b'bash-5' in last:shell.set()
    threading.Thread(target=logs,daemon=True).start()
    try:
        guest=portal.accept()[0];portal.close()
        qmp=monitor.accept()[0];monitor.close()
        guest.settimeout(180)
        qmp.settimeout(30)
        f=qmp.makefile('rb')
        assert 'QMP' in json.loads(f.readline())
        def call(cmd):
            qmp.sendall(json.dumps(cmd).encode()+b'\n')
            while True:
                msg=json.loads(f.readline())
                if 'event' not in msg:return msg
        assert 'return' in call({'execute':'qmp_capabilities'})
        assert shell.wait(120),'No VM console'
        time.sleep(.6)
        for b in b'tar xf /dev/vdb && . /p0/setup.sh\n':
            p.stdin.write(bytes([b]));p.stdin.flush();time.sleep(.045)
        assert receive(guest)==b'P0 QA'
        print(name,'ready',p.pid,flush=True)
        Path('READY').write_text(str(p.pid))
        while p.poll() is None:
            requests=sorted(Path.cwd().glob('*.req'))
            if not requests:
                time.sleep(.08)
                continue
            req=requests[0]
            old=req.with_suffix('.active')
            req.rename(old)
            body=old.read_bytes()
            m=json.loads(body)
            if m['op']=='qmp':response=b'\0'+json.dumps(call(m['command'])).encode()
            else:
                guest.settimeout(40+m.get('timeout',300))
                guest.sendall(struct.pack('!I',len(body))+body)
                response=receive(guest)
            tmp=req.with_suffix('.response')
            tmp.write_bytes(response)
            tmp.rename(req.with_suffix('.done'))
            old.unlink()
            if m['op']=='shutdown':
                p.wait(timeout=100)
                break
        print('VM exit',p.returncode,flush=True)
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(30)
        assert orig.st_mtime_ns==base.stat().st_mtime_ns and orig.st_size==base.stat().st_size
def request(name,op,timeout=300,**fields):
    import uuid
    assert re.fullmatch('[a-z0-9-]+',name)
    wd=ROOT/'work'/name
    pid=int((wd/'READY').read_text())
    assert psutil.pid_exists(pid) and 'herizon-'+name in psutil.Process(pid).cmdline()
    path=wd/(str(time.time_ns())+'-'+uuid.uuid4().hex+'.tmp')
    path.write_bytes(json.dumps({'op':op,'timeout':timeout,**fields}).encode())
    path.rename(path.with_suffix('.req'))
    done=path.with_suffix('.done')
    end=time.time()+timeout+100
    while not done.exists():
        if time.time()>end or not psutil.pid_exists(pid):raise TimeoutError('VM unavailable')
        time.sleep(.06)
    result=done.read_bytes()
    done.unlink()
    return result[0],result[1:]
if __name__=='__main__':
    name,op=sys.argv[1:3]
    if op=='boot':start(name)
    else:
        opt={}
        if op=='send':opt=dict(path=sys.argv[4],data=base64.b64encode(Path(sys.argv[3]).read_bytes()).decode())
        if op=='fetch':opt=dict(path=sys.argv[3])
        if op=='qmp':opt=dict(command=json.loads(sys.argv[3]))
        if op in ('admin','user'):opt=dict(cmd=sys.stdin.read() if len(sys.argv)<4 else sys.argv[3])
        code,data=request(name,op,**opt)
        if op=='fetch' and code==0:Path(sys.argv[4]).write_bytes(data)
        else:sys.stdout.buffer.write(data)
        sys.exit(code)
