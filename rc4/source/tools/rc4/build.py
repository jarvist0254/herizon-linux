#!/usr/bin/env python3
"""Offline RC4 cohort builder. Inputs are the signed public RC3-16 packages and live root."""
import argparse
from email.parser import BytesParser
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from managed import managed_files, stock_id
from offline import snapshot, replace_extensions

HERE=Path(__file__).resolve().parent
SRC=HERE.parents[1]
BASE=json.loads((HERE/'rc3.json').read_bytes())
OLD=BASE['version']
VERSION='1.2.4.1~rc.4-1'
OS='1.2.4.1-rc.4'
SOURCE_EPOCH=1798848000
STOCK='cd49ee3774ac39b6016c0eaf88003be016165f5b0da3cf22f3261fdb4abedc74'
LICENSE='c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4'
MAN='usr/share/man/man1/herizon.1.gz'

def need(ok,msg):
    if not ok: raise ValueError(msg)

def digest(p,kind='sha256'):
    with p.open('rb') as f:return hashlib.file_digest(f,kind).hexdigest()

def write(p,data,mode=None):
    if isinstance(data,str):data=data.encode('utf-8')
    if mode is None:mode=stat.S_IMODE(p.stat().st_mode) if p.exists() else 0o644
    need(not p.is_symlink() and p.resolve()==p,'unexpected link '+str(p))
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_bytes(data)
    p.chmod(mode)

def replace(p,old,new):
    text=p.read_text(encoding='utf8')
    need(old in text,'missing '+repr(old)+' in '+str(p))
    write(p,text.replace(old,new))

def tree_files(p):
    return sorted(f for f in p.rglob('*') if not f.is_symlink() and f.is_file() and '__pycache__' not in f.parts and f.suffix!='.pyc')

def software(system):
    packages=[]
    python=system/'opt/herizon/python'
    need(len(list(python.glob('*.dist-info')))==25,'unexpected top-level distribution count')
    for folder in sorted(python.rglob('*.dist-info')):
        meta=BytesParser().parsebytes((folder/'METADATA').read_bytes(),headersonly=True)
        licenses=[p for p in tree_files(folder) if 'license' in str(p.relative_to(folder)).lower() or 'copying' in p.name.lower()]
        need(licenses,'missing license(s) for '+folder.name)
        name=meta['Name']
        version=meta['Version']
        packages.append(dict(name=name, version=version, embedded_in='setuptools' if folder.parent!=python else None,
            origin='https://pypi.org/project/'+name+'/'+version+'/',
            notices=[dict(path='/'+p.relative_to(system).as_posix(),sha256=digest(p)) for p in licenses]))
    need(len(packages)==41,'unexpected bundled Python distribution count')
    packages.append(dict(name='llama.cpp',version='0.5.0-dev build 11387',
        origin='https://github.com/ggml-org/llama.cpp',notices=[dict(path='/opt/herizon/llama/LICENSE',sha256=digest(system/'opt/herizon/llama/LICENSE'))]))
    return dict(release=OS,version=VERSION,package='herizon-system',architecture='amd64',
                source='Stock RC3 revision 16 live image, verified by per-tree digest. No new weights.',
                updates='JE Horizon maintains these components through herizon-system. Use the signed Herizon update channel, not pip in /opt.',
                components=packages)

def adoption(system,base):
    need(stock_id(base)==STOCK,'external runtime does not match stock RC3-16')
    for name,entry in managed_files(base):
        p=system/name
        need(not p.exists() and not p.is_symlink(),'already owned '+name)
        p.parent.mkdir(exist_ok=True,parents=True)
        if entry.startswith('link:'):
            p.symlink_to(entry[5:])
        else:
            shutil.copy(base/name,p)
    for name in ('safetensors-0.4.5','tokenizers-0.20.3'):
        license_file=HERE/'licenses'/(name+'.LICENSE')
        need(digest(license_file)==LICENSE,'unexpected upstream license')
        write(system/('opt/herizon/python/'+name+'.dist-info/licenses/LICENSE'),license_file.read_bytes())
    adopted=stock_id(system)
    components=software(system)
    write(system/'usr/share/herizon/components.json',json.dumps(components,indent=2,sort_keys=True)+'\n')
    # Preserve local modifications and unknown trees. Do not replace alternate application stacks.
    pre=system/'DEBIAN/preinst'
    guard=(HERE/'managed.py').read_text()+f"""
if stock_id('/') not in ({STOCK!r}, {adopted!r}):
    raise SystemExit('Herizon runtime differs from the stock image. Back up custom components and restore stock files before updating.')
"""
    write(pre,pre.read_bytes()+b"\ncase \"$1\" in\n  install|upgrade)\npython3 -I - <<'HERIZON_RUNTIME'\n"+guard.encode()+b"HERIZON_RUNTIME\n;;\nesac\n")
    return components,adopted

