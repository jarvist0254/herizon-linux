"""Task-5 audit is integrity-first and never runs the selected target."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class _Project:
    id: str
    root: str


@dataclass
class _Receipt:
    path: str
    before_hash: str = "a" * 64
    after_hash: str = "a" * 64
    tree_count: int = 1
    omitted: int = 0
    truncated: bool = False
    truth: str = "CONFIRMED"


class _Projects:
    def __init__(self, root): self.project = _Project("project", str(root)); self.changes=[]; self.tests=[]
    def current(self): return self.project
    def get(self, project_id): assert project_id == "project"; return self.project
    def record_change(self, project_id, **fields): assert project_id == "project"; self.changes.append(fields)
    def record_test(self, project_id, **fields): assert project_id == "project"; self.tests.append(fields)


def test_audit_uses_two_integrity_receipts_without_executing_target_and_persists_content_free_facts(tmp_path):
    from li.operator_service import OperatorService
    root = tmp_path / "project"; root.mkdir()
    script = root / "would_write.py"; script.write_text("open('sentinel', 'w')", encoding="utf-8")
    sentinel = root / "sentinel"
    projects, calls = _Projects(root), []
    class FOS:
        def audit(self, path):
            calls.append(path); return _Receipt(str(script))
    def analyzer(relative, project_root):
        assert relative == "would_write.py" and project_root == str(root.resolve())
        return {"text": "static review: no mutation", "provenance": "gateway:model", "route": "farm/auto", "friendly_route": "Auto"}
    result = OperatorService(lambda: (), project_store=projects, file_operation_factory=lambda actual: FOS(),
                             audit_analyzer=analyzer).audit("would_write.py")
    assert calls == ["would_write.py", "would_write.py"] and not sentinel.exists()
    assert result.integrity == result.analysis == result.persistence == "CONFIRMED"
    assert projects.changes == [{"operation": "audit", "before_hash": "a" * 64, "after_hash": "a" * 64,
                                 "diff": "", "checkpoint_id": None}]
    assert len(projects.tests) == 1 and "would_write.py" not in projects.tests[0]["evidence"]


def test_audit_fails_closed_for_changed_tree_or_secret_analyzer_text_and_persistence_failure(tmp_path):
    from li.operator_service import OperatorService
    root = tmp_path / "project"; root.mkdir(); (root / "audit.py").write_text("pass", encoding="utf-8")
    projects = _Projects(root); receipts = iter([_Receipt(str(root / "audit.py")), _Receipt(str(root / "audit.py"), after_hash="b" * 64)])
    class FOS:
        def audit(self, _path): return next(receipts)
    projects.record_change = lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("db"))
    result = OperatorService(lambda: (), project_store=projects, file_operation_factory=lambda _root: FOS(),
                             audit_analyzer=lambda *_args: {"text": "token=do-not-return", "provenance": "fake", "route": "farm/auto", "friendly_route": "Auto"}).audit("audit.py")
    assert result.integrity == result.analysis == result.persistence == "NOT_CHECKED"
    assert result.text == "" and "token" not in repr(result)


def test_audit_real_file_operation_service_never_executes_sentinel_and_unavailable_analysis_keeps_integrity(tmp_path):
    from li.file_operations import FileOperationService
    from li.operator_service import OperatorService
    root = tmp_path / "project"; root.mkdir()
    script = root / "would_write.py"; original = b"from pathlib import Path\nPath('sentinel').write_text('bad')\n"; script.write_bytes(original)
    projects = _Projects(root)
    result = OperatorService(lambda: (), project_store=projects,
                             file_operation_factory=lambda actual: FileOperationService([actual], state_root=tmp_path / "audit-state"),
                             audit_analyzer=lambda *_args: None).audit("would_write.py")
    assert script.read_bytes() == original and not (root / "sentinel").exists()
    assert result.integrity == "CONFIRMED" and result.analysis == "NOT_CHECKED" and result.persistence == "CONFIRMED"


def test_audit_refuses_missing_project_and_truncated_receipt(tmp_path):
    from li.operator_service import OperatorService
    root = tmp_path / "project"; root.mkdir()
    missing = OperatorService(lambda: (), project_store=None, file_operation_factory=lambda *_args: None).audit("x.py")
    assert missing.kind == "unavailable"
    projects = _Projects(root)
    class FOS:
        def audit(self, _path): return _Receipt(str(root / "folder"), truncated=True, truth="NOT_CHECKED", omitted=1)
    result = OperatorService(lambda: (), project_store=projects, file_operation_factory=lambda *_args: FOS(),
                             audit_analyzer=lambda *_args: {"text": "review", "provenance": "gateway:model", "route": "farm/auto", "friendly_route": "Auto"}).audit("folder")
    assert result.integrity == result.analysis == "NOT_CHECKED" and result.truncated is True and result.omitted == 2


def test_audit_rejects_path_controls_count_mismatch_and_secret_provenance(tmp_path):
    from li.operator_service import OperatorService
    root = tmp_path / "project"; root.mkdir(); (root / "audit.py").write_text("pass", encoding="utf-8")
    projects = _Projects(root)
    receipts = iter([_Receipt(str(root / "audit.py"), tree_count=1), _Receipt(str(root / "audit.py"), tree_count=2)])
    class FOS:
        def audit(self, _path): return next(receipts)
    result = OperatorService(lambda: (), project_store=projects, file_operation_factory=lambda *_args: FOS(),
                             audit_analyzer=lambda *_args: {"text": "safe", "provenance": "Bearer secret-token", "route": "farm/auto", "friendly_route": "Auto"}).audit("audit.py")
    assert result.integrity == result.analysis == "NOT_CHECKED" and result.provenance is None
    refused = OperatorService(lambda: (), project_store=projects, file_operation_factory=lambda *_args: FOS()).audit("audit.py\nignored")
    assert refused.kind == "refused"


def test_audit_withholds_secret_provenance_even_when_integrity_is_stable(tmp_path):
    from li.operator_service import OperatorService
    root = tmp_path / "project"; root.mkdir(); (root / "audit.py").write_text("pass", encoding="utf-8")
    projects = _Projects(root)
    class FOS:
        def audit(self, _path): return _Receipt(str(root / "audit.py"))
    result = OperatorService(lambda: (), project_store=projects, file_operation_factory=lambda *_args: FOS(),
                             audit_analyzer=lambda *_args: {"text": "safe", "provenance": "token=hidden", "route": "farm/auto", "friendly_route": "Auto"}).audit("audit.py")
    assert result.integrity == "CONFIRMED" and result.analysis == "NOT_CHECKED"
    assert result.text == "" and result.provenance is result.route is result.friendly_route is None
