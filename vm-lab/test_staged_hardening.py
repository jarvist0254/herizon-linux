from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import sys

import pytest
import test_persistent_stdin_supervisor as base

LEAF = Path(__file__).parent
SUPERVISOR_PATH = LEAF / "persistent_stdin_supervisor.py"

@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("staged_persistent_stdin_supervisor", SUPERVISOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

@pytest.mark.parametrize("field", [
    "startup_timeout_s", "idle_timeout_s", "total_timeout_s",
    "response_timeout_s", "release_grace_s", "poll_interval_s",
])
@pytest.mark.parametrize("nonfinite", [math.nan, math.inf, -math.inf])
def test_every_nonfinite_limit_is_rejected(mod, field, nonfinite):
    with pytest.raises(ValueError):
        mod.Limits(**{field: nonfinite})

@pytest.mark.parametrize("protocol_status", [
    "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE", "IDLE_TIMEOUT", "CANCELLED",
])
def test_clean_terminal_protocol_status_requires_verified_release(mod, protocol_status):
    clean = {"stdin_eof_sent": True, "termination": "GRACEFUL_EOF", "child_exit_code": 0,
             "release_receipt": {"status": "SESSION_RELEASED", "session_unlocked": True}}
    rejected = {**clean, "child_exit_code": 7}
    assert mod._terminal_status(protocol_status, clean) == protocol_status
    assert mod._terminal_status(protocol_status, rejected) == "CLEANUP_FAILED"
    assert mod._terminal_status(protocol_status, {**clean, "release_receipt": None}) == "CLEANUP_FAILED"
    assert mod._terminal_status(protocol_status, {**clean, "release_receipt": {"status": "RELEASE_RECEIPT_UNREADABLE"}}) == "CLEANUP_FAILED"
    assert mod._terminal_status(protocol_status, {**clean, "release_receipt": {"status": "SESSION_RELEASED"}}) == "CLEANUP_FAILED"
    assert mod._terminal_status(protocol_status, {**clean, "release_receipt": {"status": "SESSION_RELEASED", "session_unlocked": False}}) == "CLEANUP_FAILED"
    assert mod._terminal_status(protocol_status, {**clean, "termination": "OWNED_CHILD_TERMINATE"}) == "CLEANUP_FAILED"
    assert mod._terminal_status(protocol_status, {"stdin_eof_sent": False, "termination": "NO_CHILD"}) == "CLEANUP_FAILED"


def _start_success_sequence(monkeypatch, mod, tmp_path, mode):
    monkeypatch.setattr(base, "FAKE_CHILD", LEAF / "fake_child_adversarial.py")
    supervisor, _ = base.fake_supervisor(mod, tmp_path, mode=mode, limits=mod.Limits(
        startup_timeout_s=1.0, idle_timeout_s=1.0, total_timeout_s=4.0,
        response_timeout_s=1.0, release_grace_s=0.8, poll_interval_s=0.01))
    thread, result, error = base.run_thread(supervisor)
    attempt = supervisor.run_root / supervisor.attempt_id
    base.wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "prepared")
    mod.write_phase_file(attempt, 1, {"phase": "request"})
    result_frame = base.wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
        e.get("child_output", {}).get("phase") == "request-result")["child_output"]
    mod.write_phase_file(attempt, 2, {"phase": "result-attestation", "frame_sha256": result_frame["sha256"],
        "observed_ns": result_frame["captured_monotonic_ns"], "review_point": [1200, 100],
        "target": "alpha.txt", "root_id": "854d09dc768949bfa8ef03369d5ba528"})
    review_frame = base.wait_event(attempt / "events.jsonl", lambda e: e.get("event") == "child-output" and
        e.get("child_output", {}).get("phase") == "review-dialog")["child_output"]
    geometry = {"screen": [1280, 800], "checkbox": [876, 536], "continue": [1050, 700],
        "cancel": [1200, 780], "crop_box": [854, 516, 875, 538]}
    mod.write_phase_file(attempt, 3, {"phase": "review-attestation", "frame_sha256": review_frame["sha256"],
        "observed_ns": review_frame["captured_monotonic_ns"], "target": "alpha.txt",
        "root_id": "854d09dc768949bfa8ef03369d5ba528", "read_only": True,
        "checkbox_unchecked": True, "effect": mod.EFFECT, "geometry": geometry})
    thread.join(3.0)
    return attempt, thread, result, error

@pytest.mark.parametrize(("mode", "expected_exit", "receipt"), [
    ("release-missing", 0, None),
    ("release-false", 0, {"status": "SESSION_RELEASED", "session_unlocked": False}),
    ("exit-nonzero", 7, {"status": "SESSION_RELEASED", "session_unlocked": True}),
])
def test_protocol_success_is_separate_from_cleanup_failure(mod, tmp_path, monkeypatch, mode, expected_exit, receipt):
    attempt, thread, result, error = _start_success_sequence(monkeypatch, mod, tmp_path, mode)
    assert not thread.is_alive() and "value" in result and "value" not in error
    observed = result["value"]
    assert observed["protocol_status"] == "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE"
    assert observed["status"] == "CLEANUP_FAILED"
    assert observed["cleanup"]["child_exit_code"] == expected_exit
    assert observed["cleanup"]["release_receipt"] == receipt
    assert (attempt / "result.json").is_file()


def test_final_drain_failure_keeps_structured_result_and_cleanup_evidence(mod, tmp_path, monkeypatch):
    attempt, thread, result, error = _start_success_sequence(monkeypatch, mod, tmp_path, "bad-final-image")
    assert not thread.is_alive() and "value" in result and "value" not in error
    observed = result["value"]
    assert observed["protocol_status"] == "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE"
    assert observed["status"] == "CLEANUP_FAILED"
    assert observed["cleanup"]["cleanup_errors"]
    assert any(item["operation"] == "final_output_drain" for item in observed["cleanup"]["cleanup_errors"])
    persisted = mod.json.loads((attempt / "result.json").read_text(encoding="utf-8"))
    assert persisted == observed
    assert any(event.get("event") == "cleanup-error" for event in
               [mod.json.loads(line) for line in (attempt / "events.jsonl").read_text(encoding="utf-8").splitlines()])


def test_unreadable_release_receipt_keeps_raw_receipt_and_marks_cleanup_failure(mod, tmp_path, monkeypatch):
    attempt, thread, result, error = _start_success_sequence(monkeypatch, mod, tmp_path, "release-error")
    assert not thread.is_alive() and "value" in result and "value" not in error
    observed = result["value"]
    assert observed["status"] == "CLEANUP_FAILED"
    assert observed["protocol_status"] == "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE"
    receipt_path = Path(observed["cleanup"]["release_receipt_path"])
    assert receipt_path.read_text(encoding="utf-8") == "{invalid-json"
    assert observed["cleanup"]["release_receipt"] == {"status": "RELEASE_RECEIPT_UNREADABLE"}
    assert any(item["operation"] == "release_receipt_read" for item in observed["cleanup"]["cleanup_errors"])
    assert (attempt / "result.json").is_file()
