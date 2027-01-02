"""Bind release App Packs to authenticated frozen APT inputs and the runtime helper."""
from pathlib import Path
import json, os, shutil, subprocess, stat, hashlib, re

HERE=Path(__file__).resolve().parent
CACHE=Path('var/cache/herizon/app-packs')
OFFLINE=Path('usr/share/herizon/offline-apt')
LISTS=Path('var/lib/apt/lists')
TABLE='app-pack-versions.tsv'
DIST=Path('dists/trixie-herizon')
DIDX='development/binary-amd64/Packages'
PREFIX='_var_cache_herizon_app-packs_dists_trixie-herizon_'
CONTROL_FILES={
    'opt/herizon/install_pack.py':'2c24f65a2164d3e6c22064a4d24734d47ffcdc77d092c30845702f64c07eb5a5',
    'usr/local/bin/herizon-app-pack':'6da1a63e6481680904da3b3a13cd64253b8666ceeaefd098091390c2802bfc5e',
    str(CACHE/TABLE):'949993484010e77ab6987a06e6e0cc77a0f251fe183bf8ce3ce6451f30769bf2',
}
SOURCES=b"""Types: deb
URIs: https://deb.debian.org/debian
Suites: trixie
Components: main non-free-firmware
Architectures: amd64
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg

Types: deb
URIs: https://security.debian.org/debian-security
Suites: trixie-security
Components: main
Architectures: amd64
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg

Types: deb
URIs: file:/var/cache/herizon/app-packs
Suites: trixie-herizon
Components: development
Architectures: amd64
Signed-By: /etc/apt/keyrings/herizon-app-packs.gpg
"""

def need(ok,why):
    if not ok:raise ValueError(str(why))

def sha(p):
    need(p.is_file() and not p.is_symlink() and p.resolve()==p, p)
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def place(src,dst,want,mode=0o644):
    need(sha(src)==want,'unexpected input '+str(src))
    need(not dst.exists() and not dst.is_symlink() and dst.resolve()==dst,dst)
    dst.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(src,dst)
    dst.chmod(mode)

def signed_index(clear,filename,size,digest):
    """Require exactly one entry for this filename in the signed SHA256 section."""
    lines=clear.decode('utf8').splitlines()
    need(lines.count('SHA256:')==1,'missing or repeated SHA256 table')
    found=[]
    for line in lines[lines.index('SHA256:')+1:]:
        if not line.startswith((' ','\t')):break
        row=line.split()
        if len(row)==3 and row[2]==filename:
            found.append(row)
    need(found==[[digest,str(size),filename]],'signed size or SHA256 differs: '+filename)


def verify_debian(base,lists,data):
    """Recheck the signed snapshot and every package pin independently of host apt."""
    import apt_pkg, tempfile
    apt_pkg.init_system()
    ring=base/'usr/share/keyrings/debian-archive-keyring.pgp'
    link=ring.with_suffix('.gpg')
    need(link.is_symlink() and os.readlink(link)==ring.name,'stock archive keyring link')
    need(sha(ring)=='506b815cbb32d9b6066b4a2aa524071e071761e7e7f68c3ac74f3061ba852017','stock Debian archive keyring')
    sources=(
        ('deb.debian.org_debian_dists_trixie_', 'https://deb.debian.org/debian/', ('main','non-free-firmware')),
        ('security.debian.org_debian-security_dists_trixie-security_', 'https://security.debian.org/debian-security/', ('main',)))
    expected=set()
    verified={}
    for prefix,url,components in sources:
        signed=lists/(prefix+'InRelease')
        expected.add(signed.name)
        clear=subprocess.check_output(['gpgv','--keyring',ring,'--output','-',signed])
        for component in components:
            source=lists/(prefix+component+'_binary-amd64_Packages.lz4')
            expected.add(source.name)
            with tempfile.TemporaryFile() as f:
                subprocess.run(['/usr/lib/apt/apt-helper','cat-file',source],stdout=f,check=True)
                size=f.tell()
                f.seek(0)
                signed_index(clear,component+'/binary-amd64/Packages',size,hashlib.file_digest(f,'sha256').hexdigest())
                f.seek(0)
                for stanza in apt_pkg.TagFile(f):
                    package=stanza['Package']
                    name=package+'_'+stanza['Version'].replace(':','%3a')+'_'+stanza['Architecture']+'.deb'
                    if name not in data['records']:continue
                    info=dict(sha256=stanza['SHA256'],size=int(stanza['Size']),url=url+stanza['Filename'],
                              source=stanza.get('Source',package))
                    need(verified.setdefault(name,info)['sha256']==info['sha256'],name)
    need(expected==set(data['lists']),'unexpected Debian index')
    need(verified==data['records'],'package lock differs from authenticated Debian indexes')


