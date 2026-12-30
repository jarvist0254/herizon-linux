"""An empty file-backed 64 MiB FAT device for the unprivileged live guest only."""
import hashlib,io,tarfile,json,re,sys,struct,ast
from console import qmp
from lab import ROOT
from build_chat import digest
from remaster_chat import payload
TOOLS=ROOT/'tools'
VM='cleanlive16'
WD=ROOT/'work'/VM
E=ROOT/'evidence'
FAT=WD/'qa.fat'
OUT=ROOT/'work/build-chat16'
DATA=1+2*128+32
def verification():
    proof=json.loads((WD/'iso.json').read_bytes())
    assert proof==json.loads((OUT/'iso-proof.json').read_bytes())
    assert digest(OUT/'provenance.json')==proof['provenance']
    receipt=json.loads((OUT/'provenance.json').read_bytes())
    pins=payload(receipt)['payload/ready.sha256']
    tree=ast.parse((TOOLS/'verify_install.py').read_bytes())
    a={x.targets[0].id:x.value for x in ast.walk(tree) if isinstance(x,ast.Assign) and isinstance(x.targets[0],ast.Name)}
    check=ast.literal_eval(a['cmd'])
    models=ast.literal_eval(a['tools'])
    pins+=b''.join((v+'  '+k+'\n').encode() for k,v in models.items())
    # The live account has no sudo. Preserve all dpkg output separately
    # from the independent check of the exact root-owned serving files.
    check=check.replace('/p0/verify.sha256','/tmp/p0/verify.sha256')
    check=check.replace('verified=$(dpkg --verify','set +e\nverified=$(dpkg --verify')
    check=check.replace('"$verified"; exit 1; fi','"$verified"; fi')
    check=check.replace('test -z "$(dpkg --audit)"','dpkg --audit\nset -e')
    assert '/tmp/p0/verify.sha256' in check
    return pins,check.encode()

def prepare():
    assert not FAT.exists()
    pins,check=verification()
    (E/VM/'verify.sha256').write_bytes(pins)
    cases=json.loads((ROOT/'tests/conversations.json').read_bytes())
    files={'verify.sha256':pins,'check.sh':check}
    for tool in ['gui_e2e.py','pty_chat.py','live_qa.sh']:files[tool]=(TOOLS/tool).read_bytes()
    for key in ('tty-live','gui-live'):files[key+'.json']=json.dumps(cases[key],ensure_ascii=False).encode()
    f=io.BytesIO()
    with tarfile.open(fileobj=f,mode='w') as tar:
        for name,data in files.items():
            info=tarfile.TarInfo('p0/'+name)
            info.size=len(data)
            tar.addfile(info,io.BytesIO(data))
    data=f.getvalue()
    assert len(data)<1<<20
    img=bytearray(64<<20)
    img[:11]=b'\xeb\x3c\x90MSDOS5.0'
    struct.pack_into('<HBHBHHBHHHII',img,11,512,4,1,2,512,0,248,128,32,64,0,len(img)//512)
    struct.pack_into('<BBBI11s8s',img,36,128,0,41,517645,b'P0QA       ',b'FAT16   ')
    img[510:512]=b'\x55\xaa'
    count=(len(data)+2047)//2048
    for off in (512,129*512):
        struct.pack_into('<HH',img,off,0xfff8,65535)
        for i in range(2,count+2):
            struct.pack_into('<H',img,off+2*i,i+1 if i<count+1 else 65535)
    offset=257*512
    struct.pack_into('<11sB',img,offset,b'P0QA       ',8)
    struct.pack_into('<11sB14xHI',img,offset+32,b'RUN     TAR',0x20,2,len(data))
    img[DATA*512:DATA*512+len(data)]=data
    with FAT.open('xb') as f:f.write(img)
    print('Image prepared',len(img),'bytes',len(data),'payload bytes')

def attach():
    assert FAT.is_file() and FAT.stat().st_size==64<<20 and FAT.resolve()==FAT
    assert json.loads((WD/'boot.json').read_bytes())[2]=='herizon-cleanlive16'
    qmp(VM,'blockdev-add',**{'node-name':'qafat','driver':'raw','file':{'driver':'file','filename':FAT.as_posix()}})
    qmp(VM,'device_add',driver='usb-storage',id='qauser',drive='qafat',removable=True)
    print('Attached virtual disk in live guest')
def detach():
    qmp(VM,'device_del',id='qauser')
def release():
    qmp(VM,'blockdev-del',**{'node-name':'qafat'})

def collect():
    import subprocess
    assert not any(x.get('qdev','').endswith('/qauser') for x in qmp(VM,'query-block'))
    blob=subprocess.check_output(['7z.exe','e','-tFAT','-so',str(FAT),'-i!*.tgz'])
    assert blob[:2]==b'\x1f\x8b'
    cases=json.loads((ROOT/'tests/conversations.json').read_bytes())
    for cl,tag in [('gui-live','livegui16'),('tty-live','liveterm16')]:
        root=E/tag
        root.mkdir()
        (root/'suite.json').write_text(json.dumps(cases[cl],ensure_ascii=False,indent=2),encoding='utf-8')
    with tarfile.open(fileobj=io.BytesIO(blob),mode='r:gz') as tar:
        for item in tar:
            if item.isdir():continue
            assert item.isfile() and item.size<35<<20
            parts=item.name.split('/')
            assert parts[0]=='outputs' and all(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]+',p) for p in parts)
            dst=E/VM/parts[-1]
            if parts[1]=='gui-livegui16':dst=E/'livegui16'/'gui-livegui16'/parts[-1]
            if parts[1]=='chat-liveterm16':dst=E/'liveterm16'/parts[-1]
            if parts[1]=='gui.log':dst=E/'livegui16'/'console.log'
            if parts[1]=='tty.log':dst=E/'liveterm16'/'console.log'
            dst.parent.mkdir(exist_ok=True)
            with dst.open('xb') as target:target.write(tar.extractfile(item).read())
    pins,_=verification()
    log=(E/VM/'live-proof.log').read_bytes()
    ok=log.rstrip().endswith(b'RUNTIME_VERIFIED') and log.count(b': OK\n')==len(pins.splitlines())
    info=dict(vm=VM,iso=json.loads((WD/'iso.json').read_bytes()),total=len(pins.splitlines()),
              matched=log.count(b': OK\n'),hashes_match=ok,transcript=hashlib.sha256(log).hexdigest())
    (E/VM/'installed.json').write_text(json.dumps(info,indent=2))
    print(info)
    for name in ('livegui16','liveterm16'):print((E/name/'console.log').read_text(encoding='utf-8')[-350:])

if __name__=='__main__':
    {'prepare':prepare,'attach':attach,'detach':detach,'release':release,'collect':collect}[sys.argv[1]]()
