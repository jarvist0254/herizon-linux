"""Combined migration integration: real native v2 stores and isolated work history."""
import ast
import hashlib
import json
from pathlib import Path
import sqlite3
import pytest
from tests.test_portable_migration import native
from tests.test_portable_migration_v2 import full, export_full
from li import combined_profile_migration as combined


def hashes(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def ordinary_source(path, root):
    tree = ast.parse(Path('li/work_store.py').read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'WorkStore')
    init = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '__init__')
    conn = sqlite3.connect(path)
    try:
        for node in ast.walk(init):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ('execute', 'executescript') and node.args and isinstance(node.args[0], ast.Constant):
                sql = node.args[0].value
                if isinstance(sql, str) and 'CREATE ' in sql:
                    conn.executescript(sql)
        conn.execute("INSERT INTO work_schema_versions VALUES('hz015',1,1.25)")
        conn.execute("INSERT INTO goals VALUES('selected','ordinary history',?,'scan','running','',NULL,1.25,2.5)",(str(root),))
        conn.execute("INSERT INTO goals VALUES('excluded','not selected',?,'scan','queued','',NULL,1.5,2.5)",(str(root),))
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def inputs(full, tmp_path):
    folder, bundle, mapping = export_full(full, tmp_path)
    root = Path(full[0][0].root)
    with sqlite3.connect(full[0][0].projects_db) as db:
        project_root = Path(db.execute('SELECT root FROM projects WHERE id=?',(full[0][1],)).fetchone()[0])
    source=tmp_path/'work-source.db'
    ordinary_source(source, project_root)
    evidence=tmp_path/'vault'; evidence.mkdir()
    logical=next(iter(mapping))
    return dict(work_src=source, selected_goals=['selected'], native_v2_bundle_dir=folder,
                destination=tmp_path/'combined', evidence_root=evidence,
                logical_roots={logical: str(project_root)}, root_mapping=mapping,
                allowed_roots=[str(full[0][4])])


def test_real_native_profile_and_repeat(inputs):
    source=inputs['work_src'].read_bytes()
    result=combined.export_combined(**inputs)
    target=inputs['destination']
    assert result['state']=='COMPLETE'
    assert (target/'native'/'conversations.db').is_file()
    assert (target/'native'/'projects.db').is_file()
    assert not (target/'native'/'bundle.json').exists()
    with sqlite3.connect(target/'work.db') as db:
        tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != 'work_schema_versions'")]
        assert len(tables)==23
        assert all(db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]==0 for name in tables)
    before=hashes(target)
    assert combined.export_combined(**inputs)['state']=='IDEMPOTENT_NOOP'
    assert hashes(target)==before
    assert inputs['work_src'].read_bytes()==source


@pytest.mark.parametrize('phase',['native_written','archive_written','evidence_verified','before_publish'])
def test_failure_quarantines_without_publication(inputs,monkeypatch,phase):
    source=inputs['work_src'].read_bytes()
    def fail(actual):
        if actual==phase: raise RuntimeError('injected '+phase)
    monkeypatch.setattr(combined,'_checkpoint',fail)
    with pytest.raises(RuntimeError,match='injected'):
        combined.export_combined(**inputs)
    assert not inputs['destination'].exists()
    stages=list(inputs['destination'].parent.glob('.combined-*'))
    assert len(stages)==1
    assert json.loads((stages[0]/'failure.json').read_text())['state']=='QUARANTINED'
    assert inputs['work_src'].read_bytes()==source


@pytest.mark.parametrize('relative',['combined_manifest.json','work_archive.db','native/client_settings.json','work.db'])
def test_repeat_rejects_tampered_material(inputs,relative):
    combined.export_combined(**inputs)
    target=inputs['destination']/relative
    with target.open('ab') as stream: stream.write(b'changed')
    with pytest.raises((ValueError,sqlite3.DatabaseError,json.JSONDecodeError)):
        combined.export_combined(**inputs)


def test_unrelated_existing_target_preserved(inputs):
    target=inputs['destination'];target.mkdir();(target/'prior').write_text('preserve')
    with pytest.raises(ValueError): combined.export_combined(**inputs)
    assert (target/'prior').read_text()=='preserve'


def test_archived_goal_cannot_resume_native_execution(inputs,monkeypatch,tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    import li.capabilities
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine
    from li.task_coordinator import TaskCoordinator
    combined.export_combined(**inputs)
    active=WorkStore(inputs['destination']/'work.db')
    provider=Mock(side_effect=AssertionError('provider execution'))
    coordinator=TaskCoordinator(active,state_root=tmp_path/'effects',providers=provider,
                                local_adapter=object(),interactive_adapter=object(),verifier=object(),factory_adapter=object())
    run=AsyncMock(side_effect=AssertionError('task execution'))
    monkeypatch.setattr(coordinator,'_run',run)
    with pytest.raises(KeyError): asyncio.run(coordinator.resume('selected'))
    engine=WorkEngine(active,coordinator)
    monkeypatch.setattr(engine,'_run',run)
    with pytest.raises(KeyError): asyncio.run(engine.resume('selected'))
    assert active.action_replay('selected','historical-action') is None
    assert active.file_transaction_replay('selected','historical-transaction') is None
    with pytest.raises(KeyError): active.get_file_recovery('selected','historical-recovery')
    provider.assert_not_called();run.assert_not_called()
    assert not coordinator.runners and not engine.tasks


def test_source_check_literals_are_not_case_folded(inputs):
    # Disposable fixture only: a case-sensitive CHECK change must not be erased
    # by the schema comparator's SQL whitespace/case normalization.
    with sqlite3.connect(inputs['work_src']) as db:
        db.execute('PRAGMA writable_schema=ON')
        db.execute("UPDATE sqlite_master SET sql=replace(sql,'''executing''','''EXECUTING''') WHERE type='table' AND name='file_transactions'")
        db.execute('PRAGMA writable_schema=OFF')
    with pytest.raises(ValueError,match='DDL|schema|semantics'):
        combined.export_combined(**inputs)
    assert not inputs['destination'].exists()
