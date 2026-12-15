#!/usr/bin/env python3
"""Finite authored integration controls, actual native CLI; NOT independent certification."""
import argparse, copy, json, os, signal, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
import protocol as p
import authority

SCOPE=authority.APPLY_SCOPE
RUN_ID=str(time.time_ns())
def token(name): return name+'-'+RUN_ID
def stamp(t): return datetime.fromtimestamp(t,timezone.utc).isoformat()
def write(path,obj):
    data=json.dumps(obj,sort_keys=True,indent=2).encode()+b'\n'
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
    os.fchmod(fd,0o600)
    os.write(fd,data); os.fsync(fd); os.close(fd)
def setup(name):
    p.bootstrap_scratch()
    for root in (p.FIXTURE_ROOT,p.SCRATCH/'fixture-rootfs-replaced'):
        if root.exists() or root.is_symlink():
            archive=p.SCRATCH/'preserved-fixtures'; archive.mkdir(mode=0o700,exist_ok=True)
            root.rename(archive/(name+'-'+root.name+'-'+str(time.time_ns())))
    root=p.FIXTURE_ROOT
    root.mkdir(mode=0o700)
    for rel in ('usr/share/man','var/lib/dpkg/info','etc/dpkg/dpkg.cfg.d','usr/sbin','etc/apt/sources.list.d','usr/share/keyrings'):
        (root/rel).mkdir(parents=True,exist_ok=True)
    for rel in p.FOUR:
        (root/rel).mkdir(); (root/rel).chmod(0o775)
    files={p.STATUS:b'Package: synthetic\nStatus: install ok installed\nVersion: 1\nArchitecture: all\n\n',p.CONFIG:p.FILTER+b'path-include /usr/share/doc/*\n','var/lib/dpkg/info/synthetic.list':b'/usr/share/man/fr/man5/synthetic.5\n','usr/sbin/policy-rc.d':b'#!/bin/sh\nexit 101\n','etc/apt/sources.list.d/herizon-desktop.list':b'fixture signed source\n','usr/share/keyrings/debian-archive-keyring.pgp':b'fixture trust key\n'}
    for rel,data in files.items():
        path=root/rel; path.write_bytes(data); path.chmod(0o755 if rel=='usr/sbin/policy-rc.d' else 0o644)
    (root/'usr/share/keyrings/debian-archive-keyring.gpg').symlink_to('debian-archive-keyring.pgp')
    (root/'sentinel').write_bytes(b'R3 sentinel retained\n')
    lists={'synthetic':('var/lib/dpkg/info/synthetic.list',p.sha(files['var/lib/dpkg/info/synthetic.list']))}
    baseline=p.protected_state(root,lists,p.helper())
    doc={'schema':'herizon.hz01.fixture-profile-r3/v1','profile':p.PROFILE,'root_identity':p.root_identity(root),'baseline':baseline,'plan_sha256':p.digest(p.synthetic_inputs()[0]),'fault':'NONE','run_token':token(name)}
    write(p.SCRATCH/'fixture-profile.json',doc)
    authdir=p.SCRATCH/'fixture-authority'; authdir.mkdir(mode=0o700,exist_ok=True); p.require_private(authdir)
    return doc

def set_controls(name,fault='NONE'):
    doc=json.loads((p.SCRATCH/'fixture-profile.json').read_bytes())
    doc.update(run_token=token(name),fault=fault); write(p.SCRATCH/'fixture-profile.json',doc)

