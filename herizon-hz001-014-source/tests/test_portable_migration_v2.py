import json
from pathlib import Path
import pytest
from tests.test_portable_migration import native, profile, writable
from li.conversations import ConversationStore
from li.projects import ProjectStore
from server.attachments import AttachmentStore
from server.settings import DEFAULT_SETTINGS
from li.portable_migration_v2 import export_selected_v2, import_disposable_v2


@pytest.fixture
def full(native):
    src, pid, cid, _, _ = native
    store = ConversationStore(src.conversations_db)
    attachments = AttachmentStore(src.attachments_root, store)
    text = attachments.create_draft(cid, name='memo.txt', mime_type='text/plain', data='exact unicode café'.encode())
    failed = attachments.create_draft(cid, name='bad.pdf', mime_type='application/pdf', data=b'%PDF invalid fixture')
    store.close()
    with writable(src.projects_db) as conn:
        root = conn.execute('SELECT root FROM projects WHERE id=?', (pid,)).fetchone()[0]
        conn.execute('UPDATE projects SET active=1 WHERE id=?', (pid,))
        conn.execute("INSERT INTO project_details VALUES (?,?,?,?,?,?,?)", (pid, 'full details', '["main.py"]', '["exact notes"]', 'sourcehash', 'currenthash', '2026-09-01T01:02:03Z'))
        conn.execute("INSERT INTO refreshes VALUES (71,?,'complete','CONFIRMED',1,'2026-09-01T01:02:03Z','gen',1,'live_current')", (pid,))
        conn.execute("INSERT INTO retrievals VALUES (72,?,'fixture',?,'hash',1,2,'exact excerpt','CONFIRMED','2026-09-01T01:02:03Z','gen','2026-09-01T01:02:03Z',1)", (pid,str(Path(root)/'main.py')))
        conn.execute("INSERT INTO changes VALUES (73,?,'edit','before','after','exact diff','checkpoint','2026-09-01T01:02:03Z')", (pid,))
        conn.execute("INSERT INTO tests VALUES (74,?,'test','never execute this','PASS','historical','2026-09-01T01:02:03Z')", (pid,))
    settings = dict(DEFAULT_SETTINGS, theme='dark', default_model='unavailable/model', temperature=0.7, notifications=False)
    settings['retrieval'] = {'enabled':True,'root':'.'}
    (src.root/'client_settings.json').write_text(json.dumps(settings))
    return native, settings, text, failed


def export_full(full, tmp_path):
    native, settings, _, _ = full
    src,pid,cid,_,mapped = native
    folder=tmp_path/'v2bundle'
    export_selected_v2(src,[pid],[cid],src.root/'client_settings.json',folder)
    bundle=json.loads((folder/'bundle.json').read_text(encoding='utf-8'))
    mapping={bundle['data']['core']['data']['projects'][0]['logical_root_id']:str(mapped)}
    return folder,bundle,mapping


def test_complete_v2_native_fidelity(full,tmp_path,monkeypatch):
    folder,bundle,mapping=export_full(full,tmp_path)
    native,settings,text,failed=full
    dst=profile(tmp_path/'destination')
    def parser_forbidden(*args):
        raise AssertionError('migration invoked parser')
    monkeypatch.setattr(AttachmentStore,'_extract',parser_forbidden)
    receipt=import_disposable_v2(folder,dst,mapping,[str(native[4])],dst.root/'client_settings.json')
    assert receipt['state']=='COMPLETE'
    assert receipt['original_bundle_digest']==receipt['reconstructed_source_digest']
    store=ConversationStore.open_portable_readonly(dst.conversations_db)
    try:
        rows={row['id']:dict(row) for row in store._conn.execute('SELECT * FROM attachments')}
        assert rows[text.id]['extracted_text']=='exact unicode café'
        assert rows[text.id]['extraction_status']=='extracted'
        assert rows[failed.id]['extraction_status']==failed.extraction_status
    finally: store.close()
    ps=ProjectStore.open_portable_readonly(dst.projects_db)
    try:
        assert ps._conn.execute('SELECT summary FROM project_details').fetchone()[0]=='full details'
        assert ps._conn.execute('SELECT verified_current FROM retrievals').fetchone()[0]==0
        assert ps._conn.execute('SELECT verified_current FROM refreshes').fetchone()[0]==0
        assert ps._conn.execute('SELECT active FROM projects').fetchone()[0]==1
    finally: ps.close()
    assert json.loads((dst.root/'client_settings.json').read_text())==settings
    before={p.relative_to(dst.root).as_posix():p.read_bytes() for p in dst.root.rglob('*') if p.is_file()}
    assert import_disposable_v2(folder,dst,mapping,[str(native[4])],dst.root/'client_settings.json')['state']=='IDEMPOTENT_NOOP'
    assert before=={p.relative_to(dst.root).as_posix():p.read_bytes() for p in dst.root.rglob('*') if p.is_file()}


def test_v2_invalid_settings_not_defaulted(full,tmp_path):
    src=full[0][0]
    (src.root/'client_settings.json').write_text('{broken')
    with pytest.raises(ValueError): export_full(full,tmp_path)


