"""HZ045 selected native *synthetic disposable* profile migration, not live migration.

No defaults, credential discovery, extraction, merge, or application startup.
The marker is a workflow interlock, not a security boundary against hostile races.
"""
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import uuid

from li.conversations import ConversationStore
from li.projects import ProjectStore
from li.portable_bundle import (build_bundle, canonical_json, validate_bundle,
                                validate_attachment_relative_path, validate_destination_mapping)
from server.attachments import AttachmentStore, MAX_ATTACHMENT_BYTES


MARKER = '.hz045-disposable'
MARKER_TEXT = 'HZ045 synthetic fixture\n'
OMISSIONS = ['active project preference', 'attachment extraction/reservations',
             'image-only attachment slice; text/documents refused pending extraction contract',
             'business/preferences/account state not represented; HZ045 PARTIAL/G6 NOT ACCEPTED']
SCHEMA = {
    'conversations': 'id title created_at updated_at pinned archived_at active_branch_id project_id',
    'messages': 'id conversation_id role content model created_at',
    'switches': 'id conversation_id source target created_at',
    'checkpoints': 'id conversation_id summary_json start_message_id end_message_id source_hash created_at',
    'attachments': 'id conversation_id message_id original_name mime_type size_bytes sha256 relative_path kind extraction_status extracted_text reservation_id created_at',
    'projects': 'id root name created_at updated_at active',
    'project_details': 'project_id summary entrypoints config_notes source_hash current_hash updated_at',
    'refreshes': 'id project_id status truth complete created_at manifest_generation verified_current mode',
    'retrievals': 'id project_id source path content_hash line_start line_end excerpt status created_at manifest_generation verified_at verified_current',
    'changes': 'id project_id operation before_hash after_hash diff checkpoint_id created_at',
    'tests': 'id project_id label command status evidence created_at',
    'project_conversations': 'project_id conversation_id',
}
CONVERSATION_TABLES = ('conversations','messages','switches','checkpoints','attachments')
PROJECT_TABLES = ('projects','project_details','refreshes','retrievals','changes','tests','project_conversations')


@dataclass(frozen=True)
class FixtureProfile:
    root: Path
    conversations_db: Path
    projects_db: Path
    attachments_root: Path


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _json_write(path, value):
    with path.open('x', encoding='utf-8', newline='\n') as handle:
        handle.write(canonical_json(value))