def issue(adjust_cert=None,adjust_admission=None,reuse_cert=False):
    # Fake only in the single compiled D fixture. Never production authority issuance.
    ctx=p.context(True); static,live=p.bindings(ctx); now=time.time()
    certpath=p.SCRATCH/'fixture-authority/STATIC_CERTIFICATE.json'
    if reuse_cert:
        cert=json.loads(certpath.read_bytes())
    else:
        cert={'schema':authority.CERTIFICATE_SCHEMA,'status':'PASS','revoked':False,'scope':SCOPE,'reviewer_family':'FIXTURE','access_route':'DISPOSABLE','issued_at':stamp(now-3600),'expires_at':stamp(now+3600),'review_provenance':{'review_sha256':p.digest({'authored_fixture':True}),'reviewer':'AUTHOR_FIXTURE_NOT_GEMINI'},'bindings':static}
        if adjust_cert: adjust_cert(cert)
        write(certpath,cert)
    certsha=p.sha(certpath.read_bytes())
    host_config,host_config_sha=p.host_binding_config()
    adm={'schema':authority.ADMISSION_SCHEMA,'status':'ADMITTED','issued_by':'FIXTURE','scope':SCOPE,'revoked':False,'issued_at':stamp(now-0.01),'expires_at':stamp(now+29),'certificate_sha256':certsha,'static_bindings':static,'live_bindings':live,'resource':{'physical_host_name':'MOTHERSHIP','environment_host_name':'MOTHERSHIP','logical_protected_workload':'Haven','resource_policy':'C100_E60_FINITE_COMMIT_LT88','production_config_sha256':host_config['production_config_sha256'],'host_binding_config_sha256':host_config_sha,'observed_at':stamp(now-0.01),'c_available_bytes':100*1024**3,'e_available_bytes':60*1024**3,'commit_percent':50.0}}
    if adjust_admission: adjust_admission(adm)
    path=p.SCRATCH/'fixture-authority/ACTION_ADMISSION.json'; write(path,adm)
    return p.sha(path.read_bytes()),certsha

def direct():
    root=p.FIXTURE_ROOT
    try:
        state=p.protected_state(root,{'synthetic':('var/lib/dpkg/info/synthetic.list','')},p.helper())
        return {'state':state,'root_identity':p.root_identity(root),'sentinel_sha256':p.sha((root/'sentinel').read_bytes())}
    except Exception as exc: return {'status':'NOT_CHECKED','reason':str(exc)}

RECORDS=[]
def invoke(name,digests=None,mode='APPLY',production=False,interrupt_cli=False):
    before=direct() if not production else None
    command=[sys.executable,'-B',str(p.HERE/'guarded_apply.py'),'--mode',mode]
    if not production: command+=['--fixture-profile',p.PROFILE]
    if digests: command+=['--admission-sha256',digests[0],'--gemini-cert-sha256',digests[1]]
    start=time.time()
    env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LC_ALL':'C','PYTHONDONTWRITEBYTECODE':'1','TMPDIR':str(p.SCRATCH)}
    proc=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,cwd='/')
    if interrupt_cli:
        marker=p.SCRATCH/'fixture-evidence'/p.read_profile()['run_token']/'interrupt-ready.json'
        end=time.monotonic()+10
        while not marker.exists() and proc.poll() is None and time.monotonic()<end: time.sleep(0.02)
        assert marker.exists(),'actual child config boundary not reached'
        os.kill(proc.pid,signal.SIGTERM)
    out,err=proc.communicate(timeout=175)
    stdout=out.decode(errors='replace'); stderr=err.decode(errors='replace')
    result=json.loads((stdout if proc.returncode==0 else stderr).splitlines()[-1])
    receipt=json.loads(Path(result['report']).read_bytes())
    record={'case':name,'command':command,'returncode':proc.returncode,'stdout':stdout[:65536],'stderr':stderr[:65536],'elapsed_seconds':time.time()-start,'receipt_path':result['report'],'receipt_sha256':p.sha(Path(result['report']).read_bytes()),'before':before,'after':direct() if not production else None,'receipt':receipt}
    RECORDS.append(record); write(p.SCRATCH/'control-records'/f'{RUN_ID}-{len(RECORDS):02}-{name}.json',record)
    print(json.dumps({'case':name,'returncode':proc.returncode,'status':receipt['status']}),flush=True)
    return record

