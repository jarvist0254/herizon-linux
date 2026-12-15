"""HZ-065 against the real PyRe library (not a stand-in).

The point of these tests is attribution: a green admission result must be provably
produced by ``pyre.host_admission.can_admit_host``, and a refused one must carry
PyRe's own reason string.  If PyRe is absent on a machine, every path must land on
``NOT_CHECKED``/``UNVERIFIED`` and be unable to render as PASS.
"""
from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from li.resources.pyre_contract import (
    CheckpointBridge,
    HostAdmissionBridge,
    PyreUnavailable,
    ReconciliationBridge,
    pyre_presence,
    resolve_source_root,
)
from li.hz.availability import AvailabilityState
from li.hz.receipt import VerificationOutcome

PRESENCE = pyre_presence()
needs_pyre = pytest.mark.skipif(
    not PRESENCE.available,
    reason=f"PyRe not importable here: {PRESENCE.reason}",
)


def test_presence_is_measured_not_assumed():
    assert isinstance(PRESENCE.importable, bool)
    assert PRESENCE.reason, "an absent verdict must still say why"
    if PRESENCE.available:
        assert PRESENCE.version and PRESENCE.source_root
        assert os.path.isdir(PRESENCE.source_root)
        assert set(PRESENCE.modules) == {"host_admission", "checkpoint", "reconciliation"}
    else:
        assert resolve_source_root() in (None, PRESENCE.source_root)


@needs_pyre
def test_admission_is_decided_by_pyre_itself():
    bridge = HostAdmissionBridge()
    verdict = bridge.admit(ram_reservation_bytes=1024**2, disk_floor_bytes=0)
    assert verdict.decided_by.startswith("pyre.host_admission.can_admit_host@")
    assert PRESENCE.version in verdict.decided_by
    assert verdict.snapshot.get("schema") == "pyre_host_admission_snapshot/v1"
    assert verdict.snapshot_digest.startswith("sha256:")
    assert verdict.allowed is True
    assert verdict.may_launch_model is True
    # PyRe's own vocabulary, not ours
    assert verdict.reason_code == "ADMITTED"


@needs_pyre
def test_an_unmeasured_axis_cannot_be_demanded(tmp_path: Path):
    """A None measurement against a positive floor reads as a capacity refusal.

    That is the shape of a false FAIL, so the bridge refuses to compose it.
    """
    bridge = HostAdmissionBridge()
    with pytest.raises(ValueError):
        bridge.admit(disk_floor_bytes=2 * 1024**3)
    with pytest.raises(ValueError):
        bridge.admit(disk_reservation_bytes=1024**3)
    # negative control: naming the path makes the same demand measurable
    verdict = bridge.admit(disk_path=str(tmp_path), disk_floor_bytes=1024**3)
    assert verdict.snapshot.get("free_disk_bytes") is not None
    assert verdict.reason_code == "ADMITTED"


@needs_pyre
def test_an_impossible_reservation_is_refused_by_pyre():
    bridge = HostAdmissionBridge()
    snap = bridge.snapshot()
    free = snap.free_ram_bytes
    assert isinstance(free, int) and free > 0, "no measured RAM to reason about"
    verdict = bridge.admit(
        ram_reservation_bytes=free + 1024**3,
        disk_floor_bytes=0,
    )
    assert verdict.allowed is False
    assert verdict.may_launch_model is False, "a refused admission must never allow a launch"
    assert verdict.state is AvailabilityState.UNAVAILABLE
    assert verdict.reason_code == "FREE_RAM_INSUFFICIENT", (
        f"expected PyRe's own RAM code, got {verdict.reason_code}"
    )
    assert verdict.fault is not None
    assert verdict.fault.code == "HZ_RESOURCE_" + verdict.reason_code
    assert verdict.fault.safe_to_retry is False, (
        "a refusal may not advertise an unchanged re-issue"
    )
    # §13: capacity is transient, and that is a wire property, not prose.
    assert verdict.failure_class == "capacity"
    assert verdict.transient is True
    assert verdict.may_fall_through is True
    assert verdict.to_public_dict()["may_fall_through"] is True


@needs_pyre
def test_disk_floor_refusal_names_the_disk_not_the_memory(tmp_path: Path):
    bridge = HostAdmissionBridge()
    verdict = bridge.admit(
        disk_path=str(tmp_path),
        disk_floor_bytes=10**15,
    )
    assert verdict.allowed is False
    assert "DISK" in verdict.reason_code, (
        f"a disk shortfall must not be reported as a RAM shortfall: {verdict.reason_code}"
    )


