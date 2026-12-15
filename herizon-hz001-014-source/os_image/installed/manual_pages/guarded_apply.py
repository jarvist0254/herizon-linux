#!/usr/bin/env python3
"""HZ01 R3 fixed CLI. Detached authority required for effects; readonly by default."""
from __future__ import annotations
import argparse, json, math, os, re, secrets, selectors, signal, stat, subprocess, sys, time
from pathlib import Path
import authority
import host_resource as host_resource_module
import protocol as p

SCHEMA='herizon.hz01.guard-r3/v1'
MAX_LOG=65536
class GuardSignal(RuntimeError): pass
def parser():
    q=argparse.ArgumentParser(description=__doc__)
    q.add_argument('--mode',choices=('PRECHECK_ONLY','APPLY'),default='PRECHECK_ONLY')
    q.add_argument('--fixture-profile',choices=(p.PROFILE,))
    q.add_argument('--admission-sha256',type=digest_arg)
    q.add_argument('--gemini-cert-sha256',type=digest_arg)
    return q
def digest_arg(x):
    if not re.fullmatch('[0-9a-f]{64}',x): raise argparse.ArgumentTypeError('lowercase SHA256 required')
    return x
def write_fd(fd,obj):
    data=json.dumps(obj,sort_keys=True,indent=2).encode()+b'\n'
    os.lseek(fd,0,os.SEEK_SET); os.ftruncate(fd,0)
    while data:
        n=os.write(fd,data)
        if n<=0: raise OSError('short report write')
        data=data[n:]
    os.fsync(fd)