def assert_noeffect(r):
    assert r['returncode']==2 and r['receipt']['status']=='FAILED_OR_PARTIAL',r['case']
    assert r['receipt']['helper_started'] is False,r['case']
    assert r['before']==r['after'],r['case']+' state changed'
def failure(r,started=True):
    assert r['returncode']==2 and r['receipt']['status']=='FAILED_OR_PARTIAL',r['case']
    assert r['receipt']['helper_started'] is started,r['case']
    assert r['receipt']['rollback_claim'] is False
    assert 'direct_partial_state' in r['receipt']

def suite(only=False):
    p.bootstrap_scratch(); (p.SCRATCH/'control-records').mkdir(mode=0o700,exist_ok=True)
    setup('success'); digests=issue(); r=invoke('success',digests)
    assert r['returncode']==0,r['stderr']
    assert r['receipt']['status']=='DISPOSABLE_APPLY_VERIFIED'
    assert r['receipt']['effect']['helper']['returncode']==0
    assert len(r['after']['state']['manual_tree'])==9
    assert all(r['after']['state']['manual_tree'][x]['mode']==0o755 for x in p.FOUR)
    for k in ('status','policy','trust','owner_lists'): assert r['before']['state'][k]==r['after']['state'][k]
    assert (p.FIXTURE_ROOT/p.CONFIG).read_bytes()==b'path-include /usr/share/doc/*\n'
    if only: return
    setup('missing-authority'); assert_noeffect(invoke('missing-authority'))
    production=invoke('production-missing-authority',production=True)
    assert production['returncode']==2 and production['receipt']['helper_started'] is False
    cases=[
      ('expired-admission',None,lambda x:x.update(issued_at=stamp(time.time()-60),expires_at=stamp(time.time()-31))),
      ('expired-certificate',lambda x:x.update(expires_at=stamp(time.time()-1)),None),
      ('revoked-certificate',lambda x:x.update(revoked=True),None),
      ('wrong-scope',lambda x:x.update(scope='FOREIGN'),None),
      ('wrong-authority-source',None,lambda x:x.update(issued_by='FOREIGN')),
      ('source-binding',lambda x:x['bindings']['source_sha256'].update(guarded_apply_py='0'*64),None),
      ('input-binding',lambda x:x['bindings']['input_sha256'].update(fixture_profile='0'*64),None),
      ('cohort-binding',lambda x:x['bindings'].update(cohort_sha256='0'*64),None),
      ('host-binding-wrong-physical',lambda x:x['bindings']['host_binding'].update(physical_host_name='HAVEN'),None),
      ('host-binding-wrong-logical-policy',lambda x:x['bindings']['host_binding'].update(resource_policy='C100_E60'),None),
      ('host-binding-config-source',lambda x:x['bindings'].update(host_binding_config_sha256='0'*64),None),
      ('wrong-uuid',None,lambda x:x['live_bindings']['volume']['mount'].update(uuid='wrong')),
      ('wrong-backing-path',None,lambda x:x['live_bindings']['volume']['image'].update(path='/FOREIGN')),
      ('wrong-backing-size',None,lambda x:x['live_bindings']['volume']['image'].update(size_bytes=1)),
      ('wrong-backing-device',None,lambda x:x['live_bindings']['volume']['image'].update(device=1)),
      ('wrong-backing-inode',None,lambda x:x['live_bindings']['volume']['image'].update(inode=1)),
      ('wrong-root-inode',None,lambda x:x['live_bindings']['root_identity'].update(inode=1)),
      ('missing-live-key',None,lambda x:x['live_bindings'].pop('state_sha256')),
      ('resource-stale',None,lambda x:x['resource'].update(observed_at=stamp(time.time()-31))),
      ('resource-commit',None,lambda x:x['resource'].update(commit_percent=88)),
      ('resource-wrong-physical-host',None,lambda x:x['resource'].update(physical_host_name='HAVEN')),
      ('resource-env-disagreement',None,lambda x:x['resource'].update(environment_host_name='HAVEN')),
      ('resource-wrong-logical-policy',None,lambda x:x['resource'].update(resource_policy='C100_E60')),
      ('resource-config-source',None,lambda x:x['resource'].update(production_config_sha256='0'*64)),
      ('resource-omitted-required-key',None,lambda x:x['resource'].pop('environment_host_name')),
      ('resource-nan-commit',None,lambda x:x['resource'].update(commit_percent=float('nan'))),
      ('resource-infinite-commit',None,lambda x:x['resource'].update(commit_percent=float('inf'))),
    ]
    for name,ca,aa in cases:
        setup(name); dig=issue(ca,aa); assert_noeffect(invoke(name,dig))
    for name,part in [('bad-cert-digest',1),('bad-admission-digest',0)]:
        setup(name); dig=list(issue()); dig[part]='0'*64; assert_noeffect(invoke(name,dig))
    for key,rel in [('status',p.STATUS),('config',p.CONFIG),('trust','usr/share/keyrings/debian-archive-keyring.pgp'),('ownerlist','var/lib/dpkg/info/synthetic.list'),('policy','usr/sbin/policy-rc.d')]:
        name=key+'-drift'; setup(name); dig=issue()
        with open(p.FIXTURE_ROOT/rel,'ab') as f: f.write(b'foreign\n')
        assert_noeffect(invoke(name,dig))
    for kind in ('foreign-tree','symlink-ancestor','nondirectory-ancestor','foreign-mode'):
        setup(kind); dig=issue()
        if kind=='foreign-tree': (p.FIXTURE_ROOT/'usr/share/man/foreign').write_bytes(b'foreign')
        elif kind=='symlink-ancestor': (p.FIXTURE_ROOT/'usr/share/man/fr').symlink_to('man1')
        elif kind=='nondirectory-ancestor': (p.FIXTURE_ROOT/'usr/share/man/fr').write_bytes(b'foreign')
        else: (p.FIXTURE_ROOT/p.FOUR[0]).chmod(0o777)
        assert_noeffect(invoke(kind,dig))
    setup('output-collision'); dig=issue()
    collision=p.SCRATCH/'fixture-evidence'/token('output-collision'); collision.mkdir(mode=0o700)
    (collision/'sentinel').write_bytes(b'prior evidence bytes')
    assert_noeffect(invoke('output-collision',dig)); assert (collision/'sentinel').read_bytes()==b'prior evidence bytes'
    for fault in ('EXIT23','TIMEOUT','MISSING_RECEIPT','MALFORMED_RECEIPT','MISMATCHED_RECEIPT','REPORT_WRITE','POST_STATUS'):
        name=fault.lower(); setup(name); set_controls(name,fault); dig=issue()
        r=invoke(name,dig); failure(r)
        if fault in ('EXIT23','TIMEOUT'): assert r['before']==r['after']
        else: assert len(r['after']['state']['manual_tree'])==9
    for fault in ('PRE_SPAWN_ROOT','BOUNDARY_ROOT'):
        name=fault.lower(); setup(name); set_controls(name,fault); dig=issue()
        r=invoke(name,dig); failure(r,started=fault=='BOUNDARY_ROOT')
        assert (p.SCRATCH/'fixture-rootfs-replaced/sentinel').read_bytes()==b'R3 sentinel retained\n'
        assert len(p.helper()._snapshot_tree(os.open(p.SCRATCH/'fixture-rootfs-replaced',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)))==5
    setup('interruption'); set_controls('interruption','INTERRUPT_CONFIG'); dig=issue(); certificate_digest=dig[1]
    r=invoke('interruption',dig); failure(r)
    assert r['receipt']['helper']['returncode']==-15
    assert len(r['after']['state']['manual_tree'])==9 and r['after']['state']['config']==r['before']['state']['config']
    set_controls('partial-retry'); dig=issue(reuse_cert=True); assert dig[1]==certificate_digest
    r=invoke('partial-retry',dig); assert r['returncode']==0,r['stderr']
    assert json.loads((Path(r['receipt_path']).parent/'helper-receipt.json').read_bytes())['created_count']==0
    set_controls('postfilter-adjudication'); dig=issue(reuse_cert=True); assert dig[1]==certificate_digest
    r=invoke('postfilter-adjudication',dig); assert r['returncode']==0 and r['receipt']['status']=='ADJUDICATE_NO_HELPER' and r['receipt']['helper_started'] is False
    setup('cli-interruption'); set_controls('cli-interruption','CLI_INTERRUPT_CONFIG'); dig=issue(); certificate_digest=dig[1]
    r=invoke('cli-interruption',dig,interrupt_cli=True); failure(r)
    assert r['receipt']['helper']['interrupted']=='CLI received signal 15'
    assert r['receipt']['helper']['returncode']==-9
    assert len(r['after']['state']['manual_tree'])==9 and r['after']['state']['config']==r['before']['state']['config']
    set_controls('cli-partial-retry'); dig=issue(reuse_cert=True); assert dig[1]==certificate_digest
    r=invoke('cli-partial-retry',dig); assert r['returncode']==0,r['stderr']
    # Changed schema controls, not a repetition of the inherited helper/QA suites.
    ctx=p.context(True); s=copy.deepcopy(ctx['state'])
    for key in s:
        bad=copy.deepcopy(s); bad.pop(key)
        try: p.validate_post(ctx['plan'],bad,bad,ctx['post_config_sha'],ctx['helper'])
        except p.Refusal: pass
        else: raise AssertionError('missing state key accepted: '+key)
    schema={'case':'mandatory-protected-schema','result':'PASS','omitted_keys':list(s),'missing_is_equal':False}
    write(p.SCRATCH/'control-records/schema-negative.json',schema)

