"""Adversarial contract tests for inert operator-mediated handoffs."""
from __future__ import annotations

import hashlib
import json
import threading

import pytest


def _decision(provider="qwen"):
    from li.task_routes import choose_route

    return choose_route(route_hint=provider, capabilities=("read",), providers={})


def _prepared(tmp_path):
    from li.interactive_cli_adapter import InteractiveCliAdapter

    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    adapter = InteractiveCliAdapter(state)
    handoff = adapter.prepare(
        task_id="task-1",
        decision=_decision(),
        objective="Review calculator.py",
        root=project,
        expected_artifacts=("review.md",),
    )
    return adapter, project, handoff


def test_prepare_is_actionable_and_is_idempotent(tmp_path):
    adapter, project, first = _prepared(tmp_path)
    second = adapter.prepare(
        task_id="task-1",
        decision=_decision(),
        objective="Review calculator.py",
        root=project,
        expected_artifacts=("./review.md",),
    )
    saved = json.loads(first.handoff_path.read_text(encoding="utf-8"))
    assert (
        first.handoff_path == second.handoff_path
        and first.handoff_digest == second.handoff_digest
    )
    assert (
        "objective" not in saved
        and "root" not in saved
        and "provider_model" not in saved
    )
    assert saved["expected_artifacts"] == ["review.md"]


def test_prepare_rejects_destination_link_and_unsafe_or_alias_artifacts(tmp_path):
    from li.interactive_cli_adapter import InteractiveCliAdapter

    project = tmp_path / "project"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("keep", encoding="utf-8")
    adapter = InteractiveCliAdapter(state)
    destination = state / adapter.handoff_name("task-1")
    try:
        destination.symlink_to(outside)
    except OSError as error:
        pytest.skip(f"symlink unsupported: {error}")
    with pytest.raises(ValueError, match="reparse|link"):
        adapter.prepare(
            task_id="task-1",
            decision=_decision(),
            objective="Review",
            root=project,
            expected_artifacts=("review.md",),
        )
    assert outside.read_text(encoding="utf-8") == "keep"
    for artifacts in (
        ("../secret",),
        ("C:\\secret",),
        ("bad\x00name",),
        ("review.md", ".\\review.md"),
        (42,),
    ):
        with pytest.raises(ValueError):
            InteractiveCliAdapter(tmp_path / f"state-{len(str(artifacts))}").prepare(
                task_id="task-x",
                decision=_decision(),
                objective="Review",
                root=project,
                expected_artifacts=artifacts,
            )


def test_import_requires_matching_prepared_evidence_and_never_completes(tmp_path):
    adapter, project, handoff = _prepared(tmp_path)
    artifact = project / "review.md"
    artifact.write_text("reviewed", encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    valid = adapter.import_result(
        task_id="task-1",
        decision=_decision(),
        root=project,
        declared_artifacts=("review.md",),
        reported_artifacts={"review.md": digest},
        handoff_digest=handoff.handoff_digest,
        expected_handoff_digest=handoff.handoff_digest,
        independent_checks={"anything": "PASS"},
    )
    missing = adapter.import_result(
        task_id="other",
        decision=_decision(),
        root=project,
        declared_artifacts=("review.md",),
        reported_artifacts={"review.md": digest},
        handoff_digest=handoff.handoff_digest,
        expected_handoff_digest=handoff.handoff_digest,
        independent_checks="PASS",
    )
    assert valid.status == missing.status == "PARTIAL"
    assert valid.completed is missing.completed is False
    assert any("verifier" in item.lower() for item in valid.concerns)
    assert missing.concerns


def test_import_fails_closed_for_links_aliases_and_malformed_mappings(tmp_path):
    adapter, project, handoff = _prepared(tmp_path)
    outside = tmp_path / "outside"
    outside.write_text("outside", encoding="utf-8")
    link = project / "review.md"
    try:
        link.symlink_to(outside)
    except OSError as error:
        pytest.skip(f"symlink unsupported: {error}")
    result = adapter.import_result(
        task_id="task-1",
        decision=_decision(),
        root=project,
        declared_artifacts=("review.md", ".\\review.md"),
        reported_artifacts="bad",
        handoff_digest=handoff.handoff_digest,
        expected_handoff_digest=handoff.handoff_digest,
        independent_checks="bad",
    )
    assert result.status == "PARTIAL" and result.completed is False
    assert result.artifact_hashes == {}


def test_import_rejects_a_symlinked_intermediate_directory(tmp_path):
    from li.interactive_cli_adapter import InteractiveCliAdapter

    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "review.md").write_text("outside", encoding="utf-8")
    try:
        (project / "nested").symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlink unsupported: {error}")
    state = tmp_path / "state"
    state.mkdir()
    adapter = InteractiveCliAdapter(state)
    handoff = adapter.prepare(
        task_id="task-1",
        decision=_decision(),
        objective="Review",
        root=project,
        expected_artifacts=("nested/review.md",),
    )
    digest = hashlib.sha256((outside / "review.md").read_bytes()).hexdigest()
    result = adapter.import_result(
        task_id="task-1",
        decision=_decision(),
        root=project,
        declared_artifacts=("nested/review.md",),
        reported_artifacts={"nested/review.md": digest},
        handoff_digest=handoff.handoff_digest,
        expected_handoff_digest=handoff.handoff_digest,
    )
    assert result.artifact_hashes == {}
    assert result.concerns