class Reservation:
    def __init__(self,fixture,token=None):
        self.root=p.SCRATCH/('fixture-evidence' if fixture else 'production-evidence')
        p.require_private(self.root)
        self.token=token or secrets.token_hex(16)
        self.run=self.root/self.token
        try: self.run.mkdir(mode=0o700)
        except FileExistsError: raise p.Refusal('output collision; existing run preserved')
        self.fds={}
        for n in ('RESULT.json','FAILURE.json','PRECHECK.json','child-start.json','helper.stdout','helper.stderr'):
            self.fds[n]=os.open(self.run/n,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        self.dirfd=os.open(self.run,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        os.fsync(self.dirfd)
    def write(self,name,obj): write_fd(self.fds[name],obj)
    def close(self):
        for fd in [*self.fds.values(),self.dirfd]:
            if fd>=0: os.close(fd)

def read_authority(fixture,digest,name):
    root=(p.SCRATCH/'fixture-authority') if fixture else p.PRODUCTION_AUTHORITY
    p.base().require_canonical(root,directory=True)
    path=root/name
    s=p.base().require_canonical(path,directory=False)
    if (s.st_uid,stat.S_IMODE(s.st_mode))!=(0,0o600) or s.st_size>1024*1024: raise p.Refusal('authority must be bounded root-owned regular 0600')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        initial=os.fstat(fd)
        if (initial.st_dev,initial.st_ino,initial.st_size,initial.st_mtime_ns,initial.st_ctime_ns)!=(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns): raise p.Refusal('authority changed before read')
        data=b''
        while True:
            block=os.read(fd,65536)
            if not block: break
            data+=block
            if len(data)>1024*1024: raise p.Refusal('authority exceeds cap')
        final=os.fstat(fd)
        if (final.st_dev,final.st_ino,final.st_size,final.st_mtime_ns,final.st_ctime_ns)!=(initial.st_dev,initial.st_ino,initial.st_size,initial.st_mtime_ns,initial.st_ctime_ns): raise p.Refusal('authority changed during read')
    finally: os.close(fd)
    if p.sha(data)!=digest: raise p.Refusal('detached authority digest mismatch')
    doc=json.loads(data)
    if type(doc) is not dict: raise p.Refusal('authority document object required')
    return doc

def host_resource():
    # Explicit invocation only; the standalone module is inert until this call.
    return host_resource_module.collect_host_resource()

def check_authority(args,ctx):
    if not args.admission_sha256 or not args.gemini_cert_sha256: raise p.Refusal('detached action admission and static certificate required')
    admission=read_authority(ctx['fixture'],args.admission_sha256,'ACTION_ADMISSION.json')
    cert=read_authority(ctx['fixture'],args.gemini_cert_sha256,'STATIC_CERTIFICATE.json')
    static,live=p.bindings(ctx)
    authority.validate_pair(admission,cert,static,live,args.gemini_cert_sha256,fixture=ctx['fixture'])
    # The exact native Windows sampler is required for every route, including
    # the disposable fixture path. Fixture authority remains synthetic; it never
    # substitutes for current host resource admission.
    actual=host_resource()
    age=time.monotonic()-actual['sample_monotonic']
    if (isinstance(actual['sample_monotonic'],bool) or not isinstance(actual['sample_monotonic'],(int,float))
            or not math.isfinite(float(actual['sample_monotonic'])) or not 0<=age<=30
            or isinstance(actual['sample_duration_s'],bool) or not isinstance(actual['sample_duration_s'],(int,float))
            or not math.isfinite(float(actual['sample_duration_s'])) or not 0<actual['sample_duration_s']<=15):
        raise p.Refusal('fresh native Windows resource sample missing or stale at effect boundary')
    resource=admission['resource']
    for key in ('physical_host_name','environment_host_name','logical_protected_workload','resource_policy','production_config_sha256','host_binding_config_sha256'):
        if actual[key]!=resource[key]:
            raise p.Refusal('action resource identity/config binding differs from native collector: '+key)
    if not ctx['fixture']:
        # The fresh admission carries an independent resource receipt; this new
        # native sample must meet all six floors and remain bound to that receipt.
        if (actual['c_available_bytes']<100*1024**3 or actual['e_available_bytes']<60*1024**3
                or actual['free_ram_bytes']<2*1024**3 or actual['free_commit_bytes']<4*1024**3
                or actual['commit_percent']>=88 or actual['cpu_percent']>=90):
            raise p.Refusal('fresh actual host resource gate refused')
    ctx['actual_resource']=actual
    return {'admission':admission,'certificate':cert,'admission_sha256':args.admission_sha256,'certificate_sha256':args.gemini_cert_sha256}

def bounded_child(command,env,held_fd,res,timeout):
    proc=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd='/',env=env,pass_fds=(held_fd,),start_new_session=True)
    res.write('child-start.json',{'pid':proc.pid,'command':command,'held_root_fd':held_fd,'acceptance':'NOT_CHECKED'})
    sel=selectors.DefaultSelector()
    for stream,name in ((proc.stdout,'helper.stdout'),(proc.stderr,'helper.stderr')):
        os.set_blocking(stream.fileno(),False); sel.register(stream,selectors.EVENT_READ,name)
    counts={'helper.stdout':0,'helper.stderr':0}; truncated=False; timed_out=False; deadline=time.monotonic()+timeout
    interrupted=None
    try:
        while sel.get_map():
            if time.monotonic()>deadline and proc.poll() is None:
                timed_out=True; os.killpg(proc.pid,signal.SIGKILL)
            for key,_ in sel.select(0.05):
                data=os.read(key.fileobj.fileno(),8192)
                if not data: sel.unregister(key.fileobj); key.fileobj.close(); continue
                name=key.data; room=MAX_LOG-counts[name]
                if room>0: os.write(res.fds[name],data[:room]); counts[name]+=min(room,len(data))
                if len(data)>room: truncated=True
    except BaseException as exc:
        interrupted=str(exc)
        if proc.poll() is None: os.killpg(proc.pid,signal.SIGKILL)
        # Drain bounded pipes after terminating the owned child process group.
        for stream,name in ((proc.stdout,'helper.stdout'),(proc.stderr,'helper.stderr')):
            if not stream.closed:
                os.set_blocking(stream.fileno(),True)
                rest=stream.read(MAX_LOG-counts[name])
                if rest: os.write(res.fds[name],rest); counts[name]+=len(rest)
                stream.close()
    rc=proc.wait(timeout=5); sel.close()
    for name in counts: os.fsync(res.fds[name])
    return {'command':command,'returncode':rc,'timed_out':timed_out,'interrupted':interrupted,'output_truncated':truncated,'captured_bytes':counts}

def validate_receipt(receipt,ctx,after,auth):
    if type(receipt) is not dict: raise p.Refusal('helper receipt missing/malformed')
    resource=receipt.get('effect_boundary_host_resource')
    sample_keys={'physical_host_name','environment_host_name','sampling_started_at','observed_at','sampling_finished_at','c_available_bytes','e_available_bytes','free_ram_bytes','commit_total_bytes','commit_limit_bytes','free_commit_bytes','commit_percent','cpu_percent'}
    if type(resource) is not dict or not sample_keys<=set(resource): raise p.Refusal('helper effect-boundary resource receipt is absent/malformed')
    sample={k:resource[k] for k in sample_keys}
    validation=resource.get('sample_validation')
    if type(validation) is not dict or set(validation)!={'observed_at','age_seconds','floors','commit_percent','cpu_percent'}:
        raise p.Refusal('helper effect-boundary resource validation receipt is malformed')
    host_resource_module.validate_resource_sample(sample,sample_age_seconds=validation['age_seconds'])
    sample_age=validation['age_seconds']
    if (validation['observed_at']!=sample['observed_at'] or isinstance(sample_age,bool)
            or not isinstance(sample_age,(int,float)) or not math.isfinite(float(sample_age))
            or not 0<=sample_age<=30):
        raise p.Refusal('helper effect-boundary resource observation was stale or future-dated')
    if validation['commit_percent']!=float(sample['commit_percent']) or validation['cpu_percent']!=float(sample['cpu_percent']):
        raise p.Refusal('helper effect-boundary resource validation differs from raw sample')
    floor_keys=('c_available_bytes','e_available_bytes','free_ram_bytes','free_commit_bytes')
    if validation['floors']!={k:sample[k] for k in floor_keys}:
        raise p.Refusal('helper effect-boundary resource floor receipt differs from raw sample')
    sample_mono=resource.get('sample_monotonic'); sample_duration=resource.get('sample_duration_s')
    if (isinstance(sample_mono,bool) or not isinstance(sample_mono,(int,float)) or not math.isfinite(float(sample_mono))
            or sample_mono>time.monotonic()
            or isinstance(sample_duration,bool) or not isinstance(sample_duration,(int,float))
            or not math.isfinite(float(sample_duration)) or not 0<sample_duration<=15):
        raise p.Refusal('helper effect-boundary resource sample is stale or malformed')
    expected={'schema':'herizon.manual-only-restore.v1','status':'MANUAL_ONLY_RESTORE_VERIFIED','acceptance':'NOT_CHECKED','root':str(ctx['root']),'root_identity':ctx['root_identity'],'source_sha256':ctx['source'],'input_sha256':ctx['inputs'],'plan_sha256':p.digest(ctx['plan']),'certificate_sha256':auth['certificate_sha256'],'admission_sha256':auth['admission_sha256'],'opened_rootfd':{'device':ctx['root_identity']['device'],'inode':ctx['root_identity']['inode']},'write_boundary_verified':True,'planned_unique_paths':len(ctx['plan']),'status_sha256_before':ctx['state']['status']['sha256'],'status_sha256_after':after['status']['sha256'],'docker_config_sha256_before':ctx['pre_config_sha'],'docker_config_sha256_after':ctx['post_config_sha'],'package_lists_before_sha256':{k:v[1] for k,v in ctx['lists'].items()},'package_lists_after_sha256':{k:v[1] for k,v in ctx['lists'].items()},'package_state_modified':False,'services_modified':False,'files_written_outside_usr_share_man':[p.CONFIG]}
    for k,v in expected.items():
        if k not in receipt or type(receipt[k]) is not type(v) or receipt[k]!=v: raise p.Refusal('helper receipt mismatch: '+k)
    if receipt.get('manual_tree_before')!=ctx['state']['manual_tree'] or receipt.get('manual_tree_after')!=after['manual_tree']: raise p.Refusal('helper receipt tree mismatch')
    if type(receipt.get('created_paths')) is not list or receipt.get('created_paths')!=sorted(ctx['missing']) or receipt.get('created_count')!=len(ctx['missing']): raise p.Refusal('helper receipt created paths/count mismatch')
    changed=sorted(k for k in set(ctx['state']['manual_tree'])|set(after['manual_tree']) if ctx['state']['manual_tree'].get(k)!=after['manual_tree'].get(k))
    if receipt.get('manual_tree_changed_paths')!=changed: raise p.Refusal('helper receipt changed paths mismatch')

def run_effect(args,ctx,held,res):
    auth=check_authority(args,ctx)
    p.verify_current(ctx,held)
    if ctx['classification']=='ADJUDICATE_NO_HELPER':
        return {'status':'ADJUDICATE_NO_HELPER','helper_started':False,'after':p.observation(ctx,held),'authority':auth}
    if ctx['fixture'] and ctx['fault']=='PRE_SPAWN_ROOT':
        # Fixed fault, only the compiled disposable target. No effect process should start.
        ctx['root'].rename(p.SCRATCH/'fixture-rootfs-replaced')
        ctx['root'].mkdir(mode=0o700)
    p.verify_current(ctx,held)
    # The child is the fixed adapter/helper runner; it repeats authority and live checks.
    command=[sys.executable,'-B',str(p.HERE/'native_child.py'),'--run-token',res.token,'--root-fd',str(held),'--admission-sha256',args.admission_sha256,'--gemini-cert-sha256',args.gemini_cert_sha256]
    if ctx['fixture']: command+=['--fixture-profile',p.PROFILE]
    env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LC_ALL':'C','PYTHONDONTWRITEBYTECODE':'1','TMPDIR':str(p.SCRATCH)}
    result=bounded_child(command,env,held,res,1 if ctx['fixture'] and ctx['fault']=='TIMEOUT' else 150)
    ctx['effect_result']=result
    after=p.observation(ctx,held); ctx['partial_observation']=after
    if result['returncode']!=0 or result['timed_out'] or result['interrupted'] or result['output_truncated']: raise p.Refusal('helper exit/timeout/output failure: '+json.dumps(result))
    receipt_path=res.run/'helper-receipt.json'
    p.base().require_canonical(receipt_path,directory=False)
    if receipt_path.stat().st_size>8*1024*1024: raise p.Refusal('helper receipt exceeds cap')
    receipt=json.loads(receipt_path.read_bytes())
    if after['volume']!=ctx['volume'] or after['root_identity']!=ctx['root_identity'] or after['source']!=ctx['source']: raise p.Refusal('post identity/source drift')
    current=({'fixture_profile':p.fixture_input_digest(p.read_profile())} if ctx['fixture'] else p.base().verify_frozen_inputs())
    if current!=ctx['inputs']: raise p.Refusal('post input drift')
    p.validate_post(ctx['plan'],ctx['state'],after['state'],ctx['post_config_sha'],ctx['helper'])
    validate_receipt(receipt,ctx,after['state'],auth)
    return {'status':'DISPOSABLE_APPLY_VERIFIED' if ctx['fixture'] else 'STAGED_APPLY_VERIFIED_PENDING_ADJUDICATION','helper_started':True,'helper':result,'after':after,'helper_receipt_sha256':p.base().sha256_file(receipt_path),'authority':auth,'actual_host_resource':ctx.get('actual_resource','FIXTURE_ONLY')}

def main(argv=None):
    args=parser().parse_args(argv); fixture=bool(args.fixture_profile)
    res=None; ctx=None; held=None
    report={'schema':SCHEMA,'mode':args.mode,'profile':p.PROFILE if fixture else 'PRODUCTION','runtime_paths':p.runtime_paths(),'status':'STARTED','helper_started':False,'acceptance':'NOT_CHECKED','realroot_certification':'NOT_CHECKED','crossfamily_certification':'NOT_CHECKED'}
    try:
        if sys.platform!='linux' or os.geteuid()!=0: raise p.Refusal('native Linux root required')
        # selectors catches InterruptedError internally; a distinct exception must
        # reach our owned-child cleanup and durable failure path.
        def interrupted(signum,frame): raise GuardSignal('CLI received signal '+str(signum))
        signal.signal(signal.SIGTERM,interrupted)
        signal.signal(signal.SIGINT,interrupted)
        if not fixture:
            # This copied production route is a read-only PRECHECK derivative. It
            # never creates a D scratch reservation and cannot enter APPLY.
            if args.mode!='PRECHECK_ONLY': raise p.Refusal('production APPLY is disabled in the current-input PRECHECK derivative')
            ctx=p.context(False,collect=False)
            held=os.open(ctx['root'],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            p.root_identity(ctx['root'],held)
            report.update(candidate_role='CURRENT_SIGNED189_PRECHECK_ONLY_DERIVATIVE',profile='CURRENT_SIGNED189',
                before={'volume':ctx['volume'],'root_identity':ctx['root_identity'],'state':ctx['state'],'source':ctx['source'],'input_sha256':ctx['inputs']},
                bindings={'static':p.bindings(ctx)[0],'live':p.bindings(ctx)[1]},
                plan_counts={**ctx['counts'],'existing_matching_paths':ctx['counts']['existing_matching_paths'],
                    'missing_paths':ctx['counts']['missing_paths'],'conflicts':0,'missing_parent_exceptions':0},
                classification=ctx['classification'])
            report['after']=p.verify_current(ctx,held)
            if report['plan_counts']!=p.base().EXPECTED_COUNTS: raise p.Refusal('current signed189 counts differ from the exact accepted plan')
            report.update(status='PRECHECK_ONLY_READY_NO_APPLY',rootfs_writes=False,unchanged=True,helper_started=False,
                acceptance='NOT_CHECKED',realroot_certification='NOT_CHECKED',crossfamily_certification='NOT_CHECKED')
            print(json.dumps(report,sort_keys=True,separators=(',',':')))
            return 0
        p.bootstrap_scratch()
        token=None
        if fixture:
            # Read only the token initially; full closed profile/root validation follows reservation.
            raw=json.loads((p.SCRATCH/'fixture-profile.json').read_bytes())
            token=raw.get('run_token')
            if type(token) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,64}',token): raise p.Refusal('fixture token invalid')
        try: res=Reservation(fixture,token)
        except p.Refusal as collision:
            res=Reservation(fixture)
            raise collision
        # Default APPLY deny is durable and occurs before heavy input scan or helper spawn.
        if args.mode=='APPLY' and (not args.admission_sha256 or not args.gemini_cert_sha256): raise p.Refusal('detached action admission and static certificate required')
        ctx=p.context(fixture,collect=False)
        held=os.open(ctx['root'],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        p.root_identity(ctx['root'],held)
        report['before']={'volume':ctx['volume'],'root_identity':ctx['root_identity'],'state':ctx['state'],'source':ctx['source'],'input_sha256':ctx['inputs']}
        report['bindings']={'static':p.bindings(ctx)[0],'live':p.bindings(ctx)[1]}
        report['plan_counts']={**ctx['counts'],'existing_matching_paths':len(ctx['plan'])-len(ctx['missing']),'missing_paths':len(ctx['missing']),'conflicts':0,'missing_parent_exceptions':0}
        report['classification']=ctx['classification']
        res.write('PRECHECK.json',report)
        if args.mode=='PRECHECK_ONLY':
            report['after']=p.verify_current(ctx,held)
            if not fixture and report['plan_counts']!=p.base().EXPECTED_COUNTS: raise p.Refusal('readonly exact signed189 counts differ')
            report.update(status='PRECHECK_ONLY_READY_NO_APPLY',rootfs_writes=False,unchanged=True)
        else:
            report['effect']=run_effect(args,ctx,held,res)
            report['helper_started']=report['effect']['helper_started']
            report['status']=report['effect']['status']
            report['rootfs_writes']=report['helper_started']
        if fixture and ctx['fault']=='REPORT_WRITE':
            # Actual native EBADF from the primary write; separate pre-reserved
            # failure descriptor must still persist the observed partial state.
            os.close(res.fds['RESULT.json']); res.fds['RESULT.json']=-1
        res.write('RESULT.json',report)
        print(json.dumps({'status':report['status'],'report':str(res.run/'RESULT.json'),'acceptance':'NOT_CHECKED'})); return 0
    except BaseException as exc:
        report.update(status='FAILED_OR_PARTIAL',reason=f'{type(exc).__name__}: {exc}',rollback_claim=False)
        if ctx is not None:
            report['helper']=ctx.get('effect_result')
            report['helper_started']=bool(res and (res.run/'child-start.json').stat().st_size)
            try: report['direct_partial_state']=p.observation(ctx,held)
            except Exception as read_exc: report['direct_partial_state']={'status':'NOT_CHECKED','reason':str(read_exc)}
        if res is None:
            # If the pinned volume/private evidence root itself is unavailable, writing elsewhere is forbidden.
            print(json.dumps({**report,'durable_evidence':'NOT_CHECKED'}),file=sys.stderr)
        else:
            try: res.write('FAILURE.json',report)
            except Exception as write_exc: print('durable failure unavailable: '+str(write_exc),file=sys.stderr)
        print(json.dumps({'status':'FAILED_OR_PARTIAL','reason':report['reason'],'report':str(res.run/'FAILURE.json') if res else None}),file=sys.stderr); return 2
    finally:
        if held is not None: os.close(held)
        if res is not None: res.close()

if __name__=='__main__': raise SystemExit(main())