def main():
    args=argparse.ArgumentParser(); args.add_argument('--only-success',action='store_true'); args.add_argument('--readonly189',action='store_true'); ns=args.parse_args()
    p.volume()
    # Freeze the exact reviewed pre-config bytes for postfilter adjudication; no root write.
    pre=(p.ROOT/p.CONFIG).read_bytes()
    if p.sha(pre)!=p.helper().DOCKER_CONFIG_SHA256: raise p.Refusal('real config pin drift')
    configpin=p.HERE/'PRODUCTION_CONFIG_PIN.json'
    if not configpin.exists(): write(configpin,{'pre_config_hex':pre.hex(),'pre_config_sha256':p.sha(pre)})
    else:
        old=json.loads(configpin.read_bytes())
        if old!={'pre_config_hex':pre.hex(),'pre_config_sha256':p.sha(pre)}: raise p.Refusal('staged config pin collision/drift')
    if ns.readonly189:
        p.bootstrap_scratch(); (p.SCRATCH/'control-records').mkdir(mode=0o700,exist_ok=True)
        r=invoke('signed189-readonly',mode='PRECHECK_ONLY',production=True)
        assert r['returncode']==0,r['stderr']
        assert r['receipt']['rootfs_writes'] is False and r['receipt']['unchanged'] is True
        write(p.HERE/'SIGNED189_PRECHECK_RECEIPT.json',r)
    else:
        try:
            suite(ns.only_success)
            status='AUTHORED_NATIVE_CONTROLS_PASS'
        except BaseException as exc:
            status='FAILED'; write(p.SCRATCH/'suite-failure.json',{'status':status,'reason':repr(exc),'completed_cases':len(RECORDS),'acceptance':'NOT_CHECKED'})
            raise
        finally:
            write(p.HERE/('SUCCESS_SMOKE.json' if ns.only_success else 'NATIVE_CONTROLS.json'),{'schema':'herizon.hz01.native-controls-r3/v1','status':locals().get('status','FAILED'),'cases':RECORDS,'source_sha256':p.source_pins(),'independent_acceptance':'NOT_CHECKED','crossfamily_certification':'NOT_CHECKED','realroot_apply':False})
    return 0

if __name__=='__main__': raise SystemExit(main())
