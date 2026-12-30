"""Coalesce identical offline archives on a new, offline installer target only."""
from pathlib import Path
import os,stat,secrets
PACKS=('accessibility','creative','cybersecurity','development','games','internet','media','office','science','system')

def owned(path,directory=False):
    meta=path.lstat()
    kind=stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(meta.st_mode) or meta.st_uid or meta.st_gid or meta.st_mode & 0o022:
        raise ValueError('Unmanaged path')
    return meta

def matches(a,b):
    with a.open('rb') as left,b.open('rb') as right:
        while True:
            data=left.read(262144)
            if data!=right.read(262144):return False
            if not data:return True

def compact(target):
    root=Path(target)
    if not root.is_absolute() or root==Path('/') or root.resolve()!=root or not root.is_mount() or root.samefile('/'):
        raise ValueError('Requires a mounted installation target')
    owned(root,True)
    for name in ('var','cache','herizon','app-packs'):
        root=root/name
        if not root.exists():return (0,0)
        owned(root,True)
    groups={}
    linked=saved=0
    for name in PACKS:
        directory=root/name
        if not directory.exists():continue
        try:owned(directory,True)
        except (ValueError,OSError):continue
        for path in directory.glob('*.deb'):
            tmp=None
            created=False
            try:
                s=owned(path)
                if s.st_mode & 0o7111 or os.listxattr(path,follow_symlinks=False):continue
                key=(path.name,s.st_dev,s.st_mode,s.st_size,s.st_mtime_ns)
                prior=groups.setdefault(key,path)
                if prior==path or prior.samefile(path) or s.st_nlink!=1:continue
                if not matches(prior,path):continue
                tmp=directory/('.herizon-compact-'+secrets.token_hex(12))
                os.link(prior,tmp,follow_symlinks=False)
                created=True
                after=owned(path)
                if (after.st_ino,after.st_ctime_ns)!=(s.st_ino,s.st_ctime_ns) or not tmp.samefile(prior):continue
                os.replace(tmp,path)
                created=False
                linked+=1
                saved+=s.st_blocks*512
            except (OSError,ValueError):
                continue
            finally:
                if created:tmp.unlink(missing_ok=True)
    return linked,saved

if __name__=='__main__':
    import sys
    if len(sys.argv)!=2 or os.geteuid()!=0:
        raise SystemExit('Supply the mounted offline Herizon installation as root.')
    print(compact(Path(sys.argv[1])))