def test_v2_active_reservation_not_discarded(full,tmp_path):
    src=full[0][0]
    with writable(src.conversations_db) as conn:
        conn.execute("UPDATE attachments SET reservation_id='active' WHERE id=?",(full[2].id,))
    with pytest.raises(ValueError,match='reservation'): export_full(full,tmp_path)


@pytest.mark.parametrize('point',['projects_written','conversations_written','settings_written','blobs_written','before_publish'])
def test_v2_failure_quarantines_without_source_change(full,tmp_path,monkeypatch,point):
    from li import portable_migration_v2 as module
    folder,bundle,mapping=export_full(full,tmp_path)
    native=full[0]; dst=profile(tmp_path/'destination')
    before={p.relative_to(native[0].root).as_posix():p.read_bytes() for p in native[0].root.rglob('*') if p.is_file()}
    def fail(stage):
        if stage==point: raise RuntimeError('injected')
    monkeypatch.setattr(module,'_checkpoint',fail)
    with pytest.raises(RuntimeError,match='injected'):
        import_disposable_v2(folder,dst,mapping,[str(native[4])],dst.root/'client_settings.json')
    assert not dst.root.exists()
    assert len(list(tmp_path.glob('.migration-*/failure.json')))==1
    assert before=={p.relative_to(native[0].root).as_posix():p.read_bytes() for p in native[0].root.rglob('*') if p.is_file()}


@pytest.mark.parametrize('damage',['currentness','ledger','text','settings','extra_history'])
def test_v2_repeat_refuses_semantic_drift(full,tmp_path,damage):
    folder,bundle,mapping=export_full(full,tmp_path)
    native=full[0]; dst=profile(tmp_path/'destination')
    import_disposable_v2(folder,dst,mapping,[str(native[4])],dst.root/'client_settings.json')
    if damage=='currentness':
        with writable(dst.projects_db) as conn: conn.execute('UPDATE retrievals SET verified_current=1')
    elif damage=='extra_history':
        with writable(dst.projects_db) as conn: conn.execute("INSERT INTO tests SELECT 99,project_id,label,command,status,evidence,created_at FROM tests LIMIT 1")
    elif damage=='text':
        with writable(dst.conversations_db) as conn: conn.execute("UPDATE attachments SET extracted_text='tampered' WHERE extraction_status='extracted'")
    elif damage=='ledger':
        (dst.root/'migration_ledger_v2.json').write_text('[]')
    else:
        settings=json.loads((dst.root/'client_settings.json').read_text()); settings['theme']='light'
        (dst.root/'client_settings.json').write_text(json.dumps(settings))
    with pytest.raises(ValueError):
        import_disposable_v2(folder,dst,mapping,[str(native[4])],dst.root/'client_settings.json')


def test_v2_settings_escape_and_unselected_active_refused(full,tmp_path):
    folder,bundle,mapping=export_full(full,tmp_path)
    native=full[0]; dst=profile(tmp_path/'destination')
    with pytest.raises(ValueError,match='contained'):
        import_disposable_v2(folder,dst,mapping,[str(native[4])],tmp_path/'outside.json')
    with writable(native[0].projects_db) as conn:
        conn.execute('UPDATE projects SET active=0')
        conn.execute('UPDATE projects SET active=1 WHERE id!=?',(native[1],))
    with pytest.raises(ValueError,match='unselected active'):
        export_selected_v2(native[0],[native[1]],[native[2]],native[0].root/'client_settings.json',tmp_path/'again')


def test_v2_empty_extracted_text_preserved(full,tmp_path):
    with writable(full[0][0].conversations_db) as conn:
        conn.execute("UPDATE attachments SET extracted_text='' WHERE id=?",(full[2].id,))
    folder,bundle,mapping=export_full(full,tmp_path); dst=profile(tmp_path/'destination')
    import_disposable_v2(folder,dst,mapping,[str(full[0][4])],dst.root/'client_settings.json')
    store=ConversationStore.open_portable_readonly(dst.conversations_db)
    try: assert store._conn.execute('SELECT extracted_text FROM attachments WHERE id=?',(full[2].id,)).fetchone()[0]==''
    finally: store.close()


def test_v2_full_state_persistent_witness(tmp_path,monkeypatch):
    import os
    base=Path(os.environ['HZ045_V2_WITNESS_DIR']) if os.environ.get('HZ045_V2_WITNESS_DIR') else tmp_path/'witness'
    base.mkdir()
    fixture=full.__wrapped__(native.__wrapped__(base))
    test_complete_v2_native_fidelity(fixture,base,monkeypatch)


def test_v2_settings_explicit_profile_root_reference(full,tmp_path):
    _,bundle,_=export_full(full,tmp_path)
    assert bundle['data']['settings']['value']['retrieval']=={'enabled':True,'root_ref':{'logical_root_id':'profile','relative_path':'.'}}


def test_v2_native_store_refuses_numeric_string_message_identity(full,tmp_path):
    source=ConversationStore.open_portable_readonly(full[0][0].conversations_db)
    try: records,extraction=source.export_portable_records_v2([full[0][2]])
    finally: source.close()
    for row in records['messages']: row['id']=str(row['id'])
    target=ConversationStore(tmp_path/'target.db')
    try:
        with pytest.raises(ValueError,match='ID type'):
            target.import_portable_records_v2(records,extraction)
        assert target._conn.execute('SELECT count(*) FROM conversations').fetchone()[0]==0
    finally: target.close()