def check_extension_coverage(clear):
    """The managed archive publishes exactly the two views that the runtime verifies."""
    lines=clear.decode('utf8').splitlines()
    need(lines.count('SHA256:')==1,'expected one extension SHA256 section')
    entries=[]
    for line in lines[lines.index('SHA256:')+1:]:
        if not line.startswith((' ','\t')):break
        row=line.split()
        need(len(row)==3,'invalid extension SHA256 row')
        entries.append(row[2])
    need(sorted(entries)==[DIDX,DIDX+'.gz'],'unexpected signed extension index set')


def verify_extension_metadata(src,clear,data):
    import extensions, gzip
    dist=src/DIST
    repo=data['repository']
    rows=data['packages']
    need(repo.get('release_unsigned') is False,'development release is not signed')
    need([r['package'] for r in rows]==list(extensions.PACKAGES),'unexpected development package set')
    versions='pack\tpackage\tversion\n'
    artifacts={}
    for row in rows:
        name=row['filename']
        need(row['pack']=='development' and re.fullmatch(r'[-+~.a-zA-Z0-9%_]+\.deb',name),name)
        need(row['relative_path']=='development/'+name,'unexpected extension path')
        file=src/row['relative_path']
        need(sha(file)==row['sha256'] and file.stat().st_size==row['bytes'],name)
        need(row['architecture']=='amd64' and row['depends']==[p.split()[0] for p in row['dependency_pins']],name)
        artifacts[row['package']]={k:row[k] for k in ('architecture','bytes','sha256')}
        versions+=f"{row['pack']}\t{row['package']}\t{row['version']}\n"
    need((src/'app-pack-extensions-versions.tsv').read_bytes()==versions.encode(),'stale extension versions')
    need(json.loads((src/'artifact-manifest.json').read_bytes())==artifacts,'extension artifacts')
    extensions.sources._match_repository_pins(repo,{r['package']:r for r in rows})
    check_extension_coverage(clear)
    indices=[]
    for name in (DIDX,DIDX+'.gz'):
        file=dist/name
        digest=sha(file)
        size=file.stat().st_size
        signed_index(clear,name,size,digest)
        indices.append(dict(path=str(DIST/name),sha256=digest,bytes=size))
    need(indices==repo['indices'],'extension indices')
    plain=(dist/DIDX).read_bytes()
    need(gzip.decompress((dist/(DIDX+'.gz')).read_bytes())==plain,'compressed extension index differs')
    need(plain==extensions.index_bytes(rows,src),'extension index fields differ')
    want={'path':str(DIST/'Release'),'bytes':len(clear),
          **{alg:hashlib.new(alg,clear).hexdigest() for alg in ('md5','sha1','sha256','sha512')}}
    need(repo['release']==want,'extension release metadata')


def check_preinst(pre):
    # Exact stock RC3-16, executable sh with set -eu and no early exit.
    need(sha(pre)=='e9b0ed2e7aa84f5f0da1a5bede1e9da549a90fdad5837946fb9c1ecc792a1278'
         and stat.S_IMODE(pre.stat().st_mode)==0o755,'unexpected herizon-system preinst')


def clamp_parents(path,stop):
    # Only change the package staging tree. Its owner may be building with umask 002.
    need(stop in path.parents and path.resolve()==path and stop.resolve()==stop,path)
    for parent in path.parents:
        if parent==stop:break
        need(parent.is_dir() and not parent.is_symlink(),parent)
        parent.chmod(0o755)


def fix_permissions(root,*,stop=None):
    if stop is not None:clamp_parents(root,stop)
    for p in (root,*root.rglob('*')):
        need(not p.is_symlink() and (p.is_file() or p.is_dir()),p)
        p.chmod(0o755 if p.is_dir() else 0o644)


