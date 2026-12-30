"""Install nothing. Stage exact editable Python sources and tests in an isolated QA home."""
from lab import ROOT,request
import base64,tarfile,io,subprocess,sys,hashlib,re
from pathlib import Path
def collect():
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode='w:gz') as dest:
        for directory,root in [('tests','tests'),('src/opt/herizon/li','li')]:
            for item in (ROOT/directory).rglob('*'):
                if item.is_dir() or '__pycache__' in item.parts:continue
                if item.is_symlink() or not item.is_file():raise ValueError(item)
                rel=item.relative_to(ROOT/directory)
                if root=='tests' and item.name.startswith('test_build'):continue
                content=item.read_bytes()
                info=tarfile.TarInfo(root+'/'+rel.as_posix())
                info.size=len(content)
                dest.addfile(info,io.BytesIO(content))
    return stream.getvalue()
if __name__=='__main__':
    vm,tag=sys.argv[1:3]
    assert re.fullmatch('[a-z0-9-]+',tag)
    baseline='--before' in sys.argv
    if baseline:
        # Single baseline archive avoids a process per source file.
        git=io.BytesIO(subprocess.check_output(['git','archive','--format=tar','9b46ad9:src/opt/herizon/li'],cwd=ROOT))
        stream=io.BytesIO()
        with tarfile.open(fileobj=stream,mode='w:gz') as dest:
            with tarfile.open(fileobj=git,mode='r') as src:
                for m in src:
                    if not m.isfile():continue
                    data=src.extractfile(m).read()
                    m.name='li/'+m.name
                    dest.addfile(m,io.BytesIO(data))
            for path in (ROOT/'tests').glob('test_dialogue*.py'):
                dest.add(path,arcname='tests/'+path.name)
        raw=stream.getvalue()
    else:raw=collect()
    archive='/p0/'+tag+'.tgz'
    target='/tmp/trial-'+tag
    rc,b=request(vm,'send',path=archive,data=base64.b64encode(raw).decode())
    assert rc==0 and int(b)==len(raw),(rc,b[:160])
    cmd=f'set -e; umask 077; mkdir {target}; cd {target}; tar xf {archive}; echo Ready: {target};'
    if '--stage' not in sys.argv:
        tail='test_dialogue*.py' if baseline else 'test_*.py'
        cmd+=f" export PYTHONPATH=$PWD:/opt/herizon/python; python3 -B -m unittest discover -s tests -p '{tail}' -v 2>&1"
    rc,b=request(vm,'user',cmd=cmd)
    path=ROOT/'evidence'/tag
    path.mkdir(exist_ok=True)
    (path/'tests.log').write_bytes(b)
    print('VM',vm,'stage',target,'sha256',hashlib.sha256(raw).hexdigest(),flush=True)
    sys.stdout.buffer.write(b[-6000:])
    sys.exit(rc)
