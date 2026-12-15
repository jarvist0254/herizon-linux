#!/usr/bin/env python3
"""Pinned child entrypoint. Fixed target/profile; same R3 checks and frozen apply function."""
import argparse, json, os, re, signal, sys, time
from pathlib import Path
import protocol as p
import guarded_apply as guard
from write_boundary_adapter import bind_helper

def main():
    q=argparse.ArgumentParser(description=__doc__)
    q.add_argument('--fixture-profile',choices=(p.PROFILE,))
    q.add_argument('--run-token',required=True)
    q.add_argument('--root-fd',required=True,type=int)
    q.add_argument('--admission-sha256',required=True,type=guard.digest_arg)
    q.add_argument('--gemini-cert-sha256',required=True,type=guard.digest_arg)
    args=q.parse_args()
    if not re.fullmatch('[A-Za-z0-9_-]{1,64}',args.run_token): return 2
    fixture=bool(args.fixture_profile)
    run=p.SCRATCH/('fixture-evidence' if fixture else 'production-evidence')/args.run_token
    p.require_private(run)
    # The passed descriptor must be the exact production/compiled-fixture root;
    # user-supplied fd numbers cannot change that target.
    try:
        ctx=p.context(fixture,collect=True)
        p.root_identity(ctx['root'],args.root_fd)
        auth=guard.check_authority(args,ctx)
        p.verify_current(ctx,args.root_fd)
        if ctx['classification']!='RUN_FIXED_HELPER': raise p.Refusal('child may not blindly rerun complete postfilter state')
        fault=ctx['fault']
        if fixture and fault=='EXIT23':
            print('fixture helper exit 23',file=sys.stderr); return 23
        if fixture and fault=='TIMEOUT': time.sleep(20); return 23
        if fixture and fault=='BOUNDARY_ROOT':
            ctx['root'].rename(p.SCRATCH/'fixture-rootfs-replaced')
            ctx['root'].mkdir(mode=0o700)
        h=ctx['helper']
        adapter=bind_helper(h,ctx['root'],args.root_fd,lambda: (p.verify_current(ctx,args.root_fd),guard.check_authority(args,ctx)))
        if fixture and fault in {'INTERRUPT_CONFIG','CLI_INTERRUPT_CONFIG'}:
            # Fault at the real native config replacement boundary after payload effects.
            # Success path and parent orchestration are never monkeypatched.
            def interrupt(*a,**kw):
                if fault=='CLI_INTERRUPT_CONFIG':
                    marker=run/'interrupt-ready.json'
                    h._write_receipt(marker,{'status':'AT_CONFIG_BOUNDARY','pid':os.getpid(),'root':str(p.FIXTURE_ROOT)})
                    time.sleep(20)
                    raise p.Refusal('CLI interruption did not arrive within fixture bound')
                print('native SIGTERM before config replacement',file=sys.stderr,flush=True)
                os.kill(os.getpid(),signal.SIGTERM)
            h._atomic_replace_config=interrupt
        result=h.apply_manual_restore(root=ctx['root'],plan=ctx['plan'],file_contents=ctx['contents'],config_rel=p.CONFIG,expected_config_sha256=ctx['pre_config_sha'],status_rel=p.STATUS,expected_status_sha256=ctx['state']['status']['sha256'],expected_lists=ctx['lists'])
        if not adapter.effect_verified or not ctx.get('actual_resource'):
            raise p.Refusal('native resource boundary receipt is missing before helper effect')
        result.update(schema='herizon.manual-only-restore.v1',root=str(ctx['root']),root_identity=ctx['root_identity'],source_sha256=ctx['source'],input_sha256=ctx['inputs'],plan_sha256=p.digest(ctx['plan']),certificate_sha256=auth['certificate_sha256'],admission_sha256=auth['admission_sha256'],opened_rootfd=adapter.opened_identity,write_boundary_verified=adapter.effect_verified,effect_boundary_host_resource=ctx['actual_resource'])
        after=p.protected_state(ctx['root'],ctx['lists'],h)
        p.validate_post(ctx['plan'],ctx['state'],after,ctx['post_config_sha'],h)
        if p.volume()!=ctx['volume'] or p.root_identity(ctx['root'],args.root_fd)!=ctx['root_identity'] or p.source_pins()!=ctx['source']: raise p.Refusal('child post-effect identity drift')
        path=run/'helper-receipt.json'
        if fixture and fault=='MISSING_RECEIPT': pass
        elif fixture and fault=='MALFORMED_RECEIPT':
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            os.write(fd,b'{malformed'); os.fsync(fd); os.close(fd)
        else:
            if fixture and fault=='MISMATCHED_RECEIPT': result['root_identity']['inode']+=1
            h._write_receipt(path,result)
        if fixture and fault=='POST_STATUS':
            with open(ctx['root']/p.STATUS,'ab') as f: f.write(b'fixture post drift\n'); f.flush(); os.fsync(f.fileno())
        print(json.dumps({'status':result['status'],'created_count':result['created_count'],'receipt':str(path)}))
        return 0
    except Exception as exc:
        print('R3_CHILD_FAILED: '+type(exc).__name__+': '+str(exc),file=sys.stderr); return 2

if __name__=='__main__': raise SystemExit(main())
