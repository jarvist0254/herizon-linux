import json

import pytest


def fixture_root(tmp_path):
    root = tmp_path / "factory"
    (root / "schemas").mkdir(parents=True)
    (root / "dispatch_agy.py").write_text("# fixture\n", encoding="utf-8")
    (root / "schemas" / "task_envelope.schema.json").write_text("{}", encoding="utf-8")
    return root


def task(tmp_path, capabilities):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return {
        "id": "local-1",
        "request_sha256": "a" * 64,
        "objective": "Produce a bounded artifact with an independent result.",
        "root": str(project),
        "capabilities": capabilities,
        "expected_artifacts": ("result.md",),
        "checks": ({"kind": "pytest", "target": "test_result.py"},),
    }


@pytest.mark.parametrize(
    "capabilities",
    (
        ("factory",),
        ("read", "factory"),
        ("write", "factory"),
        ("test", "factory"),
        ("read", "write", "test", "factory"),
    ),
)
def test_current_canonical_contract_fails_closed_without_any_process_call(
    tmp_path, capabilities
):
    from li.factory_adapter import FactoryAdapter, FactoryAdapterUnsupported

    calls = []
    adapter = FactoryAdapter(
        fixture_root(tmp_path),
        tmp_path / "li-state",
        process_runner=lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    with pytest.raises(FactoryAdapterUnsupported, match="argv.*pinned acceptance"):
        adapter.prepare(task(tmp_path, capabilities))
    assert calls == []


def test_state_root_inside_factory_control_is_refused_before_state_creation(tmp_path):
    from li.factory_adapter import FactoryAdapter

    root = fixture_root(tmp_path)
    with pytest.raises(ValueError, match="overlap"):
        FactoryAdapter(root, root / "envelopes")
    assert not (root / "envelopes" / "factory_drafts").exists()


def test_observe_and_dispatch_are_disabled_before_untrusted_evidence_is_read(tmp_path):
    from li.factory_adapter import (
        FactoryAdapter,
        FactoryAdapterUnsupported,
        FactoryDraft,
    )

    root = fixture_root(tmp_path)
    (root / "receipts").mkdir()
    (root / "verdicts").mkdir()
    (root / "receipts" / "LI-20260906-001.attempt1.json").write_text(
        json.dumps({"schema": "not-factory", "task_id": "OTHER"}), encoding="utf-8"
    )
    (root / "verdicts" / "LI-20260906-001.attempt1.json").write_text(
        json.dumps({"verdict": "VERIFIED_PASS"}), encoding="utf-8"
    )
    adapter = FactoryAdapter(root, tmp_path / "li-state")
    forged = FactoryDraft(
        "LI-20260906-001", "local-1", tmp_path / "outside.json", "0" * 64
    )
    with pytest.raises(FactoryAdapterUnsupported):
        adapter.dispatch(forged)
    with pytest.raises(FactoryAdapterUnsupported):
        adapter.observe("../../outside")
