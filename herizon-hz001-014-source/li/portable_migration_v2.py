"""Offline full-native selected fixture migration. No live execution authority."""
import copy
import json
import os
from pathlib import Path
import uuid
from contextlib import ExitStack
from li.conversations import ConversationStore
from li.projects import ProjectStore
from server.settings import SettingsStore
from server.attachments import AttachmentStore, MAX_ATTACHMENT_BYTES
from li.portable_bundle import build_bundle, canonical_json, validate_attachment_relative_path, validate_destination_mapping
from li.portable_bundle_v2 import build_bundle_v2, validate_bundle_v2, digest
from li.portable_migration import (FixtureProfile, _safe, _profile, _schema, _copy_payloads,
    _json_write, _hash, CONVERSATION_TABLES, PROJECT_TABLES, MARKER, MARKER_TEXT)

HISTORY=('project_details','refreshes','retrievals','changes','tests')


def _settings_path(profile,path):
    value=_safe(path)
    if profile.root.resolve() not in value.parents or value in (profile.conversations_db,profile.projects_db) or profile.attachments_root.resolve() in value.parents:
        raise ValueError('settings path must be distinct and profile-contained')
    return value


def _collect(profile,pids,cids,settings_path):
    _profile(profile,True)
    settings_path=_settings_path(profile,settings_path)
    with ExitStack() as stack:
        cs=ConversationStore.open_portable_readonly(profile.conversations_db); stack.callback(cs.close)
        ps=ProjectStore.open_portable_readonly(profile.projects_db); stack.callback(ps.close)
        _schema(cs,CONVERSATION_TABLES); _schema(ps,PROJECT_TABLES)
        records,extraction=cs.export_portable_records_v2(cids)
        projects,histories=ps.export_portable_projects_v2(pids)
        expected={(r['project_id'],r['id']) for r in records['conversations'] if r['project_id'] is not None}
        actual={tuple(r) for r in ps._conn.execute('SELECT project_id,conversation_id FROM project_conversations') if r[1] in cids}
        if actual!=expected or any(pid not in pids for pid,cid in expected): raise ValueError('contradictory/unselected project associations')
        active=[r[0] for r in ps._conn.execute('SELECT id FROM projects WHERE active=1')]
        if len(active)>1 or (active and active[0] not in pids): raise ValueError('unselected active project: explicit selection expansion required')
        mapping={}; by_id={}; records['projects']=[]
        for row in projects:
            logical='project-'+_hash(row['id'].encode())
            mapping[logical]=row['root']; by_id[row['id']]=logical
            records['projects'].append({k:row[k] for k in ('id','name','created_at','updated_at')}|{'logical_root_id':logical})
        for row in histories['retrievals']:
            path=row.pop('path')
            ref=None
            if path is not None:
                logical=by_id[row['project_id']]; base=Path(mapping[logical])
                candidate=Path(path)
                if candidate.is_absolute():
                    try: relative=candidate.relative_to(base).as_posix()
                    except ValueError as exc: raise ValueError('historical path needs explicit selected root mapping') from exc
                    form='absolute'
                else: relative=candidate.as_posix(); form='relative'
                ref=dict(logical_root_id=logical,relative_path=relative,source_form=form)
            row['path_ref']=ref
        bundle=build_bundle_v2(dict(core=build_bundle(records),**histories,
            attachment_extraction=extraction,project_preferences={'active_project_id':active[0] if active else None},
            settings=SettingsStore(settings_path,retrieval_root=profile.root).export_portable_v2()))
    return bundle,mapping


def _payloads(bundle,root):
    contents={}; root=_safe(root)
    for row in bundle['data']['core']['data']['attachments']:
        if not validate_attachment_relative_path(row['relative_path'])[0]: raise ValueError('invalid blob path')
        if AttachmentStore._classify(row['original_name'],row['mime_type'])!=row['kind']: raise ValueError('kind/MIME mismatch')
        path=_safe(root/row['relative_path'])
        if root not in path.parents or not path.is_file() or path.stat().st_size>MAX_ATTACHMENT_BYTES: raise ValueError('missing/escaping blob')
        if row['relative_path'] not in contents:
            contents[row['relative_path']]=path.read_bytes()
        data=contents[row['relative_path']]
        if len(data)!=row['size_bytes'] or _hash(data)!=row['sha256']: raise ValueError('blob size/hash mismatch')
    return contents


