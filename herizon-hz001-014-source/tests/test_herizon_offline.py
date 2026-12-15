"""Exercise actual disk reads, broker outcomes, and the shipped CLI."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from li.os_runtime import OfflineRuntime


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "documents"
    root.mkdir()
    (root / "recovery.txt").write_text("Recovery requires the original boot media.\nKeep backups on another disk.\n", encoding="utf-8")
    return root, OfflineRuntime([root], tmp_path / "state")


def test_retrieval_returns_actual_text_and_checkable_citation(workspace):
    root, runtime = workspace
    result = runtime.retrieve("recovery boot media")
    assert result["state"] == "AVAILABLE"
    hit = result["citations"][0]
    assert hit["path"] == (root / "recovery.txt").as_posix()
    assert hit["start"] == 1
    assert "Recovery requires the original boot media." in hit["text"]
    assert len(hit["sha256"]) == 64


def test_retrieval_does_not_return_stale_deleted_or_changed_text(workspace):
    root, runtime = workspace
    runtime.retrieve("recovery")
    (root / "recovery.txt").write_text("Zebras graze in grasslands.\n", encoding="utf-8")
    assert not runtime.retrieve("recovery")["citations"]
    (root / "recovery.txt").unlink()
    assert not runtime.retrieve("zebras")["citations"]


def test_overlapping_roots_cannot_pair_old_text_with_new_digest(workspace, monkeypatch):
    root, initial_runtime = workspace
    runtime = OfflineRuntime([root.parent, root], initial_runtime.state)
    from li import os_runtime
    actual_read = os_runtime.safe_read
    changed = False

    def replace_after_first_observation(selected_root, relative):
        nonlocal changed
        result = actual_read(selected_root, relative)
        if selected_root.joinpath(relative) == root / "recovery.txt" and not changed:
            changed = True
            (root / "recovery.txt").write_text("Zebras graze in grasslands.\n", encoding="utf-8")
        return result

    monkeypatch.setattr(os_runtime, "safe_read", replace_after_first_observation)
    assert runtime.retrieve("recovery boot media")["citations"] == []


def test_unknown_intent_never_claims_success_or_dispatches(workspace):
    _, runtime = workspace
    prepared = runtime.prepare("invoke THIS_CAPABILITY_DOES_NOT_EXIST")
    assert not prepared.executable
    assert runtime.execute(prepared)["state"] != "VERIFIED"
    assert not list((runtime.state / "journal").glob("*.json"))


def test_preview_has_no_dispatch_and_execute_saves_real_receipt(workspace):
    root, runtime = workspace
    prepared = runtime.prepare("read recovery.txt")
    assert prepared.executable
    assert not list((runtime.state / "journal").glob("*.json"))
    result = runtime.execute(prepared)
    assert result["state"] == "VERIFIED"
    assert result["execution"]["receipts"][0]["verification"] == "PASS"
    assert result["execution"]["receipts"][0]["effect_state"] == "observed"
    assert "Recovery requires" in result["observed_text"]
    saved = json.loads(Path(result["receipt_path"]).read_text(encoding="utf-8"))
    assert saved["execution"] == result["execution"]
    assert len(list((runtime.state / "journal").glob("*.json"))) == 1
    assert (root / "recovery.txt").read_text().startswith("Recovery requires")


def test_changed_after_preview_is_refused_before_dispatch(workspace):
    root, runtime = workspace
    prepared = runtime.prepare("read recovery.txt")
    (root / "recovery.txt").write_text("replacement\n", encoding="utf-8")
    result = runtime.execute(prepared)
    assert result["state"] != "VERIFIED"
    assert not list((runtime.state / "journal").glob("*.json"))


def test_root_escape_and_command_injection_are_refused(workspace, tmp_path):
    _, runtime = workspace
    outside = tmp_path / "outside.txt"
    outside.write_text("private text")
    for query in (f"read {outside}", "read ../outside.txt", "read recovery.txt; echo stolen"):
        assert not runtime.prepare(query).executable


def test_symlink_target_is_not_indexed_or_executed(workspace, tmp_path):
    root, runtime = workspace
    outside = tmp_path / "outside.txt"
    outside.write_text("top secret marmalade")
    try:
        (root / "linked.txt").symlink_to(outside)
    except OSError:
        pytest.skip("Windows symlink privilege unavailable; Linux build must exercise this")
    assert not runtime.retrieve("marmalade")["citations"]
    assert not runtime.prepare("read linked.txt").executable


def test_measured_status_does_not_count_reference_heads_as_trained_models(workspace):
    _, runtime = workspace
    status = runtime.status()
    assert status["heads"]["trained_models_loaded"] == 0
    assert status["heads"]["mode"] == "deterministic_reference"
    assert status["resources"]["disk_free_bytes"] > 0
    assert status["pyre"]["state"] != "ACTIVE"


def test_inspect_system_reads_current_measured_snapshot(workspace):
    _, runtime = workspace
    result = runtime.execute(runtime.prepare("inspect system"))
    assert result["state"] == "VERIFIED"
    facts = json.loads(result["observed_text"])
    assert facts["kernel"]
    assert facts["measured_at"]
    assert facts["disk_free_bytes"] > 0


def test_cli_unknown_intent_has_nonzero_exit_and_json(workspace):
    _, runtime = workspace
    proc = subprocess.run([sys.executable, "-m", "li.herizon_cli", "--json", "--state", str(runtime.state), "intent", "impossiblecapabilityzz"], capture_output=True, text=True)
    assert proc.returncode != 0
    assert json.loads(proc.stdout)["state"] != "VERIFIED"


def test_system_question_proposes_inspection_of_the_cited_snapshot(workspace):
    _, runtime = workspace
    evidence = runtime.retrieve("kernel")
    citation = next(hit for hit in evidence["citations"] if hit["path"].endswith("system-facts.json"))
    prepared = runtime.prepare("read " + citation["path"])
    assert prepared.executable
    assert prepared.public()["plan"]["steps"][0]["target"] == citation["path"]


def test_interruption_after_dispatch_is_uncertain_not_verified(workspace, monkeypatch):
    _, runtime = workspace
    prepared = runtime.prepare("read recovery.txt")
    from li import os_runtime
    original = os_runtime.atomic_json

    def lose_observation(path, value):
        if path.parent.name == "observations":
            raise OSError("simulated loss after actual read")
        original(path, value)

    monkeypatch.setattr(os_runtime, "atomic_json", lose_observation)
    result = runtime.execute(prepared)
    assert result["state"] == "UNVERIFIED"
    assert result["execution"]["receipts"][0]["verification"] == "UNCERTAIN"
    assert result["execution"]["receipts"][0]["effect_state"] == "uncertain"
    assert result["observed_text"] == ""


def test_cli_selftest_reports_failure_when_state_is_unwritable(tmp_path):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("occupied")
    proc = subprocess.run([sys.executable, "-m", "li.herizon_cli", "--json", "--state", str(blocked), "test"], capture_output=True, text=True)
    assert proc.returncode != 0
    assert json.loads(proc.stdout)["state"] != "PASS"
