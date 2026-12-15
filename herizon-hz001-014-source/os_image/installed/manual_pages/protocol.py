"""Closed R3 profiles, observations and direct state validation. No effects here."""
from __future__ import annotations
import hashlib, importlib.util, json, os, stat, subprocess, sys
from pathlib import Path
from types import SimpleNamespace

HERE=Path(__file__).resolve().parent
PACKET=Path('E:/JE_Horizon/docs/iron-continuity/20261009-cycle01/herizon') if os.name=='nt' else Path('/mnt/e/JE_Horizon/docs/iron-continuity/20261009-cycle01/herizon')
MOUNT=Path('/root/herizon-100-sprint-20261009/build-volume-90456')
SCRATCH=MOUNT/'private-tests-iron-hz01-c01-native-delivery'
ROOT=MOUNT/'final-builder-root-20261009T90456Z'
FIXTURE_ROOT=SCRATCH/'fixture-rootfs'
PROFILE='HZ01-R3-NATIVE-DELIVERY-DISPOSABLE'
FOUR=sorted('usr/share/man/'+p for p in ('man1','man5','man7','man8'))
FILTER=b'path-exclude /usr/share/man/*\n'
CONFIG='etc/dpkg/dpkg.cfg.d/docker'
STATUS='var/lib/dpkg/status'
RETRY='EXACT_SIGNED_SUBSET_PRE_FILTER_OR_ADJUDICATE_COMPLETE'
BASE_PATH=PACKET/'apply-guard-staging/guarded_apply.py'
BASE_SHA='3939db562b28046bf0699fff8e27cf67f3111c647913186368b25aea4f7f5ac2'
HELPER_PATH=PACKET/'manual-ancestor-candidate/restore_manual_pages.py'
HELPER_SHA='384ccf2996a8c8fc2c166bab80ac19963e25a0094c50cb14565f1997c85c24ed'
CURRENT_INPUT_MANIFEST=HERE/'CURRENT_INPUT_MANIFEST.json'
CURRENT_INPUT_MANIFEST_SHA256='12ac4f4d190801e85946bfcd5d254965364792e51b9c72ae75fdb1d7a98e16d6'
CURRENT_INPUT_MANIFEST_BYTES=1838
CURRENT_RECORD_SOURCE_SHA256='a94d1f430b4b467a94edbc4291f428ccd0ef911843af3133ba571d3dc50fa543'
CURRENT_INPUT_DIR=Path('/mnt/e/JE_Horizon/docs/iron-continuity/20261009-cycle01/herizon/native-qa/iron-hz01-private-evidence-20261010-c01-001/execution/execute-current-input-c13')
CURRENT_INPUT_SOURCE=PACKET/'hz01-native-delivery/current-input-closure-c13'
CURRENT_DOWNLOAD=Path('/mnt/d/HerizonBuildVolume-20261009/manual-page-restoration-archives-003/download-receipt.json')
CURRENT_COVERAGE=Path('/mnt/d/HerizonBuildVolume-20261009/manual-page-restoration-metadata-007/coverage.json')
CURRENT_NATIVE_METADATA=CURRENT_INPUT_SOURCE/'SIGNED_METADATA_NATIVE_C13.json'
CURRENT_AVAILABILITY=CURRENT_INPUT_SOURCE/'NAMED_INPUT_NATIVE_AVAILABILITY_C13.json'
CURRENT_METADATA_DIR=Path('/mnt/d/HerizonBuildVolume-20261009/manual-page-restoration-metadata-007/metadata/fresh')
CURRENT_ARCHIVES=Path('/mnt/d/HerizonBuildVolume-20261009/manual-page-restoration-archives-003/archives')
CURRENT_DOWNLOAD_SHA256='edfa516ab3b328263746958420583e197ba7d248cddf858cfa6af1510856828c'
CURRENT_COVERAGE_SHA256='3b7f69ec67acbc4b7ab9603b92cbfacd73007c934135fac9730731ee237e042c'
CURRENT_NATIVE_METADATA_SHA256='d9b401f83b1b3bc16c2380d185c667134a0271956a3a28b88a529b46e41a7367'
CURRENT_AVAILABILITY_SHA256='2e9a385c9bfbe6ec6a0256b8a2894eb19fe66d8a27d2827783dfbdbd123a013c'
CURRENT_NATIVE_READER_SHA256='778262ddd7aabab5f52f9d47c20fb3ac3eb02cf02e9e0202ded62cea2f6e9566'
CURRENT_VOLUME_SOURCE=CURRENT_INPUT_SOURCE/'DELIVERY_OWNED_VOLUME_CYCLE17_RO_PRIVATE_R1.py'
CURRENT_VOLUME_SHA256='4c322d5e0937397ab88be9378ffc3aa26d96866c45d4485a1007b2a97ca951ee'
CURRENT_COLLECTOR_SOURCE=CURRENT_INPUT_SOURCE/'DELIVERY_SIGNED189_CURRENT_INPUT_CLOSURE_C17_R1.py'
CURRENT_IMAGE=Path('/mnt/d/HerizonBuildVolume-20261009/build-volume-90456.sparse.ext4')
CURRENT_EXPECTED_UUID='bcdf3400-3074-4465-ba16-3b69fa792ae2'
CURRENT_EXPECTED_IMAGE_BYTES=206158430208
CURRENT_EXPECTED_ROOT_ID={'device':1793,'inode':11534337,'uid':0,'gid':0,'mode':0o755}
CURRENT_EXPECTED_ROOT_PATH='/root/herizon-100-sprint-20261009/build-volume-90456/final-builder-root-20261009T90456Z'
CURRENT_EXPECTED_MOUNT='/root/herizon-100-sprint-20261009/build-volume-90456'
CURRENT_ARCHIVE_BYTES=172293632
CURRENT_ARCHIVE_COUNT=189
CURRENT_OLD_OWNER_SHA='c5327d35d3a7a1ace1f46d86277324c437b9e00365014fbc8fa61c843af6e7a3'
CURRENT_OLD_PAYLOAD_SHA='b6aba2a790713d73c1ae64a04f5cf99bf7a88fcbb019abb236bc3b328e261a4e'
CURRENT_DOWNLOAD_BYTES=199927
CURRENT_COVERAGE_BYTES=142945
CURRENT_NATIVE_METADATA_BYTES=27472
CURRENT_AVAILABILITY_BYTES=691168
CURRENT_RUNTIME_INPUT_NAMES=('root_binding','owner_audit','payload_report','download_receipt','coverage')
CORRECTION_GRANT=HERE/'HZ01_HOST_BINDING_AND_NAMESPACE_DIAGNOSIS_GRANT.json'
CORRECTION_GRANT_SHA='89a8486f1d7b6e051272f3600d92420baf8f13c5ca07033073ec01ef3bc8c1eb'
HOST_BINDING_CONFIG=HERE/'HOST_BINDING_CONFIG.json'
PRODUCTION_CONFIG_PIN=HERE/'PRODUCTION_CONFIG_PIN.json'
HOST_RESOURCE_COLLECTOR=HERE/'host_resource.py'
HOST_RESOURCE_PROBE=HERE/'host_resource_probe.py'
PRODUCTION_AUTHORITY=HERE/'authority'
FAULTS={'NONE','EXIT23','TIMEOUT','MISSING_RECEIPT','MALFORMED_RECEIPT','MISMATCHED_RECEIPT','INTERRUPT_CONFIG','CLI_INTERRUPT_CONFIG','REPORT_WRITE','PRE_SPAWN_ROOT','BOUNDARY_ROOT','POST_STATUS'}

