"""Offline selected native-v2 and inert work-history publication.

Only disposable fixtures are supported. A verified inner native receipt never
constitutes combined completion. No source WorkStore constructor/recovery runs.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid

from li.portable_bundle_v2 import digest, validate_bundle_v2
from li.portable_migration import FixtureProfile, _safe
from li.portable_migration_v2 import import_disposable_v2, _payloads
from li.work_archive import WorkArchive
from li.work_archive_migration import export_work_archive, FROZEN_23_TABLES


MANIFEST = 'combined_manifest.json'
RECEIPT = 'combined_receipt.json'


def _checkpoint(phase):
    """Fault injection point; never executes an application action."""


def _hash(path):
    value=hashlib.sha256()
    with _safe(Path(path)).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): value.update(block)
    return value.hexdigest()


def _write(path,value):
    with path.open('x',encoding='utf-8',newline='\n') as stream:
        json.dump(value,stream,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def _files(root):
    result={}
    for path in root.rglob('*'):
        _safe(path)
        if path.is_file():
            relative=path.relative_to(root).as_posix()
            if relative not in (MANIFEST,RECEIPT): result[relative]=_hash(path)
        if len(result)>10000: raise ValueError('combined profile file bound exceeded')
    return result


def _native(root):
    root=root/'native'
    return FixtureProfile(root,root/'conversations.db',root/'projects.db',root/'attachments')


def _empty_active(path):
    if not path.is_file(): raise ValueError('empty active WorkStore missing')
    for suffix in ('-wal','-journal'):
        journal=Path(str(path)+suffix)
        if journal.exists() and journal.stat().st_size: raise ValueError('active store not quiescent')
    db=sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)
    try:
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if tables!=set(FROZEN_23_TABLES)|{'work_schema_versions'}: raise ValueError('active store schema differs')
        versions=db.execute('SELECT component,version FROM work_schema_versions').fetchall()
        if versions!=[('hz015',1)]: raise ValueError('active store version differs')
        for table in FROZEN_23_TABLES:
            if db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]:
                raise ValueError('active work authority is not empty: '+table)
    finally: db.close()


def _archive(path):
    reader=WorkArchive(path)
    try:
        bundle=reader.bundle()
        return {'digest':bundle['digest'],'counts':{k:len(v) for k,v in bundle['records'].items()}}
    finally: reader.close()


def _verify(root,signature,folder,root_mapping,allowed_roots):
    if not (root/MANIFEST).is_file() or not (root/RECEIPT).is_file():
        raise ValueError('existing target is not a combined profile')
    manifest=json.loads(_safe(root/MANIFEST).read_text(encoding='utf-8'))
    if set(manifest)!={'combined_profile_version','inputs','native','archive','files','execution_admitted','target_verified','digest'}:
        raise ValueError('combined manifest fields differ')
    claimed=manifest.pop('digest')
    if digest(manifest)!=claimed or manifest['combined_profile_version']!=1:
        raise ValueError('combined manifest digest/version mismatch')
    if manifest['inputs']!=signature or manifest['execution_admitted'] is not False or manifest['target_verified'] is not False:
        raise ValueError('combined inputs/authority differ')
    if manifest['files']!=_files(root): raise ValueError('combined material hashes differ')
    profile=_native(root)
    native=import_disposable_v2(folder,profile,root_mapping,allowed_roots,profile.root/'client_settings.json')
    if native['state']!='IDEMPOTENT_NOOP' or native['original_bundle_digest']!=signature['native_digest']:
        raise ValueError('native readback differs')
    for key in ('original_bundle_digest','materialized_native_digest','reconstructed_source_digest'):
        if native[key]!=manifest['native'][key]: raise ValueError('native digest differs: '+key)
    if _archive(root/'work_archive.db')!=manifest['archive']: raise ValueError('work archive readback differs')
    _empty_active(root/'work.db')
    receipt=json.loads(_safe(root/RECEIPT).read_text(encoding='utf-8'))
    expected=_receipt(claimed,manifest)
    if receipt!=expected: raise ValueError('combined receipt differs')
    # The native readback must itself be side-effect free.
    if manifest['files']!=_files(root): raise ValueError('combined readback mutated material')
    return receipt


def _receipt(manifest_digest,manifest):
    return {'state':'COMPLETE','combined_manifest_digest':manifest_digest,
            'native_digest':manifest['inputs']['native_digest'],
            'archive_digest':manifest['archive']['digest'],'counts':manifest['archive']['counts'],
            'execution_admitted':False,'target_verified':False,
            'scope':'selected disposable native and inert business history; G6/G7/G8 NOT_ACCEPTED'}


def export_combined(*,selected_goals,work_src,native_v2_bundle_dir,destination,
                    evidence_root,logical_roots,root_mapping,allowed_roots):
    """Materialize and verify a fresh profile, then publish with one outer rename.

    logical_roots maps portable IDs to explicit source roots. root_mapping maps
    those IDs to existing destination project roots for native-v2 materialization.
    Original source roots are never written to the portable combined manifest.
    """
    if not selected_goals or any(not isinstance(x,str) or not x for x in selected_goals) or len(set(selected_goals))!=len(selected_goals):
        raise ValueError('explicit unique selected goals required')
    source=_safe(Path(work_src));folder=_safe(Path(native_v2_bundle_dir));dest=_safe(Path(destination))
    evidence=_safe(Path(evidence_root))
    if not source.is_file() or not evidence.is_dir(): raise ValueError('explicit source/evidence required')
    for origin in (source,folder,evidence):
        if dest==origin or dest in origin.parents or origin in dest.parents:
            raise ValueError('combined destination overlaps input')
    native_bundle=json.loads(_safe(folder/'bundle.json').read_text(encoding='utf-8'))
    validate_bundle_v2(native_bundle)
    payloads=_payloads(native_bundle,folder/'blobs')
    core=native_bundle['data']['core']['data']
    required={r['logical_root_id'] for r in core['projects']}
    if set(logical_roots)!=required or set(root_mapping)!=required: raise ValueError('exact selected root maps required')
    source_hash=_hash(source)
    signature={'source_sha256':source_hash,'selected_goals':sorted(selected_goals),
               'native_digest':native_bundle['digest'],'payload_digests':{k:hashlib.sha256(v).hexdigest() for k,v in payloads.items()},
               'source_mapping_digest':digest(logical_roots),'target_mapping_digest':digest(root_mapping)}
    if dest.exists():
        result=_verify(dest,signature,folder,root_mapping,allowed_roots)
        if _hash(source)!=source_hash: raise ValueError('source changed during repeat')
        return dict(result,state='IDEMPOTENT_NOOP')
    dest.parent.mkdir(parents=True,exist_ok=True)
    stage=dest.parent/('.combined-'+uuid.uuid4().hex);stage.mkdir(mode=0o700)
    try:
        profile=_native(stage)
        native=import_disposable_v2(folder,profile,root_mapping,allowed_roots,profile.root/'client_settings.json')
        if native['state']!='COMPLETE': raise ValueError('native materialization incomplete')
        _checkpoint('native_written')
        archive_receipt=export_work_archive(source,selected_goals,stage/'work_archive.db',evidence_root=evidence,
            logical_roots=logical_roots,selected_project_ids={r['id'] for r in core['projects']},
            selected_conversation_ids={r['id'] for r in core['conversations']})
        if archive_receipt['state']!='COMPLETE': raise ValueError('work archive incomplete')
        _checkpoint('archive_written')
        archive=_archive(stage/'work_archive.db')
        _checkpoint('evidence_verified')
        # Only the fresh destination gets an active schema. Source is read-only.
        import li.capabilities  # native bootstrap; WorkStore-first has a preexisting import cycle
        from li.work_store import WorkStore
        WorkStore(stage/'work.db')
        _empty_active(stage/'work.db')
        manifest={'combined_profile_version':1,'inputs':signature,
            'native':{key:native[key] for key in ('original_bundle_digest','materialized_native_digest','reconstructed_source_digest')},
            'archive':archive,'files':_files(stage),'execution_admitted':False,'target_verified':False}
        manifest['digest']=digest(manifest)
        _write(stage/MANIFEST,manifest);_write(stage/RECEIPT,_receipt(manifest['digest'],manifest))
        result=_verify(stage,signature,folder,root_mapping,allowed_roots)
        if _hash(source)!=source_hash: raise ValueError('work source changed during export')
        # Recheck native source bytes after building the complete profile.
        if json.loads((folder/'bundle.json').read_text(encoding='utf-8'))!=native_bundle or _payloads(native_bundle,folder/'blobs')!=payloads:
            raise ValueError('native source changed during export')
        _checkpoint('before_publish')
        if dest.exists(): raise ValueError('destination appeared before publication')
        os.rename(stage,dest)
        return result
    except Exception as exc:
        if stage.exists(): _write(stage/'failure.json',{'state':'QUARANTINED','error':str(exc)})
        raise