@needs_pyre
def test_the_two_refusal_axes_stay_distinguishable_on_the_wire():
    """Capacity refusal vs an unchecked measurement are different answers."""
    capacity = HostAdmissionBridge().admit(
        ram_reservation_bytes=10**15, disk_floor_bytes=0
    )
    os.environ["HERIZON_PYRE_OFF"] = "1"
    try:
        absent = HostAdmissionBridge()
        unchecked_verdict = absent.admit()
    finally:
        os.environ.pop("HERIZON_PYRE_OFF", None)
    assert capacity.state is AvailabilityState.UNAVAILABLE
    assert capacity.may_fall_through is True
    assert unchecked_verdict.state is AvailabilityState.NOT_CHECKED
    assert unchecked_verdict.allowed is False
    assert unchecked_verdict.reason_code == "HZ_MEASUREMENT_ABSENT"
    assert unchecked_verdict.decided_by == "absent"
    assert unchecked_verdict.failure_class == "unchecked"
    # An unchecked answer is neither terminal nor fall-through-able: nothing downstream
    # may consume a result that was never produced.
    assert unchecked_verdict.may_fall_through is False
    assert absent.presence.available is False
    # negative control: with the library back, the same call is decided again
    assert HostAdmissionBridge().admit(disk_floor_bytes=0).decided_by.startswith("pyre.")


@needs_pyre
def test_not_checked_admission_cannot_render_as_pass(tmp_path: Path):
    os.environ["HERIZON_PYRE_OFF"] = "1"
    try:
        verdict = HostAdmissionBridge().admit()
    finally:
        os.environ.pop("HERIZON_PYRE_OFF", None)
    payload = verdict.to_public_dict()
    assert payload["allowed"] is False
    assert payload["may_launch_model"] is False
    assert payload["state"] == "NOT_CHECKED"
    assert "PASS" not in dataclasses.asdict(verdict).__repr__()


@needs_pyre
def test_demanding_pyre_raises_instead_of_degrading_silently(monkeypatch):
    monkeypatch.setenv("HERIZON_PYRE_OFF", "1")
    with pytest.raises(PyreUnavailable):
        HostAdmissionBridge(require_pyre=True).admit()


@needs_pyre
def test_recovery_class_map_covers_pydre_enum_completely():
    """Same drift rule as the broker vocabulary: the consumer must track the producer.

    ``pyre.reconciliation.RecoveryClass`` is read live from the library.  A class that
    appears upstream and is missing from our map would silently default, which is how a
    wrong-but-plausible verification reaches an operator.
    """
    from li.resources.pyre_contract import _RECOVERY_TO_VERIFICATION, _import

    recovery_class = _import("pyre.reconciliation").RecoveryClass
    upstream = {member.value for member in recovery_class}
    unmapped = upstream - set(_RECOVERY_TO_VERIFICATION)
    assert not unmapped, f"PyRe recovery classes with no mapping: {sorted(unmapped)}"
    stale = set(_RECOVERY_TO_VERIFICATION) - upstream
    assert not stale, f"our map names recovery classes PyRe no longer emits: {sorted(stale)}"
    for value in upstream:
        assert _RECOVERY_TO_VERIFICATION[value] in set(VerificationOutcome)


@needs_pyre
def test_completed_work_is_the_only_pass():
    """PyRe's ledger vocabulary is uppercase (RUNNING/RECOVERING/COMPLETED/CANCELLED).

    Read from ``pyre/reconciliation.py`` rather than assumed: a lowercase
    ``ledger_state`` is simply not a terminal state to PyRe, which is exactly the
    kind of silent mismatch this binding exists to avoid.
    """
    bridge = ReconciliationBridge()
    full = {
        "ledger_state": "COMPLETED",
        "process_state": "exited",
        "completion_receipt_present": True,
        "terminal_receipt_present": True,
        "checkpoint_manifest_valid": True,
        "output_manifest_present": True,
        "output_manifest_complete": True,
        "lease_identity_matches": True,
        "cancellation_requested": False,
        "forced_intent_present": False,
    }
    verdict = bridge.classify(full)
    assert verdict.decided_by.startswith("pyre.reconciliation.classify_attempt@")
    assert verdict.recovery_class == "completed"
    assert verdict.reason == "TERMINAL_STATE_PLUS_COMPLETE_OUTPUT_MANIFEST"
    assert verdict.verification is VerificationOutcome.PASS
    assert verdict.terminal is True
    assert verdict.foreign_owner is False

    # negative control: an incomplete output manifest must not stay a PASS
    degraded = dict(full)
    degraded["output_manifest_complete"] = False
    second = bridge.classify(degraded)
    assert second.recovery_class != "completed"
    assert second.verification is not VerificationOutcome.PASS, (
        "a completed verdict survived removing the completion evidence"
    )

    # and the lowercase form is a different answer, proving the vocabulary is load-bearing
    lowercase = dict(full)
    lowercase["ledger_state"] = "completed"
    assert bridge.classify(lowercase).recovery_class != "completed"