class Refusal(RuntimeError): pass
def canonical(x): return json.dumps(x,sort_keys=True,separators=(',',':')).encode()
def sha(x): return hashlib.sha256(x).hexdigest()
def digest(x): return sha(canonical(x))
def _json_no_duplicates(raw,label):
    def pairs(rows):
        out={}
        for key,value in rows:
            if key in out: raise Refusal('duplicate JSON key in '+label)
            out[key]=value
        return out
    try: return json.loads(raw.decode('utf8','strict'),object_pairs_hook=pairs)
    except (UnicodeDecodeError,json.JSONDecodeError) as exc: raise Refusal('invalid bounded JSON: '+label) from exc

def validate_current_input_manifest(raw,expected_manifest_sha256,expected_paths,input_bytes,expected_source_sha256=None,expected_root=str(ROOT)):
    if type(raw) is not bytes or type(expected_manifest_sha256) is not str or not __import__('re').fullmatch('[0-9a-f]{64}',expected_manifest_sha256) or sha(raw)!=expected_manifest_sha256:
        raise Refusal('current input manifest digest mismatch')
    doc=_json_no_duplicates(raw,'current input manifest')
    if type(doc) is not dict or set(doc)!={'schema','provenance','record_source_sha256','root_path','inputs'}: raise Refusal('current input manifest closed schema mismatch')
    if doc['schema']!='jeh/hz01-current-signed189-input-manifest/v1' or doc['provenance']!='NEW_DIRECT_CURRENT_INPUTS_NOT_HISTORICAL_EQUIVALENCE' or doc['root_path']!=expected_root:
        raise Refusal('current input manifest identity/provenance mismatch')
    if type(doc['record_source_sha256']) is not str or not __import__('re').fullmatch('[0-9a-f]{64}',doc['record_source_sha256']): raise Refusal('current input record-source pin malformed')
    if expected_source_sha256 is not None and doc['record_source_sha256']!=expected_source_sha256: raise Refusal('current input record-source pin mismatch')
    if type(expected_paths) is not dict or set(expected_paths)!=set(CURRENT_RUNTIME_INPUT_NAMES) or type(input_bytes) is not dict or set(input_bytes)!=set(CURRENT_RUNTIME_INPUT_NAMES):
        raise Refusal('current input manifest expected-path/bytes key set mismatch')
    rows=doc['inputs']
    if type(rows) is not dict or set(rows)!=set(CURRENT_RUNTIME_INPUT_NAMES): raise Refusal('current input manifest input key set mismatch')
    for name in CURRENT_RUNTIME_INPUT_NAMES:
        row=rows[name]; data=input_bytes[name]
        if type(row) is not dict or set(row)!={'path','sha256','bytes'} or row['path']!=expected_paths[name]: raise Refusal('current input path/schema mismatch: '+name)
        if type(row['sha256']) is not str or not __import__('re').fullmatch('[0-9a-f]{64}',row['sha256']) or type(row['bytes']) is not int or row['bytes']<=0:
            raise Refusal('current input digest/size schema mismatch: '+name)
        if type(data) is not bytes or len(data)!=row['bytes'] or sha(data)!=row['sha256']: raise Refusal('current input bytes differ from exact manifest pin: '+name)
    return doc

def stable_input_bytes(path,expected_sha256,expected_bytes,cap=64*1024*1024):
    path=Path(path)
    if type(expected_sha256) is not str or not __import__('re').fullmatch('[0-9a-f]{64}',expected_sha256) or type(expected_bytes) is not int or not 0<expected_bytes<=cap:
        raise Refusal('invalid fixed input digest/size pin: '+str(path))
    try: before=path.lstat()
    except OSError as exc: raise Refusal('fixed current input unavailable: '+str(path)) from exc
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size!=expected_bytes: raise Refusal('fixed current input type/size/link mismatch: '+str(path))
    flags=os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)
    fd=os.open(path,flags)
    try:
        opened=os.fstat(fd)
        stamp=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_nlink,s.st_mtime_ns,s.st_ctime_ns)
        if stamp(opened)!=stamp(before): raise Refusal('fixed current input identity changed before read: '+str(path))
        chunks=[]; total=0
        while True:
            block=os.read(fd,min(65536,cap+1-total))
            if not block: break
            chunks.append(block); total+=len(block)
            if total>cap: raise Refusal('fixed current input exceeds read bound: '+str(path))
        after=os.fstat(fd); path_after=path.lstat(); data=b''.join(chunks)
        if stamp(after)!=stamp(opened) or stamp(path_after)!=stamp(opened) or path.resolve(strict=True)!=path: raise Refusal('fixed current input changed during read: '+str(path))
    finally: os.close(fd)
    if len(data)!=expected_bytes or sha(data)!=expected_sha256: raise Refusal('fixed current input digest differs from measured pin: '+str(path))
    return data

def current_input_paths():
    return {
        'root_binding':str(CURRENT_INPUT_DIR/'current-root-binding.json'),
        'owner_audit':str(CURRENT_INPUT_DIR/'current-owner-audit.json'),
        'payload_report':str(CURRENT_INPUT_DIR/'current-payload-inspection.json'),
        'download_receipt':str(CURRENT_DOWNLOAD),
        'coverage':str(CURRENT_COVERAGE),
    }

def read_current_input_bundle():
    if CURRENT_INPUT_MANIFEST_SHA256=='UNSET_UNTIL_MEASURED': raise Refusal('current input manifest digest has not been measured')
    manifest_raw=stable_input_bytes(CURRENT_INPUT_MANIFEST,CURRENT_INPUT_MANIFEST_SHA256,CURRENT_INPUT_MANIFEST_BYTES,2*1024*1024)
    manifest=_json_no_duplicates(manifest_raw,'current input manifest')
    paths=current_input_paths()
    rows=manifest.get('inputs') if type(manifest) is dict else None
    if type(rows) is not dict or set(rows)!=set(CURRENT_RUNTIME_INPUT_NAMES): raise Refusal('current input manifest closed input set mismatch')
    raw={}
    for name,path in paths.items():
        row=rows.get(name)
        if type(row) is not dict or set(row)!={'path','sha256','bytes'} or row.get('path')!=path: raise Refusal('current input manifest fixed path/schema mismatch: '+name)
        cap=64*1024*1024 if name=='payload_report' else 16*1024*1024
        raw[name]=stable_input_bytes(Path(path),row.get('sha256'),row.get('bytes'),cap)
    validate_current_input_manifest(manifest_raw,CURRENT_INPUT_MANIFEST_SHA256,paths,raw,
        expected_source_sha256=CURRENT_RECORD_SOURCE_SHA256,expected_root=str(ROOT))
    # Historical signed acquisition files remain their original bytes and pins.
    if sha(raw['download_receipt'])!=CURRENT_DOWNLOAD_SHA256 or len(raw['download_receipt'])!=CURRENT_DOWNLOAD_BYTES:
        raise Refusal('historical download receipt changed')
    if sha(raw['coverage'])!=CURRENT_COVERAGE_SHA256 or len(raw['coverage'])!=CURRENT_COVERAGE_BYTES:
        raise Refusal('historical coverage changed')
    docs={name:_json_no_duplicates(data,name) for name,data in raw.items()}
    input_pins={'manifest':sha(manifest_raw),**{name:sha(data) for name,data in raw.items()}}
    return manifest,docs,raw,input_pins

