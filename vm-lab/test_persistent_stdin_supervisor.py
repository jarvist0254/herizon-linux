from __future__ import annotations
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

LEAF = Path(__file__).parent
SUPERVISOR_PATH = LEAF / "persistent_stdin_supervisor.py"
FAKE_CHILD = LEAF / "fake_child.py"

def test_supervisor_module_is_present():
    assert SUPERVISOR_PATH.is_file(), "persistent supervisor module is not implemented yet"

@pytest.fixture(scope="module")
def mod():
    if not SUPERVISOR_PATH.is_file():
        pytest.skip("production module is not written yet")
    spec = importlib.util.spec_from_file_location("persistent_stdin_supervisor", SUPERVISOR_PATH)
    assert spec is not None and spec.loader is not None, "supervisor module loader unavailable"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

def wait_event(path: Path, predicate, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
            except (OSError, json.JSONDecodeError):
                events = []
            for event in events:
                if predicate(event):
                    return event
        time.sleep(0.01)
    raise AssertionError(f"event not observed before timeout: {path}")

def fake_supervisor(mod, tmp_path, *, mode="normal", limits=None, attempt_id="case"):
    mod._verify_pinned_sources = lambda: None
    artifact_root = tmp_path / "fake-child-artifacts"
    seen_path = tmp_path / "seen.jsonl"
    env = os.environ.copy()
    env.update({"FAKE_CHILD_MODE": mode, "FAKE_CHILD_ARTIFACTS": str(artifact_root), "FAKE_CHILD_SEEN": str(seen_path)})
    def spawn_child(**kwargs):
        return subprocess.Popen([sys.executable, "-B", str(FAKE_CHILD)], env=env, **kwargs)
    chosen_limits = limits or mod.Limits(startup_timeout_s=1.0, idle_timeout_s=0.35, total_timeout_s=4.0,
                                          response_timeout_s=1.0, release_grace_s=0.8, poll_interval_s=0.01)
    supervisor = mod.PersistentStdinSupervisor(run_root=tmp_path / "runs", attempt_id=attempt_id,
                                               spawn_child=spawn_child, image_root=artifact_root, limits=chosen_limits,
                                               completion_path=artifact_root / "consent" / "COMPLETION.json")
    return supervisor, seen_path

def run_thread(supervisor):
    result = {}
    error = {}
    def target():
        try: result["value"] = supervisor.run()
        except BaseException as exc: error["value"] = exc
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, result, error

def write_raw(attempt_dir: Path, sequence: int, raw: bytes):
    path = attempt_dir / "mailbox" / f"{sequence:03d}.json"
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return path

def test_mailbox_files_are_exclusive_and_protocol_only(mod, tmp_path):
    attempt = tmp_path / "attempt"
    (attempt / "mailbox").mkdir(parents=True)
    mod._write_exclusive(attempt / "bootstrap.json", {"schema": "herizon.persistent-stdin-supervisor.bootstrap.v1",
        "attempt_id": "attempt", "run_root": str(tmp_path.resolve()), "mailbox": str((attempt / "mailbox").resolve()),
        "child_cli": str(mod.FIXED_CLI_PATH), "child_cli_sha256": mod.FIXED_CLI_SHA256, "vm_uuid": mod.EFI_UUID})
    path = mod.write_phase_file(attempt, 1, {"phase": "request"})
    assert path.name == "001.json"
    with pytest.raises(FileExistsError):
        mod.write_phase_file(attempt, 1, {"phase": "request"})
    with pytest.raises(mod.Refusal):
        mod.write_phase_file(attempt, 2, {"phase": "run-command", "command": "whoami"})
    with pytest.raises(mod.Refusal):
        mod.validate_phase_message({"phase": "request", "text": "Search my files for alpha"}, 1)

def test_mailbox_writer_rejects_unowned_attempt_identity(mod, tmp_path):
    attempt = tmp_path / "attempt"
    (attempt / "mailbox").mkdir(parents=True)
    mod._write_exclusive(attempt / "bootstrap.json", {"schema": "unowned", "attempt_id": "other"})
    with pytest.raises(mod.Refusal):
        mod.write_phase_file(attempt, 1, {"phase": "request"})

def test_idle_timeout_closes_owned_child_stdin_and_records_eof(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, limits=mod.Limits(startup_timeout_s=1.0, idle_timeout_s=0.08,
        total_timeout_s=2.0, response_timeout_s=0.5, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    wait_event(supervisor.run_root / "case" / "events.jsonl", lambda e: e.get("event") == "prepared")
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "IDLE_TIMEOUT"
    events = [json.loads(line) for line in (supervisor.run_root / "case" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("child_output", {}).get("status") == "FAKE_EOF" for e in events)
    assert not seen.exists()
    assert result["value"]["cleanup"]["release_receipt_path"] == str(supervisor.image_root / "release-receipt.json")
    assert result["value"]["cleanup"]["release_receipt"]["status"] == "SESSION_RELEASED"

def test_malformed_phase_fails_closed_without_forwarding(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path)
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    write_raw(attempt, 1, b'{"phase":')
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "INVALID_MAILBOX_MESSAGE"
    assert not seen.exists()
    events = [json.loads(line) for line in (attempt / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("child_output", {}).get("status") == "FAKE_EOF" for e in events)

def test_mailbox_mutation_between_read_and_receipt_move_is_not_forwarded(mod, tmp_path, monkeypatch):
    supervisor, seen = fake_supervisor(mod, tmp_path)
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mailbox_file = mod.write_phase_file(attempt, 1, {"phase": "request"})
    original_rename = mod.os.rename
    def mutate_then_rename(source, destination):
        if Path(source) == mailbox_file:
            mailbox_file.write_text('{"phase":"request","command":"whoami"}\n', encoding="utf-8")
        return original_rename(source, destination)
    monkeypatch.setattr(mod.os, "rename", mutate_then_rename)
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "INVALID_MAILBOX_MESSAGE"
    assert result["value"]["inputs_forwarded"] == 0
    assert not seen.exists()

def test_one_fixed_request_then_idle_eof_never_reads_supervisor_stdin(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path)
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
               e.get("child_output", {}).get("phase") == "request-result")
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "PHASE_DEADLINE_TIMEOUT"
    assert seen.read_text(encoding="utf-8").splitlines() == ['{"phase": "request"}']
    output = result["value"]["child_outputs"]
    assert any(x.get("phase") == "request-result" for x in output)
    assert result["value"]["inputs_forwarded"] == 1

def test_duplicate_old_sequence_stops_and_does_not_replay(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, limits=mod.Limits(startup_timeout_s=1.0, idle_timeout_s=0.4,
        total_timeout_s=2.0, response_timeout_s=0.5, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
               e.get("child_output", {}).get("phase") == "request-result")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "UNEXPECTED_MAILBOX_FILE"
    assert seen.read_text(encoding="utf-8").splitlines() == ['{"phase": "request"}']

def test_child_refusal_is_recorded_and_no_later_phase_is_sent(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, mode="refuse")
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "CHILD_REFUSED"
    assert seen.read_text(encoding="utf-8").splitlines() == ['{"phase": "request"}']

def test_startup_timeout_sends_eof_and_records_owned_child_exit(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, mode="startup-delay", limits=mod.Limits(
        startup_timeout_s=0.05, idle_timeout_s=0.1, total_timeout_s=2.0,
        response_timeout_s=0.1, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "STARTUP_TIMEOUT"
    assert result["value"]["cleanup"]["termination"] == "GRACEFUL_EOF"
    assert result["value"]["cleanup"]["child_exit_code"] == 0
    assert not seen.exists()

def test_child_response_timeout_sends_eof_without_replaying_phase(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, mode="never-reply", limits=mod.Limits(
        startup_timeout_s=1.0, idle_timeout_s=0.4, total_timeout_s=2.0,
        response_timeout_s=0.08, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "CHILD_RESPONSE_TIMEOUT"
    assert seen.read_text(encoding="utf-8").splitlines() == ['{"phase": "request"}']

def test_attestation_binds_exact_latest_child_frame(mod):
    latest = {"phase": "request-result", "sha256": "a" * 64, "captured_monotonic_ns": 123}
    good = {"phase": "result-attestation", "frame_sha256": "a" * 64,
            "observed_ns": 123, "review_point": [1200, 100], "target": "alpha.txt",
            "root_id": "854d09dc768949bfa8ef03369d5ba528"}
    mod.validate_attestation_frame(good, latest, "request-result")
    stale = dict(good, frame_sha256="b" * 64)
    with pytest.raises(mod.Refusal):
        mod.validate_attestation_frame(stale, latest, "request-result")

def test_fake_consent_sequence_preserves_receipts_and_eof_release(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, limits=mod.Limits(startup_timeout_s=1.0, idle_timeout_s=1.0,
        total_timeout_s=4.0, response_timeout_s=1.0, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    result_event = wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
                              e.get("child_output", {}).get("phase") == "request-result")
    result_frame = result_event["child_output"]
    mod.write_phase_file(attempt, 2, {"phase": "result-attestation", "frame_sha256": result_frame["sha256"],
        "observed_ns": result_frame["captured_monotonic_ns"], "review_point": [1200, 100],
        "target": "alpha.txt", "root_id": "854d09dc768949bfa8ef03369d5ba528"})
    review_event = wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
                              e.get("child_output", {}).get("phase") == "review-dialog")
    review_frame = review_event["child_output"]
    geometry = {"screen": [1280, 800], "checkbox": [876, 536], "continue": [1050, 700],
                "cancel": [1200, 780], "crop_box": [854, 516, 875, 538]}
    mod.write_phase_file(attempt, 3, {"phase": "review-attestation", "frame_sha256": review_frame["sha256"],
        "observed_ns": review_frame["captured_monotonic_ns"], "target": "alpha.txt",
        "root_id": "854d09dc768949bfa8ef03369d5ba528", "read_only": True,
        "checkbox_unchecked": True, "effect": mod.EFFECT, "geometry": geometry})
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE"
    assert result["value"]["inputs_forwarded"] == 3
    assert result["value"]["installed_acceptance"] == "NOT_CHECKED"
    assert len(result["value"]["verified_images"]) == 3
    assert result["value"]["cleanup"]["release_receipt"]["session_unlocked"] is True
    assert len(seen.read_text(encoding="utf-8").splitlines()) == 3

def test_bad_completion_receipt_is_not_credited(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, mode="bad-completion", limits=mod.Limits(
        startup_timeout_s=1.0, idle_timeout_s=1.0, total_timeout_s=4.0,
        response_timeout_s=1.0, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    result_frame = wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
                             e.get("child_output", {}).get("phase") == "request-result")["child_output"]
    mod.write_phase_file(attempt, 2, {"phase": "result-attestation", "frame_sha256": result_frame["sha256"],
        "observed_ns": result_frame["captured_monotonic_ns"], "review_point": [1200, 100],
        "target": "alpha.txt", "root_id": "854d09dc768949bfa8ef03369d5ba528"})
    review_frame = wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
                              e.get("child_output", {}).get("phase") == "review-dialog")["child_output"]
    geometry = {"screen": [1280, 800], "checkbox": [876, 536], "continue": [1050, 700],
                "cancel": [1200, 780], "crop_box": [854, 516, 875, 538]}
    mod.write_phase_file(attempt, 3, {"phase": "review-attestation", "frame_sha256": review_frame["sha256"],
        "observed_ns": review_frame["captured_monotonic_ns"], "target": "alpha.txt",
        "root_id": "854d09dc768949bfa8ef03369d5ba528", "read_only": True,
        "checkbox_unchecked": True, "effect": mod.EFFECT, "geometry": geometry})
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "COMPLETION_RECEIPT_REFUSED"
    assert result["value"]["installed_acceptance"] == "NOT_CHECKED"
    assert result["value"]["cleanup"]["release_receipt"]["session_unlocked"] is True

def test_stale_frame_attestation_is_never_forwarded(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, limits=mod.Limits(startup_timeout_s=1.0, idle_timeout_s=0.4,
        total_timeout_s=2.0, response_timeout_s=0.5, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
               e.get("child_output", {}).get("phase") == "request-result")
    mod.write_phase_file(attempt, 2, {"phase": "result-attestation", "frame_sha256": "b" * 64,
        "observed_ns": 123, "review_point": [1200, 100], "target": "alpha.txt",
        "root_id": "854d09dc768949bfa8ef03369d5ba528"})
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "INVALID_MAILBOX_MESSAGE"
    assert result["value"]["inputs_forwarded"] == 1
    assert seen.read_text(encoding="utf-8").splitlines() == ['{"phase": "request"}']

def test_observed_cancel_path_is_one_terminal_bounded_phase(mod, tmp_path):
    supervisor, seen = fake_supervisor(mod, tmp_path, limits=mod.Limits(startup_timeout_s=1.0, idle_timeout_s=1.0,
        total_timeout_s=4.0, response_timeout_s=1.0, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = run_thread(supervisor)
    attempt = supervisor.run_root / "case"
    wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    result_event = wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
                              e.get("child_output", {}).get("phase") == "request-result")
    result_frame = result_event["child_output"]
    mod.write_phase_file(attempt, 2, {"phase": "result-attestation", "frame_sha256": result_frame["sha256"],
        "observed_ns": result_frame["captured_monotonic_ns"], "review_point": [1200, 100],
        "target": "alpha.txt", "root_id": "854d09dc768949bfa8ef03369d5ba528"})
    review_event = wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
                              e.get("child_output", {}).get("phase") == "review-dialog")
    review_frame = review_event["child_output"]
    geometry = {"screen": [1280, 800], "checkbox": [876, 536], "continue": [1050, 700],
                "cancel": [1200, 780], "crop_box": [854, 516, 875, 538]}
    mod.write_phase_file(attempt, 3, {"phase": "cancel", "frame_sha256": review_frame["sha256"],
        "point": geometry["cancel"], "geometry": geometry})
    thread.join(2.0)
    assert not thread.is_alive() and "value" in result and "value" not in error
    assert result["value"]["status"] == "CANCELLED"
    assert result["value"]["inputs_forwarded"] == 3
    assert result["value"]["installed_acceptance"] == "NOT_CHECKED"
    assert result["value"]["cleanup"]["release_receipt"]["session_unlocked"] is True
    assert len(seen.read_text(encoding="utf-8").splitlines()) == 3

def test_fixed_child_spawn_has_no_window_no_shell_and_exact_cli_pin(mod, monkeypatch):
    captured = {}
    class Dummy:
        pass
    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return Dummy()
    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(mod, "_preflight_fixed_sources", lambda: None)
    mod.spawn_fixed_child()
    assert captured["argv"] == [sys.executable, "-B", str(mod.FIXED_CLI_PATH), "--live-input",
                                "--confirm-vm-uuid", mod.EFI_UUID]
    assert captured["kwargs"]["stdin"] == mod.subprocess.PIPE
    assert captured["kwargs"]["stdout"] == mod.subprocess.PIPE
    assert captured["kwargs"]["stderr"] == mod.subprocess.STDOUT
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["creationflags"] == mod.CREATE_NO_WINDOW

def test_existing_candidate_evidence_refuses_before_child_spawn(mod, monkeypatch, tmp_path):
    parent = tmp_path / "guarded-parent"
    parent.mkdir()
    existing = parent / "existing-output"
    existing.mkdir()
    assert getattr(mod, "FIXED_OUTPUTS", None) is not None, "fixed output paths must be preflighted before child launch"
    assert getattr(mod, "REQUIRED_OUTPUT_PARENTS", None) is not None, "fixed evidence parents must be preflighted"
    monkeypatch.setattr(mod, "FIXED_OUTPUTS", (existing,))
    monkeypatch.setattr(mod, "REQUIRED_OUTPUT_PARENTS", (parent,))
    called = []
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: called.append((a, k)))
    with pytest.raises(mod.Refusal):
        mod.spawn_fixed_child()
    assert called == []

def test_fixed_phase_times_match_pinned_operator_source(mod):
    op_path = mod.FIXED_OPERATOR_PATH
    if not op_path.is_file():
        pytest.skip("pinned operator source not present in offline test environment")
    assert mod.sha256_file(op_path) == mod.FIXED_OPERATOR_SHA256
    source = op_path.read_text(encoding="utf-8")
    assert "PROPOSAL_NS = 60_000_000_000" in source
    assert "CHECKBOX_CUTOFF_NS = 30_000_000_000" in source
    assert "CONTINUE_CUTOFF_NS = 34_000_000_000" in source
    assert "HARD_DEADLINE_NS = 50_000_000_000" in source
    assert "MIN_CONTINUE_MARGIN_NS = 16_000_000_000" in source

def test_production_entrypoint_has_no_child_command_or_input_flag(mod):
    with pytest.raises(SystemExit):
        mod._main(["--attempt-id", "case", "--child-command", "whoami"])

def test_frame_response_requires_one_hash_verified_current_image(mod, tmp_path):
    with pytest.raises(mod.Refusal):
        mod._response_phase({"status": "FRAME_READY_FOR_MANUAL_INSPECTION", "phase": "request-result",
            "captured_monotonic_ns": 100, "origin_enter_start_monotonic_ns": 100,
            "proposal_deadline_monotonic_ns": 60_000_000_100}, "request-result", tmp_path)

def test_operator_source_pin_is_fixed_and_checked_before_spawn(mod, monkeypatch):
    assert str(getattr(mod, "FIXED_OPERATOR_PATH", "")).endswith("efi-fixed-phase-session-luna-2003\\fixed_phase_operator.py")
    assert getattr(mod, "FIXED_OPERATOR_SHA256", None) == "586cfea0dc9bdd3607a8a16847aa316d55eca2a552746f89c6baa5a7b5fffc4a"
    called = []
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: called.append((a, k)))
    monkeypatch.setattr(mod, "FIXED_OPERATOR_SHA256", "0" * 64)
    with pytest.raises(mod.Refusal):
        mod.spawn_fixed_child()
    assert called == []

def test_all_fixed_cutoffs_and_margin_are_preserved(mod):
    origin = 1_000_000_000
    deadline = origin + 60_000_000_000
    mod._check_send_window("result-attestation", origin, deadline, origin + 29_000_000_000)
    with pytest.raises(mod.Refusal):
        mod._check_send_window("result-attestation", origin, deadline, origin + 30_000_000_000)
    mod._check_send_window("review-attestation", origin, deadline, origin + 29_000_000_000)
    with pytest.raises(mod.Refusal):
        mod._check_send_window("review-attestation", origin, deadline, origin + 30_000_000_000)
    mod._check_send_window("cancel", origin, deadline, origin + 39_000_000_000)
    with pytest.raises(mod.Refusal):
        mod._check_send_window("cancel", origin, deadline, origin + 40_000_000_000)