def replace_extensions(system, src):
    dst=system/CACHE
    dist=src/DIST
    ring=system/'etc/apt/keyrings/herizon-app-packs.gpg'
    need(sha(ring)=='9df4bedbe1e097e3a75227a7182a4baeb309793c4455b0eddd73d5e5204d6dd3','App Pack key')
    ring.chmod(0o644)
    # The package input is checked against the signed RC3 baseline by build.py.
    names=sorted(p.name for p in dst.iterdir())
    need(names==['app-pack-extensions-versions.tsv','app-pack-extensions.json','artifact-manifest.json','development','dists'],names)
    need(sorted(p.name for p in src.iterdir())==names,src)
    clear=(dist/'Release').read_bytes()
    signed=(dist/'InRelease').read_bytes()
    start=b'-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n'
    end=b'-----BEGIN PGP SIGNATURE-----\n'
    trailer=b'-----END PGP SIGNATURE-----\n'
    need(signed.count(end)==signed.count(trailer)==1 and signed.endswith(trailer)
         and signed.startswith(start+clear+b'\n'+end),'unexpected signed Release framing')
    for args in ([dist/'InRelease'],[dist/'Release.gpg',dist/'Release']):
        status=subprocess.check_output(['gpgv','--keyring',ring,'--status-fd','1',*args])
        need(b'[GNUPG:] VALIDSIG 21954B1E58B05EF3356A93D287BABE8C9E63828C ' in status,
             'incorrect archive signature')
    index=dist/DIDX
    data=json.loads((src/'app-pack-extensions.json').read_bytes())
    verify_extension_metadata(src,clear,data)
    allowed={'app-pack-extensions-versions.tsv','app-pack-extensions.json','artifact-manifest.json'}
    allowed.update(str(DIST/f) for f in ('InRelease','Release','Release.gpg',DIDX,DIDX+'.gz'))
    need(sorted(p['package'] for p in data['packages'])==['aider','duckdb','platformio-core'],src)
    for spec in data['packages']:
        name=spec['filename']
        need(re.fullmatch(r'[-+~.a-zA-Z0-9%_]+\.deb',name),name)
        path='development/'+name
        allowed.add(path)
        need(sha(src/path)==spec['sha256'],path)
        stanzas=[s for s in index.read_text().split('\n\n') if '\nFilename: '+path+'\n' in s]
        need(len(stanzas)==1 and '\nSHA256: '+spec['sha256']+'\n' in stanzas[0]+'\n',path)
    need(all(not p.is_symlink() for p in src.rglob('*')),src)
    need(allowed=={str(p.relative_to(src)) for p in src.rglob('*') if p.is_file()},src)
    # Only the newly extracted, checksum-pinned staging tree is replaced.
    need(dst.resolve()==dst and system.name=='herizon-system' and system.parent.name=='trees',dst)
    shutil.rmtree(dst)
    shutil.copytree(src,dst)
    fix_permissions(dst)