def current_collector():
    if sha(CURRENT_COLLECTOR_SOURCE.read_bytes())!=CURRENT_RECORD_SOURCE_SHA256:
        raise Refusal('current-record collector source drift')
    return load('hz01_current_signed189_collector',CURRENT_COLLECTOR_SOURCE)
def load(name,path,expected_sha256=None):
    if expected_sha256 is not None and sha(Path(path).read_bytes())!=expected_sha256: raise Refusal('pinned module source digest mismatch: '+str(path))
    spec=importlib.util.spec_from_file_location(name,path)
    if spec is None or spec.loader is None: raise Refusal('cannot load pinned module: '+str(path))
    mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    if expected_sha256 is not None and sha(Path(path).read_bytes())!=expected_sha256: raise Refusal('pinned module changed during load: '+str(path))
    return mod
def base():
    if sha(BASE_PATH.read_bytes())!=BASE_SHA: raise Refusal('frozen baseline source drift')
    return load('hz01_r3_readonly_baseline',BASE_PATH)
def helper():
    if sha(HELPER_PATH.read_bytes())!=HELPER_SHA: raise Refusal('frozen helper source drift')
    return load('hz01_r3_frozen_helper',HELPER_PATH)
def volume():
    if sha(CURRENT_VOLUME_SOURCE.read_bytes())!=CURRENT_VOLUME_SHA256: raise Refusal('current read-only volume source drift')
    mod=load('hz01_c17_readonly_volume',CURRENT_VOLUME_SOURCE,CURRENT_VOLUME_SHA256)
    fd=os.open(CURRENT_IMAGE,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        mod.IMAGE_FD=fd; mod.HELD=[(CURRENT_IMAGE,fd)]
        image=mod.image_guard()
        mount=mod.mounted_guard(True)
        mod.loop_backing_now(fd)
        options=current_collector().normalize_readonly_kernel_options(mount.get('options'))
        observed={'image':image,'mount':{'target':mount.get('target'),'source':mount.get('source'),'fstype':mount.get('fstype'),'uuid':mount.get('uuid'),'kernel_options_raw':mount.get('options'),'options':options,'mode':'READ_ONLY_NO_RECOVERY'}}
    finally:
        mod.HELD=[]; mod.IMAGE_FD=None; os.close(fd)
    if observed['image'].get('path')!=str(CURRENT_IMAGE) or observed['image'].get('bytes')!=CURRENT_EXPECTED_IMAGE_BYTES:
        raise Refusal('current mounted backing image path/size mismatch')
    if observed['mount'].get('uuid')!=CURRENT_EXPECTED_UUID or observed['mount'].get('target')!=str(MOUNT):
        raise Refusal('current read-only mount UUID/target mismatch')
    return observed
def require_private(path):
    b=base(); s=b.require_canonical(path,directory=True)
    if s.st_uid!=0 or stat.S_IMODE(s.st_mode)!=0o700: raise Refusal('private root-owned directory required: '+str(path))
    if s.st_dev!=MOUNT.stat().st_dev: raise Refusal('scratch/evidence is not on guarded D ext4')
    return s
def bootstrap_scratch():
    volume()
    if not SCRATCH.exists(): SCRATCH.mkdir(mode=0o700)
    require_private(SCRATCH)
    for p in (SCRATCH/'production-evidence',SCRATCH/'fixture-evidence'):
        if not p.exists(): p.mkdir(mode=0o700)
        require_private(p)
def root_identity(root,held_fd=None):
    s=base().require_canonical(root,directory=True)
    if s.st_dev!=MOUNT.stat().st_dev or (s.st_uid,s.st_gid)!=(0,0): raise Refusal('root ownership/device mismatch')
    if held_fd is not None:
        f=os.fstat(held_fd)
        if (s.st_dev,s.st_ino)!=(f.st_dev,f.st_ino): raise Refusal('path root differs from held rootfd')
    return {'path':str(root),'device':s.st_dev,'inode':s.st_ino}
def source_pins():
    b=base()
    names=('guarded_apply.py','protocol.py','authority.py','write_boundary_adapter.py','native_child.py',
           'native_controls.py','PRODUCTION_CONFIG_PIN.json','HOST_BINDING_CONFIG.json',
           'host_resource.py','host_resource_probe.py')
    pins={n:b.sha256_file(HERE/n) for n in names}
    pins['frozen_helper']=HELPER_SHA; pins['frozen_baseline']=BASE_SHA
    pins['inherited_tests']=b.sha256_file(PACKET/'manual-ancestor-candidate/test_restore_manual_pages.py')
    if pins['inherited_tests']!='997ac579c570762ed4361603e6612c44a2e9a6366a3e6707253d1e3bb9266693': raise Refusal('inherited tests changed')
    pins['correction_grant']=b.sha256_file(CORRECTION_GRANT)
    if pins['correction_grant']!=CORRECTION_GRANT_SHA: raise Refusal('host-binding correction grant changed')
    pins['current_input_manifest']=sha(stable_input_bytes(CURRENT_INPUT_MANIFEST,CURRENT_INPUT_MANIFEST_SHA256,CURRENT_INPUT_MANIFEST_BYTES,2*1024*1024))
    pins['current_record_collector']=sha(stable_input_bytes(CURRENT_COLLECTOR_SOURCE,CURRENT_RECORD_SOURCE_SHA256,(CURRENT_INPUT_SOURCE/'DELIVERY_SIGNED189_CURRENT_INPUT_CLOSURE_C17_R1.py').stat().st_size,4*1024*1024))
    pins['current_ro_volume']=sha(stable_input_bytes(CURRENT_VOLUME_SOURCE,CURRENT_VOLUME_SHA256,CURRENT_VOLUME_SOURCE.stat().st_size,4*1024*1024))
    return pins

def host_binding_config():
    raw=HOST_BINDING_CONFIG.read_bytes()
    doc=json.loads(raw)
    expected={
        'schema':'herizon.hz01.host-binding-config-r3/v1',
        'host_binding':{
            'physical_host_name':'MOTHERSHIP',
            'logical_protected_workload':'Haven',
            'resource_policy':'C100_E60_FINITE_COMMIT_LT88',
        },
        'production_config_sha256':sha(PRODUCTION_CONFIG_PIN.read_bytes()),
        'correction_grant_sha256':CORRECTION_GRANT_SHA,
        'profile':PROFILE,
        'scratch_path':SCRATCH.as_posix(),
        'production_authority_relative_path':'authority',
    }
    if doc!=expected: raise Refusal('fixed host-binding configuration mismatch')
    if sha(CORRECTION_GRANT.read_bytes())!=CORRECTION_GRANT_SHA: raise Refusal('host-binding correction grant digest mismatch')
    return doc,sha(raw)

def runtime_paths():
    return {
        'candidate_scope_path':r'E:\JE_Horizon\docs\iron-continuity\20261009-cycle01\herizon\hz01-native-delivery\candidate-current-precheck-c15',
        'profile':PROFILE,
        'scratch_path':SCRATCH.as_posix(),
        'production_authority_path':str(PRODUCTION_AUTHORITY),
    }

def synthetic_inputs():
    data=b'R3 native disposable manual payload\n'
    plan={p:{'type':'directory','uid':0,'gid':0,'mode':0o755,'size':0} for p in FOUR+['usr/share/man/fr','usr/share/man/fr/man5']}
    plan['usr/share/man/fr/man5/synthetic.5']={'type':'regular','uid':0,'gid':0,'mode':0o644,'size':len(data),'sha256':sha(data)}
    plan['usr/share/man/fr/man5/alias.5']={'type':'symlink','uid':0,'gid':0,'mode':0o777,'size':0,'link_target':'synthetic.5'}
    contents={'usr/share/man/fr/man5/synthetic.5':data}
    return plan,contents

def read_profile():
    p=SCRATCH/'fixture-profile.json'
    b=base(); b.require_canonical(p,directory=False)
    st=p.stat()
    if (st.st_uid,stat.S_IMODE(st.st_mode))!=(0,0o600) or st.st_size>1024*1024: raise Refusal('invalid fixture profile file')
    doc=json.loads(p.read_bytes())
    keys={'schema','profile','root_identity','baseline','plan_sha256','fault','run_token'}
    if set(doc)!=keys or doc['schema']!='herizon.hz01.fixture-profile-r3/v1' or doc['profile']!=PROFILE: raise Refusal('closed fixture profile marker missing')
    if doc['fault'] not in FAULTS: raise Refusal('unknown fixture fault')
    if doc['plan_sha256']!=digest(synthetic_inputs()[0]): raise Refusal('fixture signed plan drift')
    if doc['root_identity']!=root_identity(FIXTURE_ROOT): raise Refusal('fixture root identity differs from compiled manifest')
    if type(doc['run_token']) is not str or not __import__('re').fullmatch('[A-Za-z0-9_-]{1,64}',doc['run_token']): raise Refusal('fixture run token invalid')
    return doc

def fixture_input_digest(doc):
    # Fault selector/run token are disposable harness controls, never production inputs.
    return digest({k:v for k,v in doc.items() if k not in {'fault','run_token'}})

def protected_state(root,lists,h):
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        def regular(rel,mode,cap=32*1024*1024):
            st=h._stat_rel(fd,rel)
            if not stat.S_ISREG(st.st_mode) or (st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))!=(0,0,mode): raise Refusal('protected metadata drift: '+rel)
            return {'sha256':sha(h._read_rel(fd,rel,cap=cap)),'uid':st.st_uid,'gid':st.st_gid,'mode':mode,'type':'regular'}
        status=regular(STATUS,0o644)
        config=regular(CONFIG,0o644,1024*1024)
        policy=regular('usr/sbin/policy-rc.d',0o755,1024*1024)
        trust={'sources':regular('etc/apt/sources.list.d/herizon-desktop.list',0o644,1024*1024),'keyring':regular('usr/share/keyrings/debian-archive-keyring.pgp',0o644)}
        link='usr/share/keyrings/debian-archive-keyring.gpg'; ls=h._stat_rel(fd,link)
        if not stat.S_ISLNK(ls.st_mode) or (ls.st_uid,ls.st_gid)!=(0,0): raise Refusal('keyring link metadata invalid')
        trust['keyring_link']={'target':h._readlink_rel(fd,link),'uid':ls.st_uid,'gid':ls.st_gid,'type':'symlink'}
        owner={k:{'path':rel,**regular(rel,0o644,8*1024*1024)} for k,(rel,_) in lists.items()}
        tree=h._snapshot_tree(fd)
        return {'status':status,'config':config,'policy':policy,'trust':trust,'owner_lists':owner,'manual_tree':tree}
    finally: os.close(fd)

