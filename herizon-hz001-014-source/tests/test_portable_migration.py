import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

from li.conversations import ConversationStore
from li.projects import ProjectStore
from server.attachments import AttachmentStore
from li.portable_migration import FixtureProfile, export_selected, import_disposable


@contextmanager
def writable(path):
    conn = sqlite3.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def profile(root):
    return FixtureProfile(root, root / 'conversations.db', root / 'projects.db', root / 'attachments')


@pytest.fixture
def native(tmp_path):
    src = profile(tmp_path / 'source')
    src.root.mkdir()
    (src.root / '.hz045-disposable').write_text('HZ045 synthetic fixture\n')
    projects = ProjectStore(src.projects_db)
    conversations = ConversationStore(src.conversations_db)
    roots = [tmp_path / 'p1', tmp_path / 'p2', tmp_path / 'mapped']
    for root in roots:
        root.mkdir()
    p1, p2 = [projects.add_project(root, root.name) for root in roots[:2]]
    c1, c2 = [conversations.create(name) for name in ('selected', 'unrelated')]
    conversations.associate_project(c1.id, p1.id)
    conversations.associate_project(c2.id, p2.id)
    with projects._conn:
        projects._conn.executemany('INSERT INTO project_conversations VALUES (?,?)', [(p1.id, c1.id), (p2.id, c2.id)])
    m1 = conversations.append_message(c1.id, 'user', r'Keep quoted E:\\user\\text unchanged', None)
    m2 = conversations.append_message(c1.id, 'assistant', 'fixture answer', 'fixture-model')
    conversations.record_switch(c1.id, 'model-a', 'model-b')
    conversations.checkpoint(c1.id, {'summary': 'fixture'}, m1.id, m2.id, 'fixture-hash')
    attachments = AttachmentStore(src.attachments_root, conversations)
    blob = attachments.create_draft(c1.id, name='fixture.png', mime_type='image/png', data=b'synthetic image fixture bytes')
    attachments.attach_to_message(blob.id, m1.id)
    conversations.close()
    projects.close()
    return src, p1.id, c1.id, blob, roots[2]


def exported(native, tmp_path):
    src, pid, cid, blob, mapped = native
    folder = tmp_path / 'bundle'
    receipt = export_selected(src, [pid], [cid], folder)
    bundle = json.loads((folder / 'bundle.json').read_text())
    mapping = {bundle['data']['projects'][0]['logical_root_id']: str(mapped)}
    return folder, receipt, bundle, mapping