def export_selected_v2(profile,project_ids,conversation_ids,settings_path,bundle_dir):
    bundle,_=_collect(profile,project_ids,conversation_ids,settings_path)
    payloads=_payloads(bundle,profile.attachments_root)
    folder=_safe(bundle_dir)
    if folder==profile.root.resolve() or profile.root.resolve() in folder.parents: raise ValueError('bundle overlaps source')
    folder.mkdir(); (folder/MARKER).write_text(MARKER_TEXT); (folder/'blobs').mkdir()
    _copy_payloads(payloads,folder/'blobs'); _json_write(folder/'bundle.json',bundle)
    receipt={'state':'COMPLETE','original_bundle_digest':bundle['digest'],'scope':'selected native v2; business/G6 open'}
    _json_write(folder/'receipt.json',receipt)
    return receipt


def _ledger(bundle):
    return [{'category':category,'id':row['id'],'field':'verified_current','source_value':row['verified_current'],'target_value':0,'reason':'historical evidence is not target verification'}
            for category in ('refreshes','retrievals') for row in bundle['data'][category]]


def _checkpoint(stage):
    """Test injection only; no runtime action."""


def _readback(profile,bundle,mapping,payloads,settings_path):
    core=bundle['data']['core']['data']
    actual,actual_mapping=_collect(profile,[r['id'] for r in core['projects']],[r['id'] for r in core['conversations']],settings_path)
    materialized_digest=actual['digest']
    ledger=json.loads(_safe(profile.root/'migration_ledger_v2.json').read_text(encoding='utf-8'))
    if ledger!=_ledger(bundle): raise ValueError('REFUSED_CONFLICT ledger differs')
    original=copy.deepcopy(actual['data'])
    for transform in ledger:
        row=next(r for r in original[transform['category']] if r['id']==transform['id'])
        if row[transform['field']]!=transform['target_value']: raise ValueError('REFUSED_CONFLICT target currentness')
        row[transform['field']]=transform['source_value']
    reconstructed=build_bundle_v2(original)
    if reconstructed!=bundle or actual_mapping!=mapping: raise ValueError('REFUSED_CONFLICT native v2 fidelity')
    with ExitStack() as stack:
        cs=ConversationStore.open_portable_readonly(profile.conversations_db); stack.callback(cs.close)
        ps=ProjectStore.open_portable_readonly(profile.projects_db); stack.callback(ps.close)
        for table in CONVERSATION_TABLES:
            if cs._conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]!=len(core[table]): raise ValueError('REFUSED_CONFLICT extra native records')
        for table in ('projects',*HISTORY):
            count=len(core['projects']) if table=='projects' else len(bundle['data'][table])
            if ps._conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]!=count: raise ValueError('REFUSED_CONFLICT extra history')
        expected={(r['project_id'],r['id']) for r in core['conversations'] if r['project_id'] is not None}
        if {tuple(r) for r in ps._conn.execute('SELECT project_id,conversation_id FROM project_conversations')}!=expected: raise ValueError('REFUSED_CONFLICT associations')
    if _payloads(actual,profile.attachments_root)!=payloads: raise ValueError('REFUSED_CONFLICT payload')
    files={p.relative_to(profile.attachments_root).as_posix() for p in profile.attachments_root.rglob('*') if p.is_file()}
    if files!=set(payloads): raise ValueError('REFUSED_CONFLICT extra blobs')
    return materialized_digest,reconstructed['digest']