def snapshot(system,base,work):
    data=json.loads((HERE/'packs-lock.json').read_bytes())
    need(len(data['packs'])==10 and len(data['records'])==1529 and len(data['additional'])==117,'wrong snapshot')
    # Calamares removes libflite1 with the live boot stack. Keep both copies
    # even though the live root can plan these packs without either one.
    need('libflite1_2.2-7_amd64.deb' not in data['additional'],'expected stock libflite archive')
    for key in ('creative','media'):
        need('libflite1_2.2-7_amd64.deb' in data['packs'][key],
             'missing offline dependency after installation: '+key)
    cache=system/CACHE
    root=system/OFFLINE
    need(not root.exists(),root)
    (root/'lists').mkdir(parents=True)
    (root/'offline.sources').write_bytes(SOURCES)
    files=dict(data['lists'])
    for name,want in files.items():
        need(re.fullmatch('[-a-zA-Z0-9_.]+',name),name)
        place(work/'lists'/name,root/'lists'/name,want)
    verify_debian(base,root/'lists',data)
    for item in ('InRelease',DIDX):
        name=PREFIX+item.replace('/','_')
        p=cache/DIST/item
        files[name]=sha(p)
        place(p,root/'lists'/name,files[name])
        # apt update owns the system lists. Keep the frozen copies outside its state.
        (system/LISTS/name).unlink()
    libs={}
    for row in json.loads((cache/'app-pack-extensions.json').read_bytes())['packages']:
        name=row['filename'];need(sha(cache/'development'/name)==row['sha256'],name)
        libs[name]=row['sha256']
    for path,want in CONTROL_FILES.items():
        need(sha(base/path)==want,'unexpected RC3 helper '+path)
        if path!=str(CACHE/TABLE):
            place(base/path,system/path,want,stat.S_IMODE((base/path).stat().st_mode))
    place(HERE/TABLE,cache/TABLE,data['table'])
    inventory=dict(schema=1,lists=files,table=data['table'],extensions=libs,
                   sources=sha(root/'offline.sources'),packs={})
    previous={}
    for pack,entries in data['packs'].items():
        need(re.fullmatch('[a-z0-9-]+',pack),pack)
        group=inventory['packs'][pack]={}
        for name in entries:
            need(re.fullmatch(r'[-+~.a-zA-Z0-9%_]+\.deb',name),name)
            want=data['records'][name]['sha256']
            dst=cache/pack/name
            stock=base/CACHE/pack/name
            if stock.exists():need(sha(stock)==want,stock)
            else:
                need(name in data['additional'],name)
                if name not in previous:
                    place(work/'debs'/name,dst,want)
                    previous[name]=dst
                else:
                    dst.parent.mkdir(exist_ok=True,parents=True)
                    dst.hardlink_to(previous[name])
            group[name]=want
    need(set(previous)==set(data['additional']),'unresolved delta')
    artifacts=cache/'artifact-manifest.json'
    direct=json.loads(artifacts.read_bytes())
    for row in (cache/TABLE).read_text().splitlines()[1:]:
        pack,pkg,ver=row.split('\t')
        prefix=pkg+'_'+ver.replace(':','%3a')+'_'
        names=[n for n in data['packs'][pack] if n.startswith(prefix)]
        need(len(names)==1,pkg)
        name=names[0]
        rec=data['records'][name]
        direct[pkg]=dict(architecture=name.rsplit('_',1)[1][:-4],sha256=rec['sha256'],bytes=rec['size'])
    need(len(direct)==187,'unexpected direct package count')
    artifacts.write_text(json.dumps(direct,sort_keys=True,indent=2)+'\n')
    (root/'inventory.json').write_text(json.dumps(inventory,sort_keys=True,indent=1)+'\n')
    fix_permissions(root,stop=system)
    fix_permissions(cache,stop=system)
    for path in CONTROL_FILES:clamp_parents(system/path,system)
    pre=system/'DEBIAN/preinst'
    check_preinst(pre)
    guard={k:sorted({v,sha(system/k)}) for k,v in CONTROL_FILES.items()}
    with pre.open('a') as f:f.write("""
case "$1" in
  install|upgrade)
python3 -I - <<'HERIZON_PACKS'
import hashlib, pathlib
for name, allowed in """+repr(guard)+""".items():
    p=pathlib.Path('/',name)
    if p.resolve()!=p or p.is_symlink():
        raise SystemExit('Unexpected linked installer input: '+name)
    if p.exists():
        if not p.is_file():
            raise SystemExit('Expected regular file: '+name)
        with p.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest() not in allowed:
                raise SystemExit('Back up modified installer inputs and restore the stock copy before upgrading: '+name)
HERIZON_PACKS
  ;;
esac
""")
    return sha(root/'inventory.json')

def prune(root):
    """Omit stale cache entries solely from the new, uninstalled root."""
    root=root.resolve(strict=True)
    cache=root/CACHE
    need(root!=Path('/') and cache.resolve()==cache and not (root/'etc/herizon/installed').exists(),root)
    data=json.loads((root/OFFLINE/'inventory.json').read_bytes())
    count=0
    for pack,names in data['packs'].items():
        path=cache/pack
        need(path.resolve()==path and path.parent==cache,path)
        for entry in path.glob('*.deb'):
            need(not entry.is_symlink() and entry.is_file(),entry)
            if entry.name in names:need(sha(entry)==names[entry.name],entry)
            elif pack=='development' and entry.name in data['extensions']:need(sha(entry)==data['extensions'][entry.name],entry)
            else:
                entry.unlink()
                count+=1
        need(set(names).issubset(p.name for p in path.glob('*.deb')),pack)
    print('Removed superseded stock archive copies from new disk image:',count)
