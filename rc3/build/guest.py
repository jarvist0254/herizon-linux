"""Transient QA control channel on a disposable VM only. No guest network."""
import base64,json,os,pwd,struct,sys,subprocess,time,traceback
from pathlib import Path
def io_read(n):
    b=bytearray()
    while len(b)<n:
        data=os.read(fd,min(128*1024,n-len(b)))
        if not data: raise EOFError()
        b.extend(data)
    return bytes(b)
def send(data):
    view=memoryview(struct.pack('!I',len(data))+data)
    while view: view=view[os.write(fd,view[:65536]):]
def command(o):
    act=o['op']
    if act=='send':
        target=Path(o['path'])
        assert target.is_relative_to('/p0') and '..' not in target.parts
        target.parent.mkdir(parents=True,exist_ok=True)
        data=base64.b64decode(o['data'],validate=True)
        target.write_bytes(data)
        return 0,str(len(data)).encode()
    if act=='fetch':
        return 0,Path(o['path']).read_bytes()
    assert act in ('user','admin')
    user=pwd.getpwuid(1000)
    cmd=['/bin/bash','-c',o['cmd']]
    env=dict(PATH='/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin',LANG='C.UTF-8',HOME='/root',USER='root',TERM='xterm-256color',PYTHONDONTWRITEBYTECODE='1')
    if act=='user':
        env.update(HOME=user.pw_dir,USER=user.pw_name,LOGNAME=user.pw_name,XDG_RUNTIME_DIR='/run/user/1000',
                   XAUTHORITY=user.pw_dir+'/.Xauthority',DISPLAY=':0',DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1000/bus')
        cmd=['/usr/sbin/runuser','-u',user.pw_name,'--',*cmd]
    p=subprocess.run(cmd,cwd=env['HOME'],env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=o.get('timeout',300))
    return p.returncode,p.stdout
if __name__=='__main__':
    dev=Path('/dev/vport0p1')
    fd=os.open(dev,os.O_RDWR)
    send(b'P0 QA')
    while True:
        size=struct.unpack('!I',io_read(4))[0]
        if not 0<size<64<<20: break
        m=json.loads(io_read(size))
        if m['op']=='shutdown':
            send(b'\0poweroff')
            os.sync()
            os.execl('/usr/bin/systemctl','systemctl','poweroff')
        try:
            rc,out=command(m)
        except Exception:
            rc,out=1,traceback.format_exc().encode()
        send(bytes([rc%256])+out)
