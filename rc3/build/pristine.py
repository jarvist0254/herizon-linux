"""Boot a byte-verified private ISO normally in an offline QEMU machine.
After desktop login, a test operator may launch guest.py from a read-only
data CD through the UI. No changes to the ISO or OS boot command line.
"""
import json,os,psutil,re,socket,subprocess as sp,sys,tarfile,time,struct,threading
from pathlib import Path
from lab import ROOT,Q,listener,receive
from build_chat import digest

def boot(label,vm,disk_vm=None):
    assert re.fullmatch('build-[a-zA-Z0-9_-]+',label)
    assert re.fullmatch('clean[a-z0-9-]+',vm)
    assert psutil.virtual_memory().available>8*2**30
    origin=ROOT/'work'/label
    proof=json.loads((origin/'iso-proof.json').read_text())
    iso=origin/proof['output']
    assert (iso.is_file() and iso.resolve().parent==origin and iso.stat().st_size==proof['size']
            and digest(iso)==proof['sha256'])
    wd=ROOT/'work'/vm
    wd.mkdir()
    os.chdir(wd)
    if disk_vm:
        assert re.fullmatch('clean[a-z0-9-]+',disk_vm)
        install=wd.parent/disk_vm
        assert not (install/'READY').exists()
        disk=install/'new.qcow2'
        assert disk.is_file() and disk.resolve()==disk
        assert json.loads((install/'iso.json').read_text())==proof
    else:
        disk=wd/'new.qcow2'
        sp.run([Q/'qemu-img.exe','create','-q','-f','qcow2',disk,'48G'],check=True)
    (wd/'iso.json').write_text(json.dumps(proof,indent=2))
    with tarfile.open('data.tar','x') as t:
        for path in ('guest.py','gui_e2e.py','pty_chat.py','voice_e2e.py','noca_speech.py'):
            t.add(ROOT/'tools'/path,arcname='p0/'+path,recursive=False)
    monitor=listener()
    portal=listener()
    cmd=[str(Q/'qemu-system-x86_64.exe'),'-name','herizon-'+vm,'-machine','q35','-accel','whpx',
         '-cpu','qemu64','-m','6144','-smp','4','-display','none','-vga','std','-nic','none',
         '-no-reboot','-serial','file:serial.log','-qmp','tcp:127.0.0.1:'+str(monitor.getsockname()[1]),
         '-device','virtio-serial-pci','-chardev','socket,id=lab,host=127.0.0.1,port='+str(portal.getsockname()[1])+',server=off',
         '-device','virtserialport,chardev=lab,name=org.herizon.lab','-device','qemu-xhci','-device','usb-tablet',
         '-drive','file='+disk.as_posix()+',format=qcow2,if=virtio']
    if not disk_vm:
        cmd+=['-boot','order=d,menu=off','-drive','if=ide,index=2,media=cdrom,readonly=on,file='+iso.as_posix()]
    else:cmd+=['-boot','order=c,menu=off']
    cmd+=['-drive','if=ide,index=3,media=cdrom,readonly=on,format=raw,file=data.tar']
    Path('boot.json').write_text(json.dumps(cmd,indent=2))
    ready=Path('READY')
    with open('qemu.log','xb') as log:
        p=sp.Popen(cmd,stdout=log,stderr=sp.STDOUT,stdin=sp.DEVNULL,creationflags=sp.CREATE_NO_WINDOW)
        try:
            guest=portal.accept()[0];portal.close()
            qmp=monitor.accept()[0];monitor.close()
            # Allow a slow host to finish a frame dump without killing a
            # healthy guest. The boot and application clocks are independent.
            qmp.settimeout(180)
            stream=qmp.makefile('rb')
            assert 'QMP' in json.loads(stream.readline())
            def call(query):
                qmp.sendall(json.dumps(query).encode()+b'\n')
                while True:
                    msg=json.loads(stream.readline())
                    if 'event' not in msg:return msg
            assert 'return' in call({'execute':'qmp_capabilities'})
            handshake=threading.Event()
            def connect():
                guest.settimeout(None)
                try:
                    hello=receive(guest)
                except (EOFError,ConnectionResetError):
                    if not disk_vm:return  # live account uses unprivileged removable media
                    raise
                if hello==b'P0 QA':
                    print('QA channel connected after login',flush=True)
                    handshake.set()
                    Path('GUEST').write_text('ready')
            threading.Thread(target=connect,daemon=True).start()
            ready.write_text(str(p.pid))
            print('QMP ready',vm,p.pid,flush=True)
            while p.poll() is None:
                pending=sorted(Path.cwd().glob('*.req'))
                if not pending:
                    time.sleep(.04)
                    continue
                req=pending[0]
                job=req.with_suffix('.active')
                req.rename(job)
                body=job.read_bytes()
                m=json.loads(body)
                if m['op']=='qmp':response=b'\0'+json.dumps(call(m['command'])).encode()
                elif not handshake.is_set():response=b'\1Please launch the QA bridge after login.'
                else:
                    guest.settimeout(40+m.get('timeout',300))
                    guest.sendall(struct.pack('!I',len(body))+body)
                    response=receive(guest)
                tmp=req.with_suffix('.response')
                tmp.write_bytes(response)
                tmp.rename(req.with_suffix('.done'))
                job.unlink()
                if m['op']=='shutdown' and response[0]==0:
                    p.wait(timeout=130)
                    break
            print('QEMU exit',p.returncode,flush=True)
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait(30)
            ready.unlink(missing_ok=True)

if __name__=='__main__':boot(*sys.argv[1:])
