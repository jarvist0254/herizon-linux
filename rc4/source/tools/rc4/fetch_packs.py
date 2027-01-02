"""Fetch only the SHA-256-locked Debian snapshot additions. No package execution."""
import concurrent.futures, hashlib, json, re, subprocess, sys, tempfile
from pathlib import Path

HERE=Path(__file__).resolve().parent
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def fetch(data,dest,name):
    item=data['records'][name]
    url=item['url']
    if not (re.fullmatch(r'[-+~.a-zA-Z0-9%_]+\.deb',name)
            and re.fullmatch(r'https://(deb\.debian\.org/debian|security\.debian\.org/debian-security)/pool/[-+~.a-zA-Z0-9_/]+\.deb',url)
            and '..' not in url):
        raise ValueError(name)
    path=dest/name
    def check(p):
        if p.is_symlink() or p.stat().st_size!=item['size'] or sha(p)!=item['sha256']:
            raise ValueError('Unexpected content for '+name)
    if path.exists():
        check(path)
        return
    with tempfile.NamedTemporaryFile(dir=dest) as f:
        subprocess.run(['curl','--fail','--silent','--show-error','--proto','=https',
                        '--connect-timeout','15','--max-time','360','--max-filesize',str(item['size']),
                        '-o',f.name,url],check=True)
        check(Path(f.name))
        path.hardlink_to(f.name)
        path.chmod(0o644)

def main(dest):
    data=json.loads((HERE/'packs-lock.json').read_bytes())
    dest.mkdir(exist_ok=True,parents=True)
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        jobs={pool.submit(fetch,data,dest,n):n for n in data['additional']}
        bad=[]
        for future in concurrent.futures.as_completed(jobs):
            key=jobs[future]
            try:future.result()
            except subprocess.CalledProcessError as exc:
                bad.append(key)
                print('Unavailable',key,exc.returncode,flush=True)
            else:print('Verified',key,flush=True)
        if bad:raise SystemExit('Unable to fetch '+str(bad))
if __name__=='__main__':main(Path(sys.argv[1]))