def _safe(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('absolute non-traversing path required')
    for part in (path, *path.parents):
        if part.name.endswith((' ', '.')):
            raise ValueError('path alias refused')
        if part.is_symlink() or (part.exists() and getattr(part.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError('symlink/reparse path refused')
    return path.resolve()


def _profile(profile, existing):
    root = _safe(profile.root)
    if root == Path(root.anchor) or root == Path.home().resolve():
        raise ValueError('broad profile root refused')
    paths = [_safe(getattr(profile, name)) for name in ('conversations_db','projects_db','attachments_root')]
    if any(root not in value.parents for value in paths) or len(set(paths)) != 3:
        raise ValueError('profile paths must be distinct and contained')
    if any(paths[2] in value.parents for value in paths[:2]):
        raise ValueError('databases cannot be inside blob root')
    if existing:
        marker = _safe(root / MARKER)
        if not marker.is_file() or marker.read_text() != MARKER_TEXT:
            raise ValueError('disposable marker missing or invalid')
        if not all(value.is_file() for value in paths[:2]) or not paths[2].is_dir():
            raise ValueError('profile material missing')
    return root


def _schema(store, tables):
    conn = store._conn
    actual = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    if actual != set(tables):
        raise ValueError('unsupported native schema tables')
    for table in tables:
        rows = conn.execute(f'PRAGMA table_info({table})').fetchall()
        if {row['name'] for row in rows} != set(SCHEMA[table].split()):
            raise ValueError('unsupported native schema columns')
        if table in CONVERSATION_TABLES or table == 'projects':
            identity = next(row for row in rows if row['name'] == 'id')
            expected = 'INTEGER' if table in ('messages','switches','checkpoints') else 'TEXT'
            if identity['type'].upper() != expected or identity['pk'] != 1:
                raise ValueError('incompatible native ID schema')
    if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or conn.execute('PRAGMA foreign_key_check').fetchall():
        raise ValueError('invalid native database integrity')


def _collect(profile, project_ids, conversation_ids):
    _profile(profile, True)
    with ExitStack() as stack:
        cs = ConversationStore.open_portable_readonly(profile.conversations_db)
        stack.callback(cs.close)
        ps = ProjectStore.open_portable_readonly(profile.projects_db)
        stack.callback(ps.close)
        cs._conn.execute('BEGIN')
        ps._conn.execute('BEGIN')
        _schema(cs, CONVERSATION_TABLES)
        _schema(ps, PROJECT_TABLES)
        native_projects, unsupported = ps.export_portable_projects(project_ids)
        if unsupported:
            raise ValueError('unsupported populated history: ' + canonical_json(unsupported))
        try:
            records = cs.export_portable_records(conversation_ids)
        except KeyError as exc:
            raise ValueError('missing selected conversation') from exc
        expected = {(row['project_id'], row['id']) for row in records['conversations'] if row['project_id'] is not None}
        if any(pid not in project_ids for pid, _ in expected):
            raise ValueError('conversation references unselected project')
        # Selected conversation associations must agree in both databases. A
        # project may retain unrelated conversations, excluded by explicit selection.
        actual = {(row[0], row[1]) for row in ps._conn.execute('SELECT project_id,conversation_id FROM project_conversations') if row[1] in conversation_ids}
        if actual != expected:
            raise ValueError('contradictory project association')
        mappings = {}
        records['projects'] = []
        for row in native_projects:
            logical = 'project-' + _hash(row['id'].encode())
            mappings[logical] = row['root']
            records['projects'].append({key: row[key] for key in ('id','name','created_at','updated_at')} | {'logical_root_id': logical})
        # Native schema types are stricter than pure bundle's typed-ID allowance.
        for table, rows in records.items():
            expected_type = int if table in ('messages','switches','checkpoints') else str
            if any(type(row['id']) is not expected_type for row in rows):
                raise ValueError('native ID type mismatch')
        bundle = build_bundle(records)
    return bundle, mappings


def _payloads(bundle, root):
    root = _safe(root)
    contents = {}
    for row in bundle['data']['attachments']:
        if row['kind'] != 'image':
            raise ValueError('image-only attachment slice: non-image material refused')
        valid, error = validate_attachment_relative_path(row['relative_path'])
        if not valid:
            raise ValueError(error)
        if AttachmentStore._classify(row['original_name'], row['mime_type']) != row['kind']:
            raise ValueError('attachment kind/MIME mismatch')
        path = _safe(root / row['relative_path'])
        if root not in path.parents or not path.is_file() or path.stat().st_size > MAX_ATTACHMENT_BYTES:
            raise ValueError('attachment missing, escaping or oversized')
        if row['relative_path'] not in contents:
            contents[row['relative_path']] = path.read_bytes()
        data = contents[row['relative_path']]
        if len(data) != row['size_bytes'] or _hash(data) != row['sha256']:
            raise ValueError('attachment hash/size mismatch')
    return contents


def _copy_payloads(contents, root):
    for relative, data in contents.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as handle:
            handle.write(data)
        if _hash(target.read_bytes()) != _hash(data):
            raise ValueError('copied payload mismatch')


def _receipt(bundle, contents, state, mapping=None):
    value = dict(state=state, source_bundle_digest=bundle['manifest']['aggregate_digest'],
                 counts=bundle['manifest']['counts'], omissions=OMISSIONS,
                 schema_ids=['native-conversations-v1', 'native-projects-v1'],
                 blob_count=len(contents), blob_bytes=sum(map(len, contents.values())),
                 blob_digests={key: _hash(data) for key, data in contents.items()})
    if mapping is not None:
        value['mapping_digest'] = _hash(canonical_json(mapping).encode())
    return value


def export_selected(profile, project_ids, conversation_ids, bundle_dir):
    bundle, _ = _collect(profile, project_ids, conversation_ids)
    contents = _payloads(bundle, profile.attachments_root)
    folder = _safe(bundle_dir)
    if profile.root.resolve() == folder or profile.root.resolve() in folder.parents:
        raise ValueError('bundle cannot mutate source profile')
    folder.mkdir()  # exclusive; never reuse/overwrite a historical bundle
    (folder / MARKER).write_text(MARKER_TEXT)
    (folder / 'blobs').mkdir()
    _copy_payloads(contents, folder / 'blobs')
    _json_write(folder / 'bundle.json', bundle)
    receipt = _receipt(bundle, contents, 'COMPLETE')
    _json_write(folder / 'receipt.json', receipt)
    return receipt


def _checkpoint(stage):
    """Failure-injection seam; production does nothing."""


def _readback(destination, bundle, mapping, contents):
    # Inventory all native records, not just supplied selection, to refuse merging.
    with ExitStack() as stack:
        cs = ConversationStore.open_portable_readonly(destination.conversations_db)
        stack.callback(cs.close)
        ps = ProjectStore.open_portable_readonly(destination.projects_db)
        stack.callback(ps.close)
        for store, tables in ((cs, CONVERSATION_TABLES), (ps, PROJECT_TABLES)):
            _schema(store, tables)
        for table in CONVERSATION_TABLES:
            if cs._conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] != bundle['manifest']['counts'][table]:
                raise ValueError('REFUSED_CONFLICT extra/missing native records')
        if ps._conn.execute('SELECT count(*) FROM projects').fetchone()[0] != bundle['manifest']['counts']['projects']:
            raise ValueError('REFUSED_CONFLICT extra projects')
        associations = {(r['project_id'],r['id']) for r in bundle['data']['conversations'] if r['project_id'] is not None}
        if {tuple(row) for row in ps._conn.execute('SELECT project_id,conversation_id FROM project_conversations')} != associations:
            raise ValueError('REFUSED_CONFLICT extra associations')
    actual, actual_mapping = _collect(destination, [r['id'] for r in bundle['data']['projects']], [r['id'] for r in bundle['data']['conversations']])
    if canonical_json(actual) != canonical_json(bundle) or actual_mapping != mapping:
        raise ValueError('REFUSED_CONFLICT native records or roots differ')
    blobs = _payloads(actual, destination.attachments_root)
    files = {p.relative_to(destination.attachments_root).as_posix() for p in destination.attachments_root.rglob('*') if p.is_file()}
    if blobs != contents or files != set(contents):
        raise ValueError('REFUSED_CONFLICT blob material differs')
    return actual['manifest']['aggregate_digest']


def import_disposable(bundle_dir, destination, root_mapping, allowed_roots):
    folder = _safe(bundle_dir)
    if _safe(folder / MARKER).read_text() != MARKER_TEXT:
        raise ValueError('bundle fixture marker missing')
    bundle = json.loads(_safe(folder / 'bundle.json').read_text(encoding='utf-8'))
    result = validate_bundle(bundle)
    if not result.is_valid:
        raise ValueError('invalid bundle: ' + '; '.join(result.errors))
    contents = _payloads(bundle, folder / 'blobs')
    root = _profile(destination, destination.root.exists())
    if root == folder or folder in root.parents or root in folder.parents:
        raise ValueError('source bundle/destination overlap')
    required = {row['logical_root_id'] for row in bundle['data']['projects']}
    if set(root_mapping) != required:
        raise ValueError('exact root mapping required')
    mapping = {}
    for logical, target in root_mapping.items():
        valid, error = validate_destination_mapping(target, allowed_roots)
        if not valid:
            raise ValueError(error)
        resolved = _safe(target)
        if not resolved.is_dir() or not any(_safe(allowed) == resolved or _safe(allowed) in resolved.parents for allowed in allowed_roots):
            raise ValueError('mapped project root must exist within allowed roots')
        mapping[logical] = str(resolved)
    if len({os.path.normcase(value) for value in mapping.values()}) != len(mapping):
        raise ValueError('duplicate mapped project root')
    if root.exists():
        try:
            digest = _readback(destination, bundle, mapping, contents)
        except (ValueError, sqlite3.Error) as exc:
            raise ValueError('REFUSED_CONFLICT: ' + str(exc)) from exc
        return _receipt(bundle, contents, 'IDEMPOTENT_NOOP', mapping) | {'native_readback_digest': digest}
    stage = root.parent / ('.migration-' + uuid.uuid4().hex)
    stage.mkdir()
    (stage / MARKER).write_text(MARKER_TEXT)
    staged = FixtureProfile(stage, stage / destination.conversations_db.relative_to(root),
                            stage / destination.projects_db.relative_to(root),
                            stage / destination.attachments_root.relative_to(root))
    try:
        staged.attachments_root.mkdir(parents=True)
        with ExitStack() as stack:
            ps = ProjectStore(staged.projects_db)
            stack.callback(ps.close)
            native_projects = [dict(row, root=mapping[row['logical_root_id']]) for row in bundle['data']['projects']]
            associations = [(r['project_id'], r['id']) for r in bundle['data']['conversations'] if r['project_id'] is not None]
            ps.import_portable_projects(native_projects, associations)
            _checkpoint('projects_written')
            cs = ConversationStore(staged.conversations_db)
            stack.callback(cs.close)
            cs.import_portable_records(bundle['data'])
            _checkpoint('conversations_written')
        _copy_payloads(contents, staged.attachments_root)
        _checkpoint('blobs_written')
        digest = _readback(staged, bundle, mapping, contents)
        receipt = _receipt(bundle, contents, 'COMPLETE', mapping) | {'native_readback_digest': digest}
        _json_write(stage / 'migration_receipt.json', receipt)
        _checkpoint('before_publish')
        if root.exists():
            raise ValueError('REFUSED_CONFLICT destination appeared')
        os.rename(stage, root)
        return receipt
    except Exception as exc:
        _json_write(stage / 'failure.json', {'state': 'QUARANTINED', 'error': type(exc).__name__, 'detail': str(exc)})
        raise
