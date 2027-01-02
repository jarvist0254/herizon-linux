#!/usr/bin/python3
"""Rebuild the signed offline input tree from public RC3-16 files and locked deltas."""
from pathlib import Path
import argparse, hashlib, json, subprocess, shutil, sys, gzip
from offline import sha, place, CACHE, DIST, TABLE, need
import extensions, fetch_packs

HERE=Path(__file__).resolve().parent

def prepare(lab,proof,recovered=None):
    lab=lab.resolve(strict=True)
    base=lab/'base'
    work=lab/'packwork'
    inputs=lab/'input'
    need(not work.exists(),'start with a new packwork directory')
    baseline=json.loads((HERE/'rc3.json').read_bytes())
    pins=json.loads((HERE/'packs-lock.json').read_bytes())
    cache=base/CACHE
    for n,h in baseline['packages'].items():
        need(sha(inputs/n)==h,n)
    proof=proof.resolve(strict=True)
    work.mkdir()
    for n,h in pins['lists'].items():
        place(proof/'lists'/n,work/'lists'/n,h)
    if recovered:
        sources=recovered.resolve(strict=True)/CACHE
        for name in pins['additional']:
            matches=sorted(sources.glob('*/'+name))
            need(matches,'missing archive '+name)
            place(matches[0],work/'debs'/name,pins['records'][name]['sha256'])
    else:
        fetch_packs.main(work/'debs')
    old=work/'extension-inputs'
    (old/'old').mkdir(parents=True)
    for name in ('app-pack-extensions.json','app-pack-extensions-versions.tsv','artifact-manifest.json'):
        shutil.copyfile(cache/name,old/'old'/name)
    old_data=json.loads((old/'old/app-pack-extensions.json').read_bytes())
    for p in old_data['packages']:
        rel=p['relative_path']
        need(rel.startswith('development/') and Path(rel).name==rel.split('/',1)[1],rel)
        place(cache/rel,old/'old'/rel,p['sha256'])
    for name in ('libc6','gcc-14-base','libgcc-s1','libstdc++6','libcrypt1','python3.13','zlib1g'):
        files=sorted(cache.glob('*/'+name+'_*.deb'))
        need(files,'missing RC3 provider '+name)
        dest=old/'baseline'/files[0].name
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(files[0],dest)
    for name in ('libc6','zlib1g'):
        file,=list((work/'debs').glob(name+'_*.deb'))
        place(file,old/'new'/file.name,pins['records'][file.name]['sha256'])
    out=work/'extensions'
    extensions.build(old,HERE/'packs-lock.json',out)
    report=out/'rc4-extension-build-report.json'
    report.rename(work/report.name)
    need((out/DIST/'Release').read_bytes()==(proof/'development/Release').read_bytes(),
         'development repository differs from the published version')
    for name in ('InRelease','Release.gpg'):
        shutil.copyfile(proof/'development'/name,out/DIST/name)
    m=out/'app-pack-extensions.json'
    data=json.loads(m.read_bytes())
    need(data['repository']['release_unsigned'] is True,'invalid initial manifest')
    # Use the published key and verify both detached and clear signatures before use.
    ring=base/'etc/apt/keyrings/herizon-app-packs.gpg'
    need(sha(ring)=='9df4bedbe1e097e3a75227a7182a4baeb309793c4455b0eddd73d5e5204d6dd3','wrong trust root')
    for files in (('InRelease',),('Release.gpg','Release')):
        status=subprocess.check_output(['gpgv','--keyring',ring,'--status-fd','1',*(out/DIST/name for name in files)])
        need(b'[GNUPG:] VALIDSIG 21954B1E58B05EF3356A93D287BABE8C9E63828C ' in status,'signer')
    data['repository']['release_unsigned']=False
    m.write_text(json.dumps(data,sort_keys=True,indent=2)+'\n',encoding='utf8',newline='\n')
    print('Prepared the signed input tree. The builder rechecks all source hashes.')

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('lab',type=Path)
    p.add_argument('proof',type=Path)
    p.add_argument('--recovered',type=Path,help='Root of an extracted and verified RC4 herizon-system package')
    args=p.parse_args()
    prepare(args.lab,args.proof,args.recovered)