@needs_pyre
def test_a_foreign_lease_is_authority_not_capacity():
    bridge = ReconciliationBridge()
    verdict = bridge.classify(
        {
            "ledger_state": "RUNNING",
            "process_state": "running",
            "completion_receipt_present": False,
            "terminal_receipt_present": False,
            "checkpoint_manifest_valid": False,
            "output_manifest_present": False,
            "output_manifest_complete": False,
            "lease_identity_matches": False,
            "cancellation_requested": False,
            "forced_intent_present": False,
        }
    )
    assert verdict.recovery_class == "orphan_or_foreign"
    assert verdict.reason == "LEASE_IDENTITY_DOES_NOT_MATCH"
    assert verdict.foreign_owner is True
    assert verdict.verification is VerificationOutcome.FAIL
    # §13: an authority refusal terminates.  A caller reading only this verdict must
    # not be able to treat it as a retryable capacity answer.
    assert verdict.terminal is True
    assert verdict.to_public_dict()["foreign_owner"] is True


@needs_pyre
def test_a_cancelled_run_is_terminal_and_never_resumable():
    bridge = ReconciliationBridge()
    verdict = bridge.classify(
        {
            "ledger_state": "CANCELLED",
            "process_state": "stopped",
            "completion_receipt_present": False,
            "terminal_receipt_present": True,
            "checkpoint_manifest_valid": True,
            "output_manifest_present": False,
            "output_manifest_complete": None,
            "lease_identity_matches": True,
            "cancellation_requested": True,
            "forced_intent_present": False,
        }
    )
    assert verdict.recovery_class == "cancelled"
    assert verdict.verification is VerificationOutcome.FAIL
    assert verdict.terminal is True
    assert verdict.recovery_class != "resumable"


@needs_pyre
def test_reconciliation_refuses_a_partial_observation_set():
    """An omitted observation must not be defaulted — that is a skipped fixture."""
    bridge = ReconciliationBridge()
    with pytest.raises(ValueError):
        bridge.classify({"ledger_state": "completed", "process_state": "exited"})
    with pytest.raises(ValueError):
        bridge.classify({"invented_field": True})


@needs_pyre
def test_checkpoint_runs_the_effect_exactly_once(tmp_path: Path):
    bridge = CheckpointBridge(tmp_path / "ckpt", workload_identity="hz065-probe")
    assert bridge.bound is True
    runs: list[int] = []

    value, ran = bridge.run_once("task-A", lambda: runs.append(1) or "effect-result")
    assert ran is True and value == "effect-result"
    assert len(runs) == 1

    second_value, second_ran = bridge.run_once("task-A", lambda: runs.append(1) or "again")
    assert second_ran is False, "the effect ran twice for one task id"
    assert len(runs) == 1
    assert "task-A" in bridge.completed()

    pending = bridge.pending([{"id": "task-A"}, {"id": "task-B"}], lambda row: row["id"])
    assert [row["id"] for row in pending] == ["task-B"]


@needs_pyre
def test_checkpoint_survives_a_reopened_store(tmp_path: Path):
    """Measured PyRe semantics: a completed id replays as ``(None, False)``."""
    root = tmp_path / "ckpt2"
    first = CheckpointBridge(root, workload_identity="hz065-reopen")
    value, ran = first.run_once("only-once", lambda: "v")
    assert (value, ran) == ("v", True)

    reopened = CheckpointBridge(root, workload_identity="hz065-reopen")
    def boom() -> str:  # must never be called across a store reopen
        raise AssertionError("the effect re-ran after a store reopen")

    replayed_value, replayed_ran = reopened.run_once("only-once", boom)
    assert replayed_ran is False
    assert replayed_value is None, "PyRe returns None for a completed id, not a re-run"
    assert "only-once" in reopened.completed()


def test_source_root_resolution_prefers_the_override(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HERIZON_PYRE_SRC", str(tmp_path))
    assert resolve_source_root() == str(tmp_path)
    monkeypatch.setenv("HERIZON_PYRE_SRC", str(tmp_path / "nowhere"))
    assert resolve_source_root() is None