def import_disposable_v2(bundle_dir,destination,root_mapping,allowed_roots,settings_path):
    folder=_safe(bundle_dir)
    if _safe(folder/MARKER).read_text()!=MARKER_TEXT: raise ValueError('missing fixture marker')
    bundle=json.loads(_safe(folder/'bundle.json').read_text(encoding='utf-8')); validate_bundle_v2(bundle)
    payloads=_payloads(bundle,folder/'blobs')
    root=_profile(destination,destination.root.exists()); settings_path=_settings_path(destination,settings_path)
    if root==folder or root in folder.parents or folder in root.parents: raise ValueError('bundle/destination overlap')
    core=bundle['data']['core']['data']; required={r['logical_root_id'] for r in core['projects']}
    if set(root_mapping)!=required: raise ValueError('exact mappings required')
    mapping={}
    for key,value in root_mapping.items():
        if not validate_destination_mapping(value,allowed_roots)[0]: raise ValueError('unsafe root mapping')
        target=_safe(value)
        if not target.is_dir() or not any(target==_safe(r) or _safe(r) in target.parents for r in allowed_roots): raise ValueError('mapped root unavailable')
        mapping[key]=str(target)
    if len({os.path.normcase(p) for p in mapping.values()})!=len(mapping): raise ValueError('duplicate roots')
    def receipt(state,materialized,reconstructed):
        return dict(state=state,original_bundle_digest=bundle['digest'],materialized_native_digest=materialized,
            reconstructed_source_digest=reconstructed,ledger_digest=digest(_ledger(bundle)),mapping_digest=digest(mapping),
            counts={k:len(v) for k,v in bundle['data'].items() if isinstance(v,list)},
            core_counts=bundle['data']['core']['manifest']['counts'],settings_digest=digest(bundle['data']['settings']),
            blob_digests={k:_hash(v) for k,v in payloads.items()},scope='native selected full-state; business and G6 remain open',route_availability='NOT_CHECKED')
    if root.exists():
        materialized,reconstructed=_readback(destination,bundle,mapping,payloads,settings_path)
        return receipt('IDEMPOTENT_NOOP',materialized,reconstructed)
    stage=root.parent/('.migration-'+uuid.uuid4().hex); stage.mkdir(); (stage/MARKER).write_text(MARKER_TEXT)
    staged=FixtureProfile(stage,stage/destination.conversations_db.relative_to(root),stage/destination.projects_db.relative_to(root),stage/destination.attachments_root.relative_to(root))
    staged_settings=stage/settings_path.relative_to(root)
    try:
        staged.attachments_root.mkdir(parents=True)
        histories={key:copy.deepcopy(bundle['data'][key]) for key in HISTORY}
        for category in ('refreshes','retrievals'):
            for row in histories[category]: row['verified_current']=0
        for row in histories['retrievals']:
            ref=row.pop('path_ref'); row['path']=None if ref is None else (str(Path(mapping[ref['logical_root_id']])/ref['relative_path']) if ref['source_form']=='absolute' else ref['relative_path'])
        with ExitStack() as stack:
            ps=ProjectStore(staged.projects_db); stack.callback(ps.close)
            ps.import_portable_projects_v2([dict(r,root=mapping[r['logical_root_id']]) for r in core['projects']],[(r['project_id'],r['id']) for r in core['conversations'] if r['project_id'] is not None],histories,bundle['data']['project_preferences']['active_project_id'])
            _checkpoint('projects_written')
            cs=ConversationStore(staged.conversations_db); stack.callback(cs.close)
            cs.import_portable_records_v2(core,bundle['data']['attachment_extraction']); _checkpoint('conversations_written')
        SettingsStore(staged_settings,retrieval_root=stage).import_portable_v2(bundle['data']['settings']); _checkpoint('settings_written')
        _copy_payloads(payloads,staged.attachments_root); _checkpoint('blobs_written')
        _json_write(stage/'migration_ledger_v2.json',_ledger(bundle))
        materialized,reconstructed=_readback(staged,bundle,mapping,payloads,staged_settings)
        result=receipt('COMPLETE',materialized,reconstructed); _json_write(stage/'migration_receipt_v2.json',result)
        _checkpoint('before_publish')
        if root.exists(): raise ValueError('REFUSED_CONFLICT target appeared')
        os.rename(stage,root)
        return result
    except Exception as exc:
        _json_write(stage/'failure.json',{'state':'QUARANTINED','error':str(exc)})
        raise