def identity(system):
    # Debian base-files replaces /etc/os-release with its packaged symlink.
    # Reapply the signed identity to that exact symlink only, never an unrelated distribution.
    p=system/'usr/lib/herizon/release-identity'
    replace(p,"""        if (root / 'etc/herizon/installed').exists():
            raise ValueError('Installed identity is not Herizon')
        return False""","""        stock_debian = (destination.is_symlink() and
                        existing.get('ID', '').strip('"') == 'debian' and
                        existing.get('VERSION_CODENAME', '').strip('"') == 'trixie')
        runtime = root / 'opt/herizon/runtime-version.json'
        if not (stock_debian and runtime.is_file() and not runtime.is_symlink()
                and runtime.resolve() == runtime and runtime.stat().st_size < 1024
                and __import__('json').loads(runtime.read_bytes()).get('version') == version):
            if (root / 'etc/herizon/installed').exists():
                raise ValueError('Installed identity is not Herizon')
            return False""")
    p=system/'DEBIAN/postinst'
    replace(p,'    /usr/lib/herizon/release-identity\n','    /usr/lib/herizon/release-identity || exit $?\n')
    replace(p,'  configure)\n', '  triggered)\n    /usr/lib/herizon/release-identity || exit $?\n    ;;\n  configure)\n')
    write(system/'DEBIAN/triggers','interest-noawait /usr/lib/os-release\ninterest-noawait /etc/os-release\n')


def install_cleanup_helpers(system):
    from stock_installer import VERSION as cleanup_version
    need(cleanup_version==VERSION.encode('ascii'),'installer cleanup version differs from package')
    clean='usr/lib/herizon/stock-cockpit-cleanup.py'
    write(system/clean,(HERE/'stock_cockpit.py').read_bytes(),0o644)
    installer_clean='usr/lib/herizon/stock-installer-cleanup.py'
    need(not (system/installer_clean).exists() and not (system/installer_clean).is_symlink(),
         'unexpected existing installer cleanup helper')
    installer_helper=(HERE/'stock_installer.py').read_bytes()
    compile(installer_helper,installer_clean,'exec')
    write(system/installer_clean,installer_helper,0o644)
    replace(system/'DEBIAN/postinst','  configure)\n',
            '  configure)\n    python3 -IB /'+clean+' || exit $?\n'
            '    python3 -IB /'+installer_clean+' || exit $?\n')


def normalize(pkg):
    data={}
    for p in sorted(pkg.rglob('*')):
        if p.is_symlink() or not p.is_file() or p.relative_to(pkg).parts[0]=='DEBIAN':continue
        k=p.relative_to(pkg).as_posix()
        need('\n' not in k and '\\' not in k,'ambiguous path '+k)
        data[k]=digest(p,'md5')
    write(pkg/'DEBIAN/md5sums',''.join(f'{v}  {k}\n' for k,v in data.items()))
    for p in [pkg,*pkg.rglob('*')]:
        os.utime(p,(SOURCE_EPOCH,SOURCE_EPOCH),follow_symlinks=False)