def validate_state_schema(s):
    if type(s) is not dict or set(s)!={'status','config','policy','trust','owner_lists','manual_tree'}: raise Refusal('missing protected state keys')
    for key in ('status','config','policy'):
        row=s[key]
        if type(row) is not dict or set(row)!={'sha256','uid','gid','mode','type'}: raise Refusal('missing protected metadata: '+key)
        if type(row['sha256']) is not str or not __import__('re').fullmatch('[0-9a-f]{64}',row['sha256']): raise Refusal('invalid protected digest')
        if any(type(row[k]) is not int for k in ('uid','gid','mode')) or row['type']!='regular': raise Refusal('invalid protected types')
    if type(s['trust']) is not dict or set(s['trust'])!={'sources','keyring','keyring_link'}: raise Refusal('trust state missing')
    if type(s['owner_lists']) is not dict or not s['owner_lists'] or type(s['manual_tree']) is not dict: raise Refusal('owner/tree state missing')
    # Recursively validate nested protected records by the same mandatory schema.
    for row in (s['trust']['sources'],s['trust']['keyring'],*s['owner_lists'].values()):
        if type(row) is not dict or not {'sha256','uid','gid','mode','type'}<=set(row) or row['type']!='regular' or not __import__('re').fullmatch('[0-9a-f]{64}',str(row['sha256'])) or any(type(row[k]) is not int for k in ('uid','gid','mode')): raise Refusal('nested protected fields missing')
    link=s['trust']['keyring_link']
    if type(link) is not dict or set(link)!={'target','uid','gid','type'} or type(link['target']) is not str or type(link['uid']) is not int or type(link['gid']) is not int or link['type']!='symlink': raise Refusal('keyring link required fields missing')

def match_tree(plan,tree,h,complete=False,allowed_baseline=None):
    expected={p:h._expected_tree_row(r) for p,r in plan.items()}
    if 'usr/share/man' not in tree or tree['usr/share/man']['type']!='directory': raise Refusal('manual base missing')
    extras=set(tree)-{'usr/share/man'}-set(plan)
    if extras and (allowed_baseline is None or tree!=allowed_baseline): raise Refusal('foreign manual tree')
    missing=[]
    for p,row in expected.items():
        current=tree.get(p)
        if current is None: missing.append(p); continue
        allowed=not complete and plan[p]['type']=='directory' and h._existing_directory_matches_plan(p,current,plan[p])
        if current!=row and not allowed: raise Refusal('manual object metadata/content drift: '+p)
    # A missing ancestor is permitted only when explicitly signed as a directory.
    for p in plan:
        for i in range(3,len(p.split('/'))):
            parent='/'.join(p.split('/')[:i])
            if parent in plan:
                if plan[parent]['type']!='directory': raise Refusal('signed ancestor is not directory')
            elif parent not in tree or tree[parent]['type']!='directory': raise Refusal('unplanned/missing ancestor')
    if complete and missing: raise Refusal('incomplete poststate')
    return missing

def validate_post(plan,before,after,config_sha,h):
    validate_state_schema(before); validate_state_schema(after)
    for k in ('status','policy','trust','owner_lists'):
        if before[k]!=after[k]: raise Refusal('poststate protected drift: '+k)
    if after['config']!={**before['config'],'sha256':config_sha}: raise Refusal('config differs from exact one-line removal')
    match_tree(plan,after['manual_tree'],h,complete=True)
    if after['manual_tree']['usr/share/man']!=before['manual_tree']['usr/share/man']: raise Refusal('manual base metadata changed')

