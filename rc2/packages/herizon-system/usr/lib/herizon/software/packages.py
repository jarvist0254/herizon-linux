"""Interactive terminal actions. Never called by the background updater."""
import hashlib,os,re,subprocess as sp,sys,tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parent
APT=['/usr/bin/apt-get','-o','Dir::Etc::sourcelist='+str(HERE/'debian.sources'),
     '-o','Dir::Etc::sourceparts=-','-o','Dir::State::lists=/var/lib/herizon-debian/lists',
     '-o','APT::Update::Error-Mode=any','-o','Acquire::Retries=1','-o','Acquire::https::Timeout=25',
     '-o','APT::Get::Assume-Yes=false','-o','Acquire::AllowInsecureRepositories=false',
     '-o','APT::Get::AllowUnauthenticated=false','--no-remove']
def run(*args):
    sp.run([*APT,*args],check=True,cwd='/')
def refresh():
    if 'VERSION_CODENAME=trixie' not in Path('/etc/os-release').read_text().splitlines() and not Path('/etc/debian_version').read_text().startswith('13.'):
        raise ValueError('Requires Debian 13 (trixie).')
    Path('/var/lib/herizon-debian/lists/partial').mkdir(parents=True,exist_ok=True)
    run('update')
def upgrade(simulate):
    refresh()
    run('-s','--with-new-pkgs','upgrade')
    if simulate:return
    if input('Review the package list above. Type UPDATE to continue: ')!='UPDATE':return
    run('--with-new-pkgs','upgrade')
    run('check')
    print('Package update completed. Restart after kernel or system library upgrades.')
def stage(stream,path,digest):
    h=hashlib.sha256()
    with path.open('xb') as out:
        while chunk:=stream.read(262144):
            if out.tell()+len(chunk)>1024**3:raise ValueError('Package too large.')
            h.update(chunk)
            out.write(chunk)
    if h.hexdigest()!=digest:raise ValueError('The package changed. Installation stopped.')
def install(path,digest,simulate):
    if not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('Missing SHA-256.')
    # The unprivileged process opens the file. Root reads only the piped bytes.
    if os.getuid()!=0:
        with Path(path).open('rb') as stream:
            sp.run(['/usr/bin/sudo','--','/usr/bin/python3','-I',__file__,'receive',digest],stdin=stream,check=True)
        return
    with tempfile.TemporaryDirectory(dir='/var/tmp') as folder:
        package=Path(folder)/'release.deb'
        stage(sys.stdin.buffer,package,digest)
        os.chmod(folder,0o711)
        if not simulate:
            with open('/dev/tty','rb',buffering=0) as tty:os.dup2(tty.fileno(),0)
            refresh()
        run('-s','install',str(package))
        if simulate:return
        with open('/dev/tty') as keyboard:
            print('This publisher can run installation scripts as root. Type INSTALL to proceed: ',flush=True)
            if keyboard.readline().strip()!='INSTALL':return
        run('install',str(package))
        run('check')
        print('Installation completed.')
if __name__=='__main__':
    try:
        args=sys.argv[1:]
        if args==['debian'] and os.getuid()!=0:
            sp.run(['/usr/bin/sudo','--','/usr/bin/python3','-I',__file__,'debian'],check=True)
        elif args in (['debian'],['simulate']) and os.getuid()==0:upgrade(args==['simulate'])
        elif len(args)==3 and args[0]=='install' and os.getuid()!=0:install(args[1],args[2],False)
        elif len(args)==2 and args[0] in ('receive','verify') and os.getuid()==0:install(None,args[1],args[0]=='verify')
        else:raise ValueError('Invalid action or user.')
    except (sp.CalledProcessError,ValueError,OSError,EOFError) as exc:
        print('Package operation stopped.',exc,file=sys.stderr)
        sys.exit(1)