def test_export_roundtrip_native_ids_bytes_and_idempotence(native, tmp_path):
    folder, receipt, bundle, mapping = exported(native, tmp_path)
    assert receipt['state'] == 'COMPLETE'
    assert bundle['manifest']['counts'] == dict(projects=1, conversations=1, messages=2, switches=1, checkpoints=1, attachments=1)
    assert type(bundle['data']['messages'][0]['id']) is int
    assert native[0].root.as_posix() not in (folder / 'bundle.json').read_text()
    destination = profile(tmp_path / 'destination')
    result = import_disposable(folder, destination, mapping, [str(native[4])])
    assert result['state'] == 'COMPLETE'
    assert result['source_bundle_digest'] == result['native_readback_digest']
    store = ConversationStore(destination.conversations_db)
    assert store.export(native[2])['messages'] == bundle['data']['messages']
    assert AttachmentStore(destination.attachments_root, store).resolve_relative(native[3].relative_path).read_bytes() == b'synthetic image fixture bytes'
    assert store._conn.execute('SELECT extraction_status, extracted_text, reservation_id FROM attachments').fetchone()[:] == ('not_applicable', None, None)
    store.close()
    before = {p.relative_to(destination.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in destination.root.rglob('*') if p.is_file()}
    assert import_disposable(folder, destination, mapping, [str(native[4])])['state'] == 'IDEMPOTENT_NOOP'
    after = {p.relative_to(destination.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in destination.root.rglob('*') if p.is_file()}
    assert before == after
    store = ConversationStore(destination.conversations_db)
    assert store.append_message(native[2], 'user', 'next', None).id > max(m['id'] for m in bundle['data']['messages'])
    store.close()
    with pytest.raises(ValueError, match='CONFLICT'):
        import_disposable(folder, destination, mapping, [str(native[4])])


@pytest.mark.parametrize('damage', ['missing_blob', 'wrong_blob', 'populated_details', 'association', 'unknown_schema', 'missing_selection'])
def test_export_refuses_loss(native, tmp_path, damage):
    src, pid, cid, blob, _ = native
    if damage == 'missing_blob':
        (src.attachments_root / blob.relative_path).unlink()
    elif damage == 'wrong_blob':
        (src.attachments_root / blob.relative_path).write_bytes(b'wrong')
    elif damage in ('populated_details', 'association'):
        with writable(src.projects_db) as conn:
            if damage == 'populated_details':
                conn.execute("INSERT OR REPLACE INTO project_details(project_id,summary,updated_at) VALUES (?,'important','2026-01-01T00:00:00Z')", (pid,))
            else:
                conn.execute('DELETE FROM project_conversations WHERE conversation_id=?', (cid,))
    elif damage == 'unknown_schema':
        with writable(src.conversations_db) as conn:
            conn.execute('ALTER TABLE messages ADD COLUMN unhandled TEXT')
    else:
        cid = 'missing'
    with pytest.raises(ValueError):
        export_selected(src, [pid], [cid], tmp_path / 'bad_bundle')


@pytest.mark.parametrize('point', ['projects_written', 'conversations_written', 'blobs_written', 'before_publish'])
def test_failure_never_publishes(native, tmp_path, monkeypatch, point):
    from li import portable_migration as migration
    folder, _, _, mapping = exported(native, tmp_path)
    destination = profile(tmp_path / 'destination')
    before = {p.relative_to(native[0].root).as_posix(): p.read_bytes() for p in native[0].root.rglob('*') if p.is_file()}
    def fail(stage):
        if stage == point:
            raise RuntimeError('injected')
    monkeypatch.setattr(migration, '_checkpoint', fail)
    with pytest.raises(RuntimeError, match='injected'):
        import_disposable(folder, destination, mapping, [str(native[4])])
    assert not destination.root.exists()
    quarantines = list(tmp_path.glob('.migration-*/failure.json'))
    assert len(quarantines) == 1
    assert before == {p.relative_to(native[0].root).as_posix(): p.read_bytes() for p in native[0].root.rglob('*') if p.is_file()}


def test_missing_mapping_and_marker_refused(native, tmp_path):
    folder, _, _, _ = exported(native, tmp_path)
    with pytest.raises(ValueError):
        import_disposable(folder, profile(tmp_path / 'destination'), {}, [str(native[4])])
    (native[0].root / '.hz045-disposable').unlink()
    with pytest.raises(ValueError, match='marker'):
        export_selected(native[0], [native[1]], [native[2]], tmp_path / 'again')


def test_nonquiescent_wal_refused(native, tmp_path):
    src, pid, cid, _, _ = native
    store = ConversationStore(src.conversations_db)
    try:
        store.append_message(cid, 'user', 'committed but still WAL', None)
        assert Path(str(src.conversations_db) + '-wal').stat().st_size > 0
        with pytest.raises(ValueError, match='WAL'):
            export_selected(src, [pid], [cid], tmp_path / 'wal_bundle')
    finally:
        store.close()


@pytest.mark.parametrize('field,value', [
    ('relative_path', '../escape'), ('relative_path', 'C:/escape'),
    ('relative_path', '//server'), ('relative_path', 'blobs/file '),
    ('relative_path', 'blobs/file.'), ('original_name', '.env'),
    ('original_name', 'run.exe'), ('kind', 'text'), ('size_bytes', 999),
])
def test_actual_attachment_export_negatives(native, tmp_path, field, value):
    src, pid, cid, blob, _ = native
    assert field in ('relative_path', 'original_name', 'kind', 'size_bytes')
    with writable(src.conversations_db) as conn:
        conn.execute(f'UPDATE attachments SET {field}=? WHERE id=?', (value, blob.id))
    with pytest.raises(ValueError):
        export_selected(src, [pid], [cid], tmp_path / 'refused')


def test_unselected_project_and_cross_conversation_attachment(native, tmp_path):
    src, pid, cid, blob, _ = native
    with pytest.raises(ValueError, match='unselected'):
        export_selected(src, [], [cid], tmp_path / 'unselected')
    store = ConversationStore(src.conversations_db)
    other = next(row[0] for row in store._conn.execute('SELECT id FROM conversations') if row[0] != cid)
    message = store.append_message(other, 'user', 'other', None)
    with store._conn:
        store._conn.execute('UPDATE attachments SET message_id=? WHERE id=?', (message.id, blob.id))
    store.close()
    with pytest.raises(ValueError):
        export_selected(src, [pid], [cid], tmp_path / 'cross')


def test_source_logical_and_byte_snapshot_unchanged(native, tmp_path):
    src = native[0]
    def snapshot():
        return {p.relative_to(src.root).as_posix(): p.read_bytes() for p in src.root.rglob('*') if p.is_file()}
    before = snapshot()
    exported(native, tmp_path)
    assert snapshot() == before


def test_native_timestamp_types_and_checkpoint_readback(native, tmp_path):
    folder, _, bundle, mapping = exported(native, tmp_path)
    dst = profile(tmp_path / 'destination')
    import_disposable(folder, dst, mapping, [str(native[4])])
    store = ConversationStore.open_portable_readonly(dst.conversations_db)
    try:
        rows = store.export_portable_records([native[2]])
        for category in ('messages', 'switches', 'checkpoints', 'conversations', 'attachments'):
            assert rows[category] == bundle['data'][category]
            assert all(type(row['created_at']) is str for row in rows[category])
    finally:
        store.close()


def test_mapped_root_unique_alias_refused(native, tmp_path):
    src, pid, cid, _, mapped = native
    with writable(src.projects_db) as conn:
        projects = [row[0] for row in conn.execute('SELECT id FROM projects')]
    folder = tmp_path / 'bundle'
    export_selected(src, projects, [cid], folder)
    bundle = json.loads((folder / 'bundle.json').read_text())
    mapping = {row['logical_root_id']: str(mapped) for row in bundle['data']['projects']}
    with pytest.raises(ValueError, match='duplicate'):
        import_disposable(folder, profile(tmp_path / 'destination'), mapping, [str(mapped)])


@pytest.mark.parametrize('table', ['refreshes', 'retrievals', 'changes', 'tests'])
def test_populated_history_refuses(native, tmp_path, table):
    src, pid, cid, _, _ = native
    statements = {
        'refreshes': "INSERT INTO refreshes(project_id,status,truth,complete,created_at) VALUES (?,'complete','CONFIRMED',1,'2026-01-01T00:00:00Z')",
        'retrievals': "INSERT INTO retrievals(project_id,source,status,created_at) VALUES (?,'fixture','NOT_CHECKED','2026-01-01T00:00:00Z')",
        'changes': "INSERT INTO changes(project_id,operation,created_at) VALUES (?,'fixture','2026-01-01T00:00:00Z')",
        'tests': "INSERT INTO tests(project_id,label,command,status,evidence,created_at) VALUES (?,'fixture','none','PASS','synthetic','2026-01-01T00:00:00Z')",
    }
    with writable(src.projects_db) as conn:
        conn.execute(statements[table], (pid,))
    with pytest.raises(ValueError, match='unsupported populated history'):
        export_selected(src, [pid], [cid], tmp_path / 'refused')


def test_numeric_string_and_integer_ids_are_distinct_native_values(native, tmp_path):
    src, pid, cid, blob, mapped = native
    with writable(src.conversations_db) as conn:
        message_ids = [row[0] for row in conn.execute('SELECT id FROM messages WHERE conversation_id=? ORDER BY id', (cid,))]
        conn.execute("UPDATE conversations SET id='123' WHERE id=?", (cid,))
        for table in ('messages', 'switches', 'checkpoints', 'attachments'):
            conn.execute(f"UPDATE {table} SET conversation_id='123' WHERE conversation_id=?", (cid,))
        for old, new in zip(message_ids, (123, 124)):
            conn.execute('UPDATE messages SET id=? WHERE id=?', (new, old))
            conn.execute('UPDATE checkpoints SET start_message_id=? WHERE start_message_id=?', (new, old))
            conn.execute('UPDATE checkpoints SET end_message_id=? WHERE end_message_id=?', (new, old))
            conn.execute('UPDATE attachments SET message_id=? WHERE message_id=?', (new, old))
    with writable(src.projects_db) as conn:
        conn.execute("UPDATE project_conversations SET conversation_id='123' WHERE conversation_id=?", (cid,))
    selected = (src, pid, '123', blob, mapped)
    folder, _, bundle, mapping = exported(selected, tmp_path)
    dst = profile(tmp_path / 'destination')
    import_disposable(folder, dst, mapping, [str(mapped)])
    store = ConversationStore(dst.conversations_db)
    try:
        assert store.export('123')['conversation']['id'] == '123'
        assert [row.id for row in store.messages('123')] == [123, 124]
        assert store.append_message('123', 'user', 'next', None).id == 125
    finally:
        store.close()


def test_actual_symlink_profile_refused(native, tmp_path):
    alias = tmp_path / 'alias'
    try:
        alias.symlink_to(native[0].root, target_is_directory=True)
    except OSError as exc:
        pytest.skip('host cannot create fixture symlink: ' + str(exc))
    with pytest.raises(ValueError, match='symlink/reparse'):
        export_selected(profile(alias), [native[1]], [native[2]], tmp_path / 'refused')


def test_persistent_synthetic_witness(tmp_path):
    import os
    base = Path(os.environ['HZ045_WITNESS_DIR']) if os.environ.get('HZ045_WITNESS_DIR') else tmp_path / 'witness'
    base.mkdir()  # never overwrite a previous witness
    fixture = native.__wrapped__(base)
    folder, _, bundle, mapping = exported(fixture, base)
    destination = profile(base / 'destination')
    receipt = import_disposable(folder, destination, mapping, [str(fixture[4])])
    assert receipt['native_readback_digest'] == bundle['manifest']['aggregate_digest']
    assert import_disposable(folder, destination, mapping, [str(fixture[4])])['state'] == 'IDEMPOTENT_NOOP'


@pytest.mark.parametrize('name,mime,data', [('note.txt', 'text/plain', b'important extracted text'), ('document.pdf', 'application/pdf', b'%PDF synthetic invalid fixture')])
def test_native_nonimage_export_refused_not_mislabeled(native, tmp_path, name, mime, data):
    src, pid, cid, _, _ = native
    store = ConversationStore(src.conversations_db)
    try:
        attachment = AttachmentStore(src.attachments_root, store).create_draft(cid, name=name, mime_type=mime, data=data)
        assert attachment.extraction_status != 'not_applicable'
    finally:
        store.close()
    with pytest.raises(ValueError, match='image-only'):
        export_selected(src, [pid], [cid], tmp_path / 'refused')


def test_native_store_nonimage_import_rolls_back(native, tmp_path):
    src, _, cid, _, _ = native
    source = ConversationStore.open_portable_readonly(src.conversations_db)
    try:
        records = source.export_portable_records([cid])
    finally:
        source.close()
    records['attachments'][0].update(kind='text', mime_type='text/plain', original_name='note.txt')
    target = ConversationStore(tmp_path / 'target.db')
    try:
        with pytest.raises(ValueError, match='image-only'):
            target.import_portable_records(records)
        assert target._conn.execute('SELECT count(*) FROM conversations').fetchone()[0] == 0
    finally:
        target.close()