def production_inputs(h,volume_observation=None,collect=False):
    if collect: raise Refusal('current-input PRECHECK does not collect helper write payloads')
    manifest,docs,raw,input_pins=read_current_input_bundle()
    binding=docs['root_binding']; owner=docs['owner_audit']; payload=docs['payload_report']
    download=docs['download_receipt']; coverage=docs['coverage']
    gen=current_collector()
    for name,doc,expected_schema,expected_status in (
        ('root binding',binding,'herizon.manual-current-root-binding-observation.v1','CURRENT_EXACT_D90456_ROOT_AND_BACKING_OBSERVED'),
        ('owner observation',owner,'herizon.manual-current-owner-observation.v2','CURRENT_ROOT_SIGNED_COHORT_OWNER_STATE_MATCH'),
        ('payload observation',payload,'herizon.manual-package-payload-readback.v1','ARCHIVE_MANUAL_PAYLOAD_MATCHES_INSTALLED_LISTS'),
    ):
        if doc.get('schema')!=expected_schema or doc.get('status')!=expected_status or doc.get('acceptance')!='NOT_CHECKED':
            raise Refusal('current '+name+' schema/status/acceptance mismatch')
        if doc.get('observation_source_sha256')!=CURRENT_RECORD_SOURCE_SHA256:
            raise Refusal('current '+name+' source provenance mismatch')
    if binding.get('rootfs_modified') is not False or owner.get('package_state_modified') is not False or owner.get('builder_root_modified') is not False or owner.get('package_archives_downloaded') is not False or payload.get('manual_payload_restored') is not False or payload.get('package_state_modified') is not False or payload.get('builder_root_modified') is not False:
        raise Refusal('current input records report a write or download')
    if owner.get('historical_owner_audit')!={'status':'UNAVAILABLE','expected_sha256':CURRENT_OLD_OWNER_SHA,'native_availability_status':'UNAVAILABLE'}:
        raise Refusal('historical owner audit must remain unavailable')
    if owner.get('historical_signed_acquisition_lineage')!={'download_receipt_sha256':CURRENT_DOWNLOAD_SHA256,'coverage_sha256':CURRENT_COVERAGE_SHA256,'historical_owner_audit_sha256':CURRENT_OLD_OWNER_SHA}:
        raise Refusal('historical signed acquisition lineage changed')
    if binding.get('historical_root_binding')!={'status':'UNAVAILABLE','expected_sha256':'efce7114267bb44d159d1e0124f9e8b344752a01070dd5c5abb7492cb3c2f8d5','native_availability_status':'UNAVAILABLE'}:
        raise Refusal('historical root binding must remain unavailable')
    if payload.get('historical_owner_audit_sha256')!=CURRENT_OLD_OWNER_SHA or payload.get('historical_payload_report')!={'status':'UNAVAILABLE','expected_sha256':CURRENT_OLD_PAYLOAD_SHA}:
        raise Refusal('historical owner/payload status or pin changed')
    if payload.get('download_receipt_sha256')!=CURRENT_DOWNLOAD_SHA256 or payload.get('coverage_sha256')!=CURRENT_COVERAGE_SHA256:
        raise Refusal('current payload no longer binds original signed acquisition records')
    if download.get('schema')!='herizon.manual-signed-archives.v1' or download.get('status')!='EXACT_SIGNED_ARCHIVES_DOWNLOADED' or download.get('acceptance')!='NOT_CHECKED' or download.get('owner_audit_sha256')!=CURRENT_OLD_OWNER_SHA or download.get('coverage_sha256')!=CURRENT_COVERAGE_SHA256:
        raise Refusal('immutable historical download receipt contract/lineage mismatch')
    if download.get('root')!=str(ROOT) or download.get('dpkg_status_sha256')!=h.STATUS_SHA256 or download.get('dpkg_exclusion_config_sha256')!=h.DOCKER_CONFIG_SHA256:
        raise Refusal('historical download receipt target/root-state pin mismatch')
    if coverage.get('schema')!='herizon.manual-current-index-coverage.v1' or coverage.get('status')!='FRESH_SIGNED_INDEXES_VERIFIED' or coverage.get('acceptance')!='NOT_CHECKED' or coverage.get('owner_audit_sha256')!=CURRENT_OLD_OWNER_SHA:
        raise Refusal('immutable historical coverage contract/lineage mismatch')
    if coverage.get('root')!=str(ROOT) or coverage.get('keyring_sha256')!=h.KEYRING_TARGET_SHA256:
        raise Refusal('historical coverage target/keyring mismatch')
    if len(coverage.get('fresh_signed_exact_rows',[]))!=CURRENT_ARCHIVE_COUNT or coverage.get('fresh_signed_exact_row_count')!=CURRENT_ARCHIVE_COUNT or coverage.get('missing_fresh_exact_row_count')!=0 or coverage.get('package_archives_downloaded') is not False or coverage.get('archives_downloaded')!=0:
        raise Refusal('historical signed coverage does not contain exact 189 rows')
    if download.get('downloaded_archive_count')!=CURRENT_ARCHIVE_COUNT or download.get('downloaded_archive_bytes')!=CURRENT_ARCHIVE_BYTES or download.get('package_state_modified') is not False or download.get('builder_root_modified') is not False:
        raise Refusal('historical archive cohort count/byte or no-write boundary mismatch')

    args=SimpleNamespace(root=str(ROOT),root_binding=str(CURRENT_INPUT_DIR/'current-root-binding.json'),
        root_binding_sha256=sha(raw['root_binding']),expected_root_uuid=CURRENT_EXPECTED_UUID,
        expected_backing_image_path=str(CURRENT_IMAGE),expected_backing_image_bytes=CURRENT_EXPECTED_IMAGE_BYTES,
        owner_audit=str(CURRENT_INPUT_DIR/'current-owner-audit.json'),download_receipt=str(CURRENT_DOWNLOAD),
        coverage_report=str(CURRENT_COVERAGE),payload_report=str(CURRENT_INPUT_DIR/'current-payload-inspection.json'),
        archive_dir=str(CURRENT_ARCHIVES))
    h._validate_root_binding(binding,args,str(ROOT))
    root_stat=ROOT.lstat()
    root_observed={'device':root_stat.st_dev,'inode':root_stat.st_ino,'uid':root_stat.st_uid,'gid':root_stat.st_gid,'mode':stat.S_IMODE(root_stat.st_mode)}
    if not stat.S_ISDIR(root_stat.st_mode) or stat.S_ISLNK(root_stat.st_mode) or root_observed!=CURRENT_EXPECTED_ROOT_ID:
        raise Refusal('current fixed builder root type/owner/mode/identity mismatch')
    if binding.get('current_root_identity')!=root_observed or owner.get('current_observation',{}).get('root_identity')!=root_observed:
        raise Refusal('current root identity differs across independently generated records')
    root_state=h._verify_root_state_files(ROOT)
    state_fd=os.open(ROOT,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        status_raw=h._read_rel(state_fd,STATUS,cap=32*1024*1024)
        docker_raw=h._read_rel(state_fd,CONFIG,cap=1024*1024)
    finally: os.close(state_fd)
    if sha(status_raw)!=h.STATUS_SHA256 or sha(docker_raw)!=h.DOCKER_CONFIG_SHA256:
        raise Refusal('current dpkg status or docker exclusion bytes differ from frozen pins')
    root_state['dpkg_status_sha256']=sha(status_raw); root_state['docker_config_sha256']=sha(docker_raw)
    if owner.get('current_observation',{}).get('root_state_files')!=root_state:
        raise Refusal('current root state files differ from owner observation')
    if (binding.get('dpkg_status_sha256'),binding.get('docker_config_sha256'),binding.get('policy_rc_sha256'),binding.get('apt_sources_sha256'),binding.get('keyring_sha256'))!=(h.STATUS_SHA256,h.DOCKER_CONFIG_SHA256,h.POLICY_RC_SHA256,h.APT_SOURCES_SHA256,h.KEYRING_TARGET_SHA256):
        raise Refusal('current root binding state pins differ from frozen helper')
    if owner.get('freshD90456',{}).get('root')!=str(ROOT) or owner['freshD90456'].get('status_sha256')!=h.STATUS_SHA256 or owner['freshD90456'].get('docker_cfg_sha256')!=h.DOCKER_CONFIG_SHA256:
        raise Refusal('current owner record root/status/config identity mismatch')
    if volume_observation is None or binding.get('current_mounted_volume')!=volume_observation or owner.get('current_observation',{}).get('mounted_volume') not in (None,volume_observation):
        raise Refusal('current mounted volume differs from native read-only observation')
    if binding.get('mount_uuid')!=CURRENT_EXPECTED_UUID or binding.get('mount_target')!=str(MOUNT) or binding.get('filesystem')!='ext4' or binding.get('backing_image_path')!=str(CURRENT_IMAGE) or binding.get('backing_image_bytes')!=CURRENT_EXPECTED_IMAGE_BYTES:
        raise Refusal('current root binding image/volume pins mismatch')

    native_raw=stable_input_bytes(CURRENT_NATIVE_METADATA,CURRENT_NATIVE_METADATA_SHA256,CURRENT_NATIVE_METADATA_BYTES,2*1024*1024)
    availability_raw=stable_input_bytes(CURRENT_AVAILABILITY,CURRENT_AVAILABILITY_SHA256,CURRENT_AVAILABILITY_BYTES,2*1024*1024)
    native=_json_no_duplicates(native_raw,'native signed metadata custody')
    availability=_json_no_duplicates(availability_raw,'native archive availability')
    if native.get('schema')!='jeh/hz01-current-signed-metadata-native-read/v1' or native.get('source_reader_sha256')!=CURRENT_NATIVE_READER_SHA256 or native.get('D_written') is not False:
        raise Refusal('native signed metadata source/readonly contract mismatch')
    if availability.get('schema')!='jeh/hz01-current-input-availability-native/v1' or availability.get('D_written') is not False or availability.get('production_apply') is not False or availability.get('historical_custody')!='UNPROVEN':
        raise Refusal('native archive availability source/readonly contract mismatch')
    metadata_rows=native.get('rows')
    if type(metadata_rows) is not list or len(metadata_rows)!=6: raise Refusal('native signed metadata must name exactly six current inputs')
    suites=('trixie','trixie-security','trixie-backports')
    metadata_by={(row.get('suite'),row.get('kind')):row for row in metadata_rows if type(row) is dict}
    if len(metadata_by)!=6 or set(metadata_by)!={(suite,kind) for suite in suites for kind in ('inrelease','packages_xz')}:
        raise Refusal('native signed metadata suite/path set mismatch')
    for row in metadata_rows:
        ident=row.get('identity',{})
        if row.get('native_api') is not True or row.get('share_write_delete_omitted') is not True or row.get('pin_matches') is False or row.get('sha256')!=row.get('expected_sha256') or ident.get('bytes')!=row.get('expected_bytes'):
            raise Refusal('native signed metadata bytes/handle custody mismatch')
    proof_by_suite={}
    coverage_meta={row.get('suite'):row for row in coverage.get('fresh_metadata',[]) if type(row) is dict}
    if set(coverage_meta)!=set(suites): raise Refusal('signed coverage suite set mismatch')
    keyring=ROOT/'usr/share/keyrings/debian-archive-keyring.pgp'
    packages={}
    for suite in suites:
        ir=metadata_by[(suite,'inrelease')]; px=metadata_by[(suite,'packages_xz')]
        inrelease=CURRENT_METADATA_DIR/suite/'InRelease'; packages_path=CURRENT_METADATA_DIR/suite/'Packages.xz'
        win_root=__import__('pathlib').PureWindowsPath(r'D:\HerizonBuildVolume-20261009\manual-page-restoration-metadata-007\metadata\fresh')/suite
        if __import__('pathlib').PureWindowsPath(ir.get('path',''))!=win_root/'InRelease' or __import__('pathlib').PureWindowsPath(px.get('path',''))!=win_root/'Packages.xz':
            raise Refusal('native signed metadata exact path mismatch: '+suite)
        cm=coverage_meta[suite]
        proof=gen.verify_gpg_release(inrelease,keyring,suite,ir['expected_sha256'],ir['expected_bytes'])
        package_raw=gen.stable_file(packages_path,128*1024*1024,px['expected_sha256'],px['expected_bytes'])
        gen.validate_packages_binding(proof['sha256_table'],suite,sha(package_raw),len(package_raw),cm.get('packages_sha256'),cm.get('packages_bytes'))
        if cm.get('valid_until')!=proof.get('valid_until'): raise Refusal('signed coverage Valid-Until differs from current signature: '+suite)
        packages[suite]=gen.parse_packages(package_raw,suite)
        proof.update({'packages_xz_sha256':sha(package_raw),'packages_xz_bytes':len(package_raw),'packages_xz_inrelease_path':'main/binary-amd64/Packages.xz'})
        proof_by_suite[suite]=proof
    proofs=[proof_by_suite[s] for s in suites]
    if payload.get('signed_metadata_verification')!=proofs or owner.get('signed_metadata_verification')!=proofs:
        raise Refusal('current record signature evidence differs from independently verified signed metadata')
    signed=gen.current_package_rows(packages,coverage,proofs)
    required=owner.get('freshD90456',{}).get('required_exact_same_version_restore_cohort')
    if type(required) is not list or len(required)!=CURRENT_ARCHIVE_COUNT: raise Refusal('current owner cohort is not exactly 189 rows')
    cohort={}
    for row in required:
        if type(row) is not dict or set(row)!={'package','version','architecture','filename','sha256','size'}: raise Refusal('current cohort row schema mismatch')
        key=f"{row['package']}|{row['version']}|{row['architecture']}"
        if key in cohort or key not in signed or (row['filename'],row['sha256'],row['size'])!=(signed[key]['filename'],signed[key]['sha256'],signed[key]['bytes']):
            raise Refusal('current owner cohort differs from verified signed Packages: '+key)
        cohort[key]=row
    if set(cohort)!=set(signed): raise Refusal('current owner cohort key set differs from signed Packages')

    payload_inputs={'archive_manual_payloads':payload.get('archive_manual_payloads'),'manual_payload_entry_count':payload.get('manual_payload_entry_count')}
    if payload.get('root')!=str(ROOT) or payload.get('owner_audit_sha256')!=sha(raw['owner_audit']) or payload.get('dpkg_status_sha256')!=h.STATUS_SHA256 or payload.get('dpkg_exclusion_config_sha256')!=h.DOCKER_CONFIG_SHA256 or payload.get('manual_payload_paths_match_installed_dpkg_lists') is not True:
        raise Refusal('current payload evidence cross-pin mismatch')
    plan,by_owner=h._merge_payload_rows(payload_inputs)
    if set(by_owner)!=set(cohort): raise Refusal('signed cohort differs from owner payload row set')
    archives_doc=download.get('archives',{})
    signed_rows={row.get('owner_key'):row for row in coverage.get('fresh_signed_exact_rows',[]) if type(row) is dict}
    native_archives=availability.get('archives')
    if type(native_archives) is not list or len(native_archives)!=CURRENT_ARCHIVE_COUNT: raise Refusal('native archive custody row count mismatch')
    native_archive_by={row.get('owner_key'):row for row in native_archives if type(row) is dict}
    if len(native_archive_by)!=CURRENT_ARCHIVE_COUNT or set(archives_doc)!=set(cohort) or set(signed_rows)!=set(cohort) or set(native_archive_by)!=set(cohort):
        raise Refusal('current signed/archive/native custody identity maps disagree')
    archive_names=download.get('archive_output_filenames')
    if type(archive_names) is not list or len(archive_names)!=CURRENT_ARCHIVE_COUNT or len(set(archive_names))!=CURRENT_ARCHIVE_COUNT or set(os.listdir(CURRENT_ARCHIVES))!=set(archive_names):
        raise Refusal('current archive directory membership differs from immutable receipt')
    archive_paths={}; archive_pins={}; archive_bytes=0
    for key,row in archives_doc.items():
        ar=row.get('archive',{}); item=cohort[key]; signed_row=signed[key]; native_row=native_archive_by[key]
        gen.validate_native_archive_row(native_row,ar,key)
        path=Path(ar.get('path',''))
        if str(path.parent)!=str(CURRENT_ARCHIVES) or path.name not in archive_names: raise Refusal('archive source path outside exact D archive leaf: '+key)
        if (ar.get('sha256'),ar.get('bytes'),row.get('expected_sha256'),row.get('expected_bytes'))!=(signed_row['sha256'],signed_row['bytes'],signed_row['sha256'],signed_row['bytes']):
            raise Refusal('archive identity differs from current signed Packages: '+key)
        exact_identity=[item['package'],item['version'],item['architecture']]
        if row.get('identity')!=exact_identity or row.get('dpkg_deb_identity')!={'Package':item['package'],'Version':item['version'],'Architecture':item['architecture']} or row.get('metadata_kind')!='fresh' or row.get('signed_filename')!=signed_row['filename'] or row.get('suite')!=signed_row['suite']:
            raise Refusal('immutable archive receipt row identity differs from current cohort: '+key)
        h._verify_archive_file(path,signed_row['sha256'],signed_row['bytes'])
        if h._read_deb_identity(path)!=(item['package'],item['version'],item['architecture']): raise Refusal('actual DEB identity differs from signed cohort: '+key)
        archive_bytes+=signed_row['bytes']; archive_paths[key]=path
        archive_pins[key]={'path':str(path),'sha256':signed_row['sha256'],'bytes':signed_row['bytes']}
    if archive_bytes!=CURRENT_ARCHIVE_BYTES: raise Refusal('actual signed archive byte total mismatch')
    h._scan_all_archives(archive_paths,by_owner,collect_bytes=False)

    lists=h._read_owner_lists(ROOT,cohort,by_owner)
    observed_lists={key:{'path':value[0],'sha256':value[1]} for key,value in lists.items()}
    owner_observation=owner.get('current_observation',{})
    if owner_observation.get('owner_list_sha256')!=observed_lists: raise Refusal('current dpkg owner-list bytes differ from measured owner record')
    manual_list_count=0
    root_fd=os.open(ROOT,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for key,(rel,expected_list_sha) in lists.items():
            list_raw=h._read_rel(root_fd,rel,cap=8*1024*1024)
            if sha(list_raw)!=expected_list_sha: raise Refusal('dpkg owner list changed during current read: '+key)
            manual_list_count+=sum(1 for line in list_raw.decode('utf8','strict').splitlines() if line.startswith('/usr/share/man/'))
        status_raw=h._read_rel(root_fd,STATUS,cap=32*1024*1024)
        actual_tree=h._snapshot_tree(root_fd)
    finally: os.close(root_fd)
    gen.validate_current_manual_list_count(manual_list_count,by_owner)
    if sha(status_raw)!=h.STATUS_SHA256: raise Refusal('current dpkg status differs from frozen helper')
    installed=h._status_identity_map(status_raw)
    for key,row in cohort.items():
        if installed.get((row['package'],row['architecture']))!=(row['version'],'install ok installed'):
            raise Refusal('current installed package differs from exact signed cohort: '+key)
    baseline_tree=payload.get('current_manual_tree_baseline')
    baseline_sha=payload.get('current_manual_tree_baseline_sha256')
    if type(baseline_tree) is not dict or type(baseline_sha) is not str or sha(canonical(baseline_tree))!=baseline_sha or payload.get('current_manual_tree_baseline_status')!='CURRENT_READONLY_ROOT_SNAPSHOT_FOR_OFFPLAN_PRESERVATION':
        raise Refusal('current manual-tree baseline schema/digest/status mismatch')
    if actual_tree!=baseline_tree or owner_observation.get('current_manual_tree_sha256')!=baseline_sha:
        raise Refusal('current D manual tree differs from directly measured off-plan preservation baseline')
    owner_state=gen.summarize_current_owner_state(plan,by_owner,payload['archive_manual_payloads'],actual_tree,h)
    if owner_state['accepted_pre_restore_normalization_paths']!=sorted(h._APPROVED_MANUAL_DIRECTORY_NORMALIZATIONS) or owner_state['accepted_pre_restore_normalization_count']!=4 or owner_state['plan_paths_accepted_pre_restore']!=4 or owner_state['plan_paths_missing_or_different']!=3057 or owner_state['missing_manual_owner_packages_observed']!=CURRENT_ARCHIVE_COUNT:
        raise Refusal('current owner/manual state differs from exact accepted 4/3057 boundary')
    if manual_list_count!=owner['freshD90456'].get('manual_file_paths_listed_observed') or owner_state['missing_manual_owner_packages_observed']!=owner['freshD90456'].get('missing_manual_owner_packages_observed'):
        raise Refusal('current owner counts differ from direct owner record')
    owner_observed_fields=('strict_exact_plan_paths_present','accepted_pre_restore_normalization_paths','accepted_pre_restore_normalization_count','plan_paths_accepted_pre_restore','plan_paths_missing_or_different','current_paths_outside_signed_plan','owner_observations')
    if any(owner_observation.get(key)!=owner_state.get(key) for key in owner_observed_fields): raise Refusal('current owner tree summary differs from direct collector output')

    counts={'archives':CURRENT_ARCHIVE_COUNT,'archive_bytes':archive_bytes,'payload_rows_by_owner':sum(len(rows) for rows in by_owner.values()),'unique_plan_paths':len(plan),'signed_directory_paths':sum(row['type']=='directory' for row in plan.values()),'regular_payload_paths':sum(row['type']=='regular' for row in plan.values()),'existing_matching_paths':owner_state['plan_paths_accepted_pre_restore'],'missing_paths':owner_state['plan_paths_missing_or_different'],'conflicts':0,'missing_parent_exceptions':0,'owner_lists':len(lists)}
    fixed={'manifest_sha256':input_pins['manifest'],'current_input_sha256':{k:v for k,v in input_pins.items() if k!='manifest'},'historical_download_receipt_sha256':CURRENT_DOWNLOAD_SHA256,'historical_coverage_sha256':CURRENT_COVERAGE_SHA256,'native_metadata_sha256':sha(native_raw),'availability_sha256':sha(availability_raw),'collector_source_sha256':CURRENT_RECORD_SOURCE_SHA256}
    pre_config=json.loads((HERE/'PRODUCTION_CONFIG_PIN.json').read_bytes())
    pre_config_bytes=bytes.fromhex(pre_config['pre_config_hex'])
    if sha(pre_config_bytes)!=pre_config.get('pre_config_sha256'): raise Refusal('production config source pin is internally inconsistent')
    return {'root':ROOT,'plan':plan,'contents':{},'lists':lists,'inputs':fixed,'cohort':cohort,'counts':counts,'archive_pins':archive_pins,'pre_config_sha':sha(pre_config_bytes),'root_state_pins':root_state,'fixture':False,'fault':'NONE','current_manual_tree_baseline':baseline_tree,'current_owner_state':owner_state}

def context(fixture=False,collect=False):
    h=helper(); v=volume(); src=source_pins()
    if fixture:
        doc=read_profile(); plan,contents=synthetic_inputs()
        lists={'synthetic':('var/lib/dpkg/info/synthetic.list',doc['baseline']['owner_lists']['synthetic']['sha256'])}
        ctx={'root':FIXTURE_ROOT,'plan':plan,'contents':contents,'lists':lists,'inputs':{'fixture_profile':fixture_input_digest(doc)},'cohort':{'synthetic':'1|all'},'counts':{'unique_plan_paths':len(plan)},'pre_config_sha':sha(FILTER+b'path-include /usr/share/doc/*\n'),'fixture':True,'fault':doc['fault'],'profile_doc':doc}
    else: ctx=production_inputs(h,v,collect)
    ctx.update(helper=h,volume=v,source=src)
    ctx['root_identity']=root_identity(ctx['root'])
    ctx['state']=protected_state(ctx['root'],ctx['lists'],h); validate_state_schema(ctx['state'])
    if fixture:
        baseline=ctx['profile_doc']['baseline']; validate_state_schema(baseline)
        for k in ('status','policy','trust','owner_lists'):
            if ctx['state'][k]!=baseline[k]: raise Refusal('fixture immutable drift: '+k)
    else:
        if ctx['state']['status']['sha256']!=h.STATUS_SHA256: raise Refusal('production status drift')
    ctx['missing']=match_tree(ctx['plan'],ctx['state']['manual_tree'],h,allowed_baseline=None if fixture else ctx.get('current_manual_tree_baseline'))
    fd=os.open(ctx['root'],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: config=h._read_rel(fd,CONFIG)
    finally: os.close(fd)
    if sha(config)==ctx['pre_config_sha'] and config.count(FILTER)==1:
        ctx['classification']='RUN_FIXED_HELPER'; ctx['post_config_sha']=sha(config.replace(FILTER,b'',1))
    elif FILTER not in config and not ctx['missing']:
        # Only exact reviewed postfilter bytes qualify, never arbitrary filter-free data.
        if fixture: expected=sha(b'path-include /usr/share/doc/*\n')
        else:
            pre_config=bytes.fromhex(json.loads((HERE/'PRODUCTION_CONFIG_PIN.json').read_text())['pre_config_hex'])
            if sha(pre_config)!=ctx['pre_config_sha']: raise Refusal('postfilter source config pin wrong')
            expected=sha(pre_config.replace(FILTER,b'',1))
        if sha(config)!=expected: raise Refusal('unknown postfilter config')
        match_tree(ctx['plan'],ctx['state']['manual_tree'],h,complete=True)
        ctx['classification']='ADJUDICATE_NO_HELPER'; ctx['post_config_sha']=expected
    else: raise Refusal('unknown/incomplete config/tree refuses')
    return ctx

def bindings(ctx):
    host_config,host_config_sha=host_binding_config()
    static={'source_sha256':ctx['source'],'input_sha256':ctx['inputs'],'plan_sha256':digest(ctx['plan']),'cohort_sha256':digest(ctx['cohort']),'root_path':str(ctx['root']),'profile':PROFILE if ctx['fixture'] else 'PRODUCTION','retry_rules':RETRY,'normalization_paths':FOUR,'host_binding':host_config['host_binding'],'production_config_sha256':host_config['production_config_sha256'],'host_binding_config_sha256':host_config_sha}
    live={'volume':ctx['volume'],'root_identity':ctx['root_identity'],'state_sha256':digest(ctx['state'])}
    return static,live

def observation(ctx,held_fd=None):
    return {'volume':volume(),'root_identity':root_identity(ctx['root'],held_fd),'source':source_pins(),'inputs':ctx['inputs'],'state':protected_state(ctx['root'],ctx['lists'],ctx['helper'])}

def verify_current(ctx,held_fd=None):
    obs=observation(ctx,held_fd)
    expected={'volume':ctx['volume'],'root_identity':ctx['root_identity'],'source':ctx['source'],'inputs':ctx['inputs'],'state':ctx['state']}
    # Rehash fixed immutable inputs, without repeating archive decompression.
    if ctx['fixture']:
        current={'fixture_profile':fixture_input_digest(read_profile())}
    else:
        manifest,docs,raw,pins=read_current_input_bundle()
        native_raw=stable_input_bytes(CURRENT_NATIVE_METADATA,CURRENT_NATIVE_METADATA_SHA256,CURRENT_NATIVE_METADATA_BYTES,2*1024*1024)
        availability_raw=stable_input_bytes(CURRENT_AVAILABILITY,CURRENT_AVAILABILITY_SHA256,CURRENT_AVAILABILITY_BYTES,2*1024*1024)
        current={'manifest_sha256':pins['manifest'],'current_input_sha256':{k:v for k,v in pins.items() if k!='manifest'},
            'historical_download_receipt_sha256':CURRENT_DOWNLOAD_SHA256,'historical_coverage_sha256':CURRENT_COVERAGE_SHA256,
            'native_metadata_sha256':sha(native_raw),'availability_sha256':sha(availability_raw),'collector_source_sha256':CURRENT_RECORD_SOURCE_SHA256}
        if current!=ctx['inputs']: raise Refusal('current input records/manifest changed after PRECHECK scan')
    if ctx['fixture'] and read_profile()!=ctx['profile_doc']: raise Refusal('fixture fault/token controls changed concurrently')
    if not ctx['fixture']:
        for item in ctx['archive_pins'].values():
            ctx['helper']._verify_archive_file(Path(item['path']),item['sha256'],item['bytes'])
    if current!=ctx['inputs'] or obs!=expected: raise Refusal('immediate live/root/source/input/state changed')
    return obs