def run(inputs,base,out):
    os.umask(0o022)
    need(not out.exists(),'use a new output directory')
    out.mkdir(parents=True)
    work=out/'trees'
    work.mkdir()
    trees={}
    for name,want in BASE['packages'].items():
        p=inputs/name
        pkg=name.split('_')[0]
        need(not p.is_symlink() and digest(p)==want,'changed baseline '+name)
        dest=work/pkg
        subprocess.run(['dpkg-deb','-R',p,dest],check=True)
        trees[pkg]=dest
        replace(dest/'DEBIAN/control',OLD,VERSION)
    rt=trees['herizon-runtime']
    system=trees['herizon-system']
    files={p.relative_to(SRC/'src').as_posix():p for p in tree_files(SRC/'src')}
    need(BASE['source'].keys()-files.keys()=={MAN},'unexpected source deletion')
    changes={}
    captured={}
    for name in sorted(set(BASE['source']) | set(files)):
        candidates=[p/name for p in trees.values() if (p/name).is_file()]
        if name in BASE['source']:
            need(len(candidates)==1 and digest(candidates[0])==BASE['source'][name],'source baseline mismatch '+name)
            target=candidates[0]
        else:
            need(not candidates and re.fullmatch(r'opt/herizon/li/rc_[a-z_]+\.py',name),'new unowned path '+name)
            target=rt/name
        if name==MAN:
            data=(SRC/'docs/herizon.1').read_bytes().replace(b'\r\n',b'\n')
            need(OS.encode() in data.splitlines()[0],'man page version')
            data=gzip.compress(data,compresslevel=9,mtime=0)
        else:
            data=files[name].read_bytes()
            if name.endswith('.py'):compile(data,name,'exec')
            captured[name]=hashlib.sha256(data).hexdigest()
        if hashlib.sha256(data).hexdigest()!=BASE['source'].get(name):
            write(target,data)
            changes[name]=digest(target)
    need(json.loads((rt/'opt/herizon/runtime-version.json').read_bytes())==dict(version=OS),'runtime version')
    for p in (system/'usr/share/herizon/os-release',system/'etc/calamares/branding/herizon/branding.desc'):
        replace(p,'1.2.4.1-rc.3',OS)
    replace(system/'etc/calamares/branding/herizon/branding.desc','RC3','RC4')
    for name in ('USER_MANUAL.md','manual.html'):
        data=(HERE/'manual'/name).read_bytes()
        for sub in ('usr/share/herizon/manual','usr/share/doc/herizon'):
            write(system/sub/name,data)
    manual=digest(system/'usr/share/herizon/manual/USER_MANUAL.md')
    for code in ('guide_index','manual_qrag'):
        need(manual in (rt/('opt/herizon/li/'+code+'.py')).read_text(),'manual digest missing in '+code)
    performance=system/'usr/bin/herizon-performance'
    replace(performance,"wait=f'Release idle AI after about {idle} seconds.' if idle else 'Keep active AI workers warm.'",
            """wait=f"Release idle AI after about {idle} s ({s['idle_reason']}). Next model start: {s['controller_threads']} threads." """.strip())
    replace(performance,"    warnings=advice(s)", """    temperature=(str(s['peak_c'])+' \u00b0C') if s['peak_c'] is not None else 'unknown'
    status.setText(status.text()+f"<br>Battery: {s['battery_status']} \u00b7 Temperature: {temperature}")
    warnings=advice(s)""")
    identity(system)
    helper=system/'usr/lib/herizon/onboarding-helper'
    need(digest(helper)=='1cb10598c3406709144fcd0f26e289f1ddf5aaae88fa94452d6829ecaa576b59','unexpected setup helper')
    revised=(HERE/'onboarding-helper').read_bytes()
    compile(revised,'onboarding-helper','exec')
    write(helper,revised,0o755)
    install_cleanup_helpers(system)
    packwork=inputs.parent/'packwork'
    replace_extensions(system,packwork/'extensions')
    inventory=snapshot(system,base,packwork)
    profile='/etc/apparmor.d/herizon-llama-server'
    write(system/profile[1:],(HERE/'herizon-llama-server').read_bytes())
    conffiles=system/'DEBIAN/conffiles'
    write(conffiles,conffiles.read_text().rstrip()+'\n'+profile+'\n')
    components,adopted=adoption(system,base)
    write(out/'components.json',json.dumps(components,indent=2,sort_keys=True)+'\n')
    built={}
    env={**os.environ,'SOURCE_DATE_EPOCH':str(SOURCE_EPOCH),'LC_ALL':'C','TZ':'UTC'}
    for name in BASE['packages']:
        pkg=name.split('_')[0]
        tree=trees[pkg]
        size=0
        seen=set()
        for p in sorted(tree.rglob('*')):
            if p.relative_to(tree).parts[0]=='DEBIAN':continue
            st=p.lstat()
            if st.st_ino in seen:continue
            seen.add(st.st_ino)
            size+=((st.st_size+1023)//1024) if stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode) else 1
        ctl=tree/'DEBIAN/control'
        contents=re.sub(r'^Installed-Size: .*\n','',ctl.read_text(),flags=re.M)
        write(ctl,contents.replace('Description: ',f'Installed-Size: {size}\nDescription: ',1))
        normalize(tree)
        new=out/name.replace(OLD,VERSION)
        subprocess.run(['dpkg-deb','--root-owner-group','--threads-max=2','-Zzstd','-z6','--build',tree,new],env=env,check=True)
        need(subprocess.check_output(['dpkg-deb','-f',new,'Version']).decode().strip()==VERSION,'metadata')
        built[new.name]=digest(new)
        print(new.name, new.stat().st_size, built[new.name],flush=True)
    need(captured=={k:digest(p) for k,p in files.items()},'source changed during packaging')
    for path,sha in captured.items():
        matches=[tree/path for tree in trees.values() if (tree/path).is_file()]
        need(len(matches)==1 and digest(matches[0])==sha,'mismatch in packaged source '+path)
    report=dict(version=VERSION,base=BASE['base'],iso_input=BASE['iso'],source_date_epoch=SOURCE_EPOCH,
        packages=built,inputs=BASE['packages'],changes=changes,manual=manual,managed=adopted,
        sources=captured,offline_inventory=inventory,builder=digest(Path(__file__)))
    write(out/'build.json',json.dumps(report,indent=2,sort_keys=True)+'\n')
if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('inputs',type=Path)
    a.add_argument('base',type=Path)
    a.add_argument('out',type=Path)
    args=a.parse_args()
    run(args.inputs.resolve(),args.base.resolve(),args.out.resolve())