def test_state_ancestor_credentials_and_import_binding_fail_closed(tmp_path):
    from li.interactive_cli_adapter import InteractiveCliAdapter

    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (tmp_path / "alias").symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlink unsupported: {error}")
    project = tmp_path / "project"
    project.mkdir()
    with pytest.raises(ValueError):
        InteractiveCliAdapter(tmp_path / "alias" / "state").prepare(
            task_id="task-1",
            decision=_decision(),
            objective="Review",
            root=project,
            expected_artifacts=("review.md",),
        )
    state = tmp_path / "state"
    state.mkdir()
    adapter = InteractiveCliAdapter(state)
    adapter.prepare(
        task_id="task-1",
        decision=_decision(),
        objective="Authorization: Bearer abc123",
        root=project,
        expected_artifacts=("review.md",),
    )
    handoff = adapter.prepare(
        task_id="task-1",
        decision=_decision(),
        objective="Explain token=identifier parser",
        root=project,
        expected_artifacts=("review.md",),
    )
    other = tmp_path / "other"
    other.mkdir()
    (other / "review.md").write_text("other", encoding="utf-8")
    result = adapter.import_result(
        task_id="task-1",
        decision=_decision(),
        root=other,
        declared_artifacts=("review.md",),
        reported_artifacts={"review.md": hashlib.sha256(b"other").hexdigest()},
        handoff_digest=[],
        expected_handoff_digest=handoff.handoff_digest,
    )
    assert result.status == "PARTIAL" and result.artifact_hashes == {}


def test_concurrent_prepare_leaves_one_canonical_json_and_conflicts_visibly(tmp_path):
    from li.interactive_cli_adapter import InteractiveCliAdapter

    state = tmp_path / "state"
    state.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    gate = threading.Barrier(2)
    outcomes = []

    def prepare(artifact):
        try:
            gate.wait()
            outcomes.append(
                InteractiveCliAdapter(state)
                .prepare(
                    task_id="task-1",
                    decision=_decision(),
                    objective="Review",
                    root=project,
                    expected_artifacts=(artifact,),
                )
                .handoff_digest
            )
        except ValueError as error:
            outcomes.append(str(error))

    first = threading.Thread(target=prepare, args=("one.md",))
    second = threading.Thread(target=prepare, args=("two.md",))
    first.start()
    second.start()
    first.join()
    second.join()
    assert len(outcomes) == 2 and any("conflict" in item for item in outcomes)
    assert [path.name for path in state.iterdir()] == [
        InteractiveCliAdapter(state).handoff_name("task-1")
    ]
