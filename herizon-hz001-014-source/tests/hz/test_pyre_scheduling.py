"""HZ-065 — PyRe scheduling: measured admission, estate lease, receipts, recovery.

Every test is offline and deterministic, writes only under ``tmp_path``, launches
nothing, loads no model, and never touches an inherited lane path.  Each meaningful
assertion is paired with a discriminating negative control: the same code fed the
input that must *fail*, so a green run cannot be vacuous.

The verdicts this file produces are ``PASS`` for contract behavior it observes and
``NOT_CHECKED`` for anything about physical hardware — see
``test_real_gpu_telemetry_is_read_only_when_authorized_and_present``.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from li.hz.availability import AVAILABILITY_STATES, AvailabilityState
from li.hz.receipt import ActionReceipt, VerificationOutcome
from li.hz.values import canonical_digest
from li.resources import (
    ADMISSION_RULES,
    ALLOWED_NEXT_EVENTS,
    CPU_MIN_CORES,
    CPU_MIN_THREADS,
    FAILURE_CLASS_AUTHORITY,
    FAILURE_CLASS_BY_STATE,
    FAILURE_CLASS_CAPACITY,
    GPU_ESTATE_RULE,
    LEGAL_TASK_HISTORIES,
    NVIDIA_SMI_ARGS,
    PROTECTED_LANE_SEGMENTS,
    PYRE_REASON_CODES,
    TERMINAL_REASON_RESOURCE_CONTENTION,
    AbsentMeasurementSource,
    Admission,
    AdmissionRequest,
    CheckpointConflictError,
    CheckpointJournal,
    CheckpointRecord,
    GpuLeaseLedger,
    HostMeasurement,
    InjectedMeasurement,
    LeaseOutcome,
    LeaseRefusalError,
    MeasurementRequiredError,
    ModelResidency,
    PassNotRenderableError,
    Placement,
    PyreSchedulingAdapter,
    RequesterAuthority,
    UnitOutcome,
    evaluate_admission,
    file_digest,
    journal_digest,
    may_render_pass,
    nvidia_smi_measurement,
    pyre_import_status,
    render_pass,
    render_status,
)

MB = 1024 * 1024
GI = 1024**3
FROZEN = "2026-09-24T00:00:00+00:00"

#: The PyRe release source this contract was read from (read-only, never modified).
PYRE_SOURCE = Path(r"E:\JE_Horizon\pyre\pyre-release-source\src\pyre")
ADMISSION_SOURCE = Path(__file__).resolve().parents[2] / "li" / "resources" / "admission.py"


# --------------------------------------------------------------------------
# helpers and fixtures (local to this lane; tests/hz/conftest.py is root-owned)
# --------------------------------------------------------------------------
class Clock:
    """A hand-driven clock: time moves only when a test says so."""

    def __init__(self, start: str = FROZEN) -> None:
        self.now = start

    def __call__(self) -> str:
        return self.now

    def advance(self, seconds: int) -> None:
        base = datetime.fromisoformat(self.now.replace("Z", "+00:00"))
        self.now = (base + timedelta(seconds=seconds)).isoformat()


@pytest.fixture()
def clock() -> Clock:
    return Clock()


class SpyRunner:
    """A stand-in for ``subprocess.run`` so no test spawns ``nvidia-smi``."""

    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))

        class Done:
            pass

        completed = Done()
        completed.stdout = self.stdout
        completed.stderr = ""
        completed.returncode = self.returncode
        return completed


def gpu_request(**kw) -> AdmissionRequest:
    kw.setdefault("cpu_threads", 4)
    kw.setdefault("ram_bytes", 2 * GI)
    kw.setdefault("vram_bytes", 4 * GI)
    kw.setdefault("disk_bytes", 1 * GI)
    kw.setdefault("transfer_bytes", 256 * MB)
    kw.setdefault("batch", 8)
    kw.setdefault("task_id", "task-gpu-1")
    return AdmissionRequest(**kw)


def text_request(**kw) -> AdmissionRequest:
    kw.setdefault("cpu_threads", 2)
    kw.setdefault("ram_bytes", 256 * MB)
    kw.setdefault("vram_bytes", 0)
    kw.setdefault("disk_bytes", 0)
    kw.setdefault("transfer_bytes", 0)
    kw.setdefault("batch", 1)
    kw.setdefault("task_id", "task-text-1")
    return AdmissionRequest(**kw)


def host(**kw) -> HostMeasurement:
    """A *fixture-supplied* measured record — these numbers describe nothing
    about this machine and must never be reported as a hardware measurement."""
    kw.setdefault("measured", True)
    kw.setdefault("instrument", "fixture-hz065")
    kw.setdefault("observed_at", FROZEN)
    kw.setdefault("cpu_cores", 8)
    kw.setdefault("cpu_threads", 16)
    kw.setdefault("free_ram_bytes", 24 * GI)
    kw.setdefault("commit_available_bytes", 32 * GI)
    kw.setdefault("free_disk_bytes", 200 * GI)
    kw.setdefault("free_vram_bytes", 8 * GI)
    kw.setdefault("devices", ("GPU-FIXTURE-1",))
    kw.setdefault("gpu_temperature_c", 41.0)
    return HostMeasurement(**kw)


def estate(tmp_path: Path, clock: Clock, name: str = "estate") -> GpuLeaseLedger:
    return GpuLeaseLedger(tmp_path / name, clock=clock)


def intents(journal: CheckpointJournal, task_id: str) -> int:
    return sum(1 for row in journal.records_for(task_id) if row.event == "intent")


# ==========================================================================
# 1. admission.py — measured or nothing, and the §5.2 CPU-min floor
# ==========================================================================
def test_measured_admission_grants_a_placement_and_names_the_measured_numbers():
    measurement = host()
    decision = evaluate_admission(gpu_request(), measurement, now=FROZEN)
    assert decision.state is AvailabilityState.AVAILABLE
    assert decision.placement is Placement.GPU
    assert decision.device == "GPU-FIXTURE-1"
    assert decision.granted_batch == 8
    refs = decision.decision.evidence_refs()
    assert f"measurement://fixture-hz065/free_vram_bytes={8 * GI}" in refs
    assert "measurement://fixture-hz065/cpu_threads=16" in refs
    assert any(ref.startswith("measurement-digest://") for ref in refs)
    assert decision.fault.to_public_dict()["evidence_refs"] == list(refs)
    # negative control: the same request with less than one item of measured VRAM
    # free is refused outright, so the grant above came from the numbers and not
    # from a permissive default.
    short = evaluate_admission(gpu_request(), host(free_vram_bytes=256 * MB), now=FROZEN)
    assert short.state is AvailabilityState.UNAVAILABLE
    assert short.code == "HZ_RESOURCE_VRAM_FLOOR"
    assert short.failure_class == FAILURE_CLASS_CAPACITY
    assert short.allowed is False
    assert short.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    # and a middle ground is an explicit degradation, never a silent whole batch
    partial = evaluate_admission(gpu_request(), host(free_vram_bytes=2 * GI), now=FROZEN)
    assert partial.state is AvailabilityState.DEGRADED
    assert partial.granted_batch == 4
    assert partial.allowed is True


def test_admit_refuses_without_a_measurement_source_and_never_defaults_to_allow():
    adapter = PyreSchedulingAdapter(None, clock=lambda: FROZEN)
    with pytest.raises(MeasurementRequiredError) as refused:
        adapter.admit(gpu_request())
    assert refused.value.code == "HZ_RESOURCE_MEASUREMENT_SOURCE_ABSENT"
    # an "absent" backend still answers, and the answer is NOT_CHECKED
    decision = PyreSchedulingAdapter.uninstrumented(clock=lambda: FROZEN).admit(gpu_request())
    assert decision.state is AvailabilityState.NOT_CHECKED
    assert decision.allowed is False
    assert decision.placement is Placement.NONE
    assert decision.may_render_pass is False
    # negative control: an unmeasured permission cannot be constructed by hand at
    # all, so no caller can write the failure mode into existence.
    with pytest.raises(ValueError, match="no model may be admitted"):
        Admission(
            state=AvailabilityState.AVAILABLE,
            code="HZ_RESOURCE_ADMITTED_GPU",
            reason="hand-written permission",
            placement=Placement.GPU,
            measured=False,
            request_digest=gpu_request().request_digest,
            granted_batch=8,
            decision=host(),
        )
    # and a backend that returns a bare dict (a model restating numbers) is refused
    class DictBackend(AbsentMeasurementSource):
        def measure(self, request):
            return {"free_vram_bytes": 99 * GI}

    with pytest.raises(TypeError, match="HostMeasurement"):
        PyreSchedulingAdapter(DictBackend(), clock=lambda: FROZEN).admit(gpu_request())


def test_absent_measurement_record_carries_no_probe_values():
    absent = HostMeasurement.absent(instrument="none")
    assert absent.measured is False
    assert absent.evidence_refs() == ("measurement://none/absent",)
    with pytest.raises(ValueError, match="may not carry probe values"):
        HostMeasurement(measured=False, instrument="liar", observed_at=FROZEN, free_vram_bytes=1)
    with pytest.raises(ValueError, match="instrument"):
        HostMeasurement(measured=True, instrument="  ", observed_at=FROZEN, cpu_cores=8)
    # negative control: the same field on a measured record is accepted
    assert host(free_vram_bytes=1).free_vram_bytes == 1


def test_cpu_min_floor_keeps_the_gpu_unadmitted_and_text_paths_running():
    # §5.2 rule as data, so the test asserts the floor and the code agree.
    assert (CPU_MIN_CORES, CPU_MIN_THREADS) == (4, 8)
    assert "4 cores / 8 logical threads" in ADMISSION_RULES["cpu_min_floor"]
    weak = host(cpu_cores=2, cpu_threads=4, free_vram_bytes=16 * GI)
    gpu = evaluate_admission(gpu_request(), weak, now=FROZEN)
    assert gpu.state is AvailabilityState.UNAVAILABLE
    assert gpu.code == "HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM"
    assert gpu.placement is Placement.NONE
    assert gpu.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    text = evaluate_admission(text_request(), weak, now=FROZEN)
    assert text.state is AvailabilityState.DEGRADED
    assert text.placement is Placement.TEXT_ONLY
    assert text.allowed is True  # degraded, never reported as a success
    # negative control: exactly at the floor the same GPU request is admitted, so
    # the refusal above is the floor and not an unrelated rule.
    at_floor = evaluate_admission(
        gpu_request(), host(cpu_cores=CPU_MIN_CORES, cpu_threads=CPU_MIN_THREADS), now=FROZEN
    )
    assert at_floor.state is AvailabilityState.AVAILABLE
    assert at_floor.placement is Placement.GPU
    # an unknown core count cannot clear the floor on a guess either
    assert (
        evaluate_admission(gpu_request(), host(cpu_cores=None), now=FROZEN).code
        == "HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM"
    )


def test_failure_class_is_derived_from_state_and_cannot_be_swapped():
    # §13: DENIED is authority (terminal); UNAVAILABLE is capacity (fall-through).
    measurement = host()
    denied = evaluate_admission(
        gpu_request(),
        measurement,
        requester=RequesterAuthority("auth-1", "task-gpu-1", may_use_gpu=False),
        now=FROZEN,
    )
    assert denied.state is AvailabilityState.DENIED
    assert denied.failure_class == FAILURE_CLASS_AUTHORITY
    assert denied.is_terminal is True
    assert denied.terminal_reason is None  # authority never claims contention
    assert "failure_class=authority" in denied.fault.message
    assert denied.fault.next_action == "authority.grant"
    capacity = evaluate_admission(gpu_request(), host(free_vram_bytes=MB), now=FROZEN)
    assert capacity.failure_class == FAILURE_CLASS_CAPACITY
    assert capacity.is_terminal is False
    assert "failure_class=capacity" in capacity.fault.message
    assert capacity.fault.next_action == "resources.fallthrough_cpu"
    assert capacity.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    # negative control: swap the classes and the constructor refuses both ways.
    with pytest.raises(ValueError, match="may not be interchanged"):
        Admission(
            state=AvailabilityState.DENIED,
            code="HZ_RESOURCE_AUTHORITY_TASK_MISMATCH",
            reason="authority dressed as capacity",
            placement=Placement.NONE,
            measured=True,
            request_digest=gpu_request().request_digest,
            failure_class=FAILURE_CLASS_CAPACITY,
            terminal_reason=TERMINAL_REASON_RESOURCE_CONTENTION,
            decision=measurement,
        )
    with pytest.raises(ValueError, match="may not be interchanged"):
        Admission(
            state=AvailabilityState.UNAVAILABLE,
            code="HZ_RESOURCE_VRAM_FLOOR",
            reason="capacity dressed as authority",
            placement=Placement.NONE,
            measured=True,
            request_digest=gpu_request().request_digest,
            failure_class=FAILURE_CLASS_AUTHORITY,
            decision=measurement,
        )
    with pytest.raises(ValueError, match="failure_class"):
        Admission(
            state=AvailabilityState.UNAVAILABLE,
            code="HZ_RESOURCE_VRAM_FLOOR",
            reason="capacity without a class at all",
            placement=Placement.NONE,
            measured=True,
            request_digest=gpu_request().request_digest,
            decision=measurement,
        )
    # an authority refusal that also claims contention is refused by name
    with pytest.raises(ValueError, match="must not carry"):
        Admission(
            state=AvailabilityState.DENIED,
            code="HZ_RESOURCE_AUTHORITY_TASK_MISMATCH",
            reason="authority claiming contention",
            placement=Placement.NONE,
            measured=True,
            request_digest=gpu_request().request_digest,
            failure_class=FAILURE_CLASS_AUTHORITY,
            terminal_reason=TERMINAL_REASON_RESOURCE_CONTENTION,
            decision=measurement,
        )
    # a refusal that grants a placement is refused too
    with pytest.raises(ValueError, match="may not grant a placement"):
        Admission(
            state=AvailabilityState.UNAVAILABLE,
            code="HZ_RESOURCE_VRAM_FLOOR",
            reason="refusal that still hands out the GPU",
            placement=Placement.GPU,
            measured=True,
            request_digest=gpu_request().request_digest,
            failure_class=FAILURE_CLASS_CAPACITY,
            granted_batch=8,
            decision=measurement,
        )


def test_the_cpu_floor_never_leaks_an_authority_answer_and_vice_versa():
    """Precedence is part of the §13 rule: standing before capacity.

    A host that is below the CPU-min floor *and* a caller with no GPU standing must
    be refused on authority (terminal), never on contention it could fall through on.
    """
    weak = host(cpu_cores=2, cpu_threads=4)
    both = evaluate_admission(
        gpu_request(),
        weak,
        requester=RequesterAuthority("auth-x", "task-gpu-1", may_use_gpu=False),
        now=FROZEN,
    )
    assert both.state is AvailabilityState.DENIED
    assert both.failure_class == FAILURE_CLASS_AUTHORITY
    assert both.terminal_reason is None and both.is_terminal is True
    # negative control: with standing present the same host fails on capacity, and
    # the refusal does carry the contention reason — the two are never merged.
    capable = evaluate_admission(
        gpu_request(),
        weak,
        requester=RequesterAuthority("auth-y", "task-gpu-1"),
        now=FROZEN,
    )
    assert capable.state is AvailabilityState.UNAVAILABLE
    assert capable.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    assert capable.is_terminal is False


def test_residency_and_authority_are_checked_before_capacity():
    # A tenant that may not hold weights resident is refused on authority even
    # though the measured host could have carried the workload.
    decision = evaluate_admission(
        gpu_request(model_residency=ModelResidency.RESIDENT),
        host(),
        requester=RequesterAuthority(
            "auth-2", "task-gpu-1", may_use_gpu=True, may_reserve_residency=False
        ),
        now=FROZEN,
    )
    assert decision.state is AvailabilityState.DENIED
    assert decision.code == "HZ_RESOURCE_RESIDENCY_AUTHORITY_ABSENT"
    assert decision.failure_class == FAILURE_CLASS_AUTHORITY
    # negative control: the identical request with a resident-capable authority is
    # admitted, and a foreign authority id is refused as a mismatch.
    allowed = evaluate_admission(
        gpu_request(model_residency=ModelResidency.RESIDENT),
        host(),
        requester=RequesterAuthority("auth-2", "task-gpu-1"),
        now=FROZEN,
    )
    assert allowed.state is AvailabilityState.AVAILABLE
    mismatched = evaluate_admission(
        gpu_request(),
        host(),
        requester=RequesterAuthority("auth-3", "another-task"),
        now=FROZEN,
    )
    assert mismatched.code == "HZ_RESOURCE_AUTHORITY_TASK_MISMATCH"
    assert mismatched.is_terminal is True


def test_admission_rules_are_stated_as_data():
    assert set(ADMISSION_RULES) == {
        "measured_or_nothing",
        "cpu_min_floor",
        "gpu_exclusive",
        "foreground_priority",
        "ai_never_owns_numbers",
    }
    assert PROTECTED_LANE_SEGMENTS == frozenset({"state", "workspaces", "logs", "results"})
    assert TERMINAL_REASON_RESOURCE_CONTENTION in ADMISSION_RULES["gpu_exclusive"]
    # negative control: the vocabulary is closed — an undeclared code is not in it.
    assert "HZ_RESOURCE_VRAM_FLOOR" in PYRE_REASON_CODES
    assert "HZ_RESOURCE_MADE_UP_REASON" not in PYRE_REASON_CODES


def test_reason_vocabulary_matches_the_pyre_release_source():
    """The mirrored half must exist in PyRe; the Herizon half must not."""
    assert ADMISSION_SOURCE.exists(), "the module under test must be readable"
    declared = set(re.findall(r'"(HZ_RESOURCE_[A-Z_]+)"', ADMISSION_SOURCE.read_text("utf-8")))
    assert declared, "the source declares reason codes"
    unmapped = {code for code in declared if code not in PYRE_REASON_CODES}
    assert unmapped == set(), f"codes emitted without a documented mapping: {unmapped}"
    telemetry = PYRE_SOURCE / "controller_resources.py"
    if not telemetry.exists():  # a box without the PyRe source cannot cross-check
        assert pyre_import_status()["installed_distribution"] is False
        return
    source = telemetry.read_text(encoding="utf-8")
    mirrored = {name for name in PYRE_REASON_CODES.values() if name != "HERIZON_ONLY"}
    assert {"RAM_FLOOR", "VRAM_FLOOR", "GPU_DEVICE_BUSY", "CPU_CAPACITY"} <= mirrored
    for name in mirrored:
        assert f'"{name}"' in source, f"{name} is claimed as mirrored but PyRe never says it"
    # negative control: the Herizon-only reasons really are ours — if one ever
    # appears in PyRe the distinction has to be re-earned, not silently assumed.
    assert 'HERIZON_ONLY' in repr(PYRE_REASON_CODES["HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM"])
    assert "CPU_MIN_FLOOR" not in source and "GPU_LANE_DISABLED" not in source


# ==========================================================================
# 2. lease.py — the estate GPU rule
# ==========================================================================
def test_gpu_estate_rule_is_stated_as_data_and_honored(tmp_path: Path, clock: Clock):
    assert TERMINAL_REASON_RESOURCE_CONTENTION in GPU_ESTATE_RULE["single_owner"]
    assert "never deleted" in GPU_ESTATE_RULE["foreign_claim_immutable"]
    store = estate(tmp_path, clock)
    winner = store.claim("GPU-1", "task-a", 1)
    assert winner.granted is True
    loser = store.claim("GPU-1", "task-b", 2)
    assert loser.granted is False
    assert loser.failure_class == FAILURE_CLASS_CAPACITY
    assert loser.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    # negative control: the rule is not "first caller wins forever" — the holder may
    # re-assert its own live claim, so the refusal above was about ownership.
    again = store.claim("GPU-1", "task-a", 1)
    assert again.granted is True and again.idempotent is True


def test_two_concurrent_claims_exactly_one_wins(tmp_path: Path, clock: Clock):
    store = estate(tmp_path, clock)
    start = threading.Barrier(4)
    results: list[LeaseOutcome] = []
    guard = threading.Lock()

    def claim(name: str, epoch: int) -> None:
        start.wait()
        outcome = store.claim("GPU-EXCL", name, epoch)
        with guard:
            results.append(outcome)

    threads = [
        threading.Thread(target=claim, args=(name, index))
        for index, name in enumerate(("claimer-a", "claimer-b", "claimer-c", "claimer-d"), 1)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 4
    granted = [row for row in results if row.granted]
    assert len(granted) == 1, [r.to_public_dict() for r in results]
    for refused in (row for row in results if not row.granted):
        assert refused.failure_class == FAILURE_CLASS_CAPACITY
        assert refused.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    holder = store.holder("GPU-EXCL")
    assert holder.owner == granted[0].record.owner
    assert holder.epoch == granted[0].record.epoch
    # negative control: the losers wrote nothing — the winner's record is still the
    # only claim, and re-claiming as the winner is idempotent rather than a second
    # grant.
    assert store.claim("GPU-EXCL", holder.owner, holder.epoch).idempotent is True
    assert len([row for row in results if row.granted]) == 1


def test_releasing_a_foreign_lease_is_refused_and_the_record_is_untouched(
    tmp_path: Path, clock: Clock
):
    store = estate(tmp_path, clock)
    assert store.claim("GPU-MINE", "owner-real", 1).granted is True
    path = store.path_for("GPU-MINE")
    digest_before = file_digest(path)
    bytes_before = path.read_bytes()

    refused = store.release("GPU-MINE", "owner-thief", 7)
    assert refused.granted is False
    assert refused.failure_class == FAILURE_CLASS_AUTHORITY
    assert refused.is_terminal is True
    assert refused.code == "HZ_LEASE_FOREIGN_CLAIM"
    assert refused.terminal_reason is None
    assert "an authority" in refused.public_copy()
    assert refused.fault.state is AvailabilityState.DENIED
    assert file_digest(path) == digest_before
    assert path.read_bytes() == bytes_before
    assert store.holder("GPU-MINE").owner == "owner-real"
    # a foreign heartbeat and a foreign overwrite are refused the same way
    assert store.heartbeat("GPU-MINE", "owner-thief", 7).granted is False
    assert file_digest(path) == digest_before
    assert store.claim("GPU-MINE", "owner-thief", 8).granted is False
    assert file_digest(path) == digest_before
    # negative control: the real owner's release *does* change the record, so the
    # byte-identity above is a refusal and not a store that never writes.
    own = store.release("GPU-MINE", "owner-real", 1)
    assert own.granted is True and own.record.state == "released"
    assert file_digest(path) != digest_before
    assert path.read_bytes() != bytes_before


def test_expired_lease_may_be_reclaimed_only_with_the_epoch_advanced(
    tmp_path: Path, clock: Clock
):
    store = estate(tmp_path, clock)
    assert store.claim("GPU-EXP", "dead-owner", 1).granted is True
    clock.advance(10 * 60)  # the default 120s lease is long gone
    assert store.holder("GPU-EXP") is None

    stale = store.claim("GPU-EXP", "new-owner", 1)
    assert stale.granted is False
    assert stale.failure_class == FAILURE_CLASS_AUTHORITY
    assert stale.code == "HZ_LEASE_EPOCH_NOT_ADVANCED"
    assert "epoch" in stale.reason and stale.terminal_reason is None
    assert stale.is_terminal is True
    # an expired holder cannot resurrect itself with a heartbeat either
    beat = store.heartbeat("GPU-EXP", "dead-owner", 1)
    assert beat.granted is False and beat.code == "HZ_LEASE_EXPIRED"
    assert beat.failure_class == FAILURE_CLASS_AUTHORITY

    advanced = store.claim("GPU-EXP", "new-owner", 2)
    assert advanced.granted is True and advanced.record.epoch == 2
    assert store.holder("GPU-EXP").owner == "new-owner"
    assert store.heartbeat("GPU-EXP", "new-owner", 2).granted is True
    # negative control: while the lease is live, a competing claim is *capacity*
    # contention, never an authority failure — the two classes stay distinct.
    busy = store.claim("GPU-EXP", "third", 3)
    assert busy.granted is False
    assert busy.failure_class == FAILURE_CLASS_CAPACITY
    assert busy.code == "HZ_LEASE_DEVICE_BUSY"
    assert busy.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    assert "a capacity" in busy.public_copy()
    assert store.holder("GPU-EXP").epoch == 2


def test_lease_verbs_require_identity_and_a_disposable_root(tmp_path: Path):
    with pytest.raises(ValueError, match="absolute path"):
        GpuLeaseLedger("estate")
    for protected in sorted(PROTECTED_LANE_SEGMENTS):
        with pytest.raises(ValueError, match="protected lane path"):
            GpuLeaseLedger(tmp_path / protected / "leases")
    store = GpuLeaseLedger(tmp_path / "ok")
    anonymous = store.claim("GPU-1", "   ", 1)
    assert anonymous.granted is False
    assert anonymous.failure_class == FAILURE_CLASS_AUTHORITY
    bad_epoch = store.claim("GPU-1", "owner", 0)
    assert bad_epoch.granted is False and bad_epoch.code == "HZ_LEASE_EPOCH_INVALID"
    with pytest.raises(ValueError, match="lease_seconds"):
        store.claim("GPU-1", "owner", 1, lease_seconds=0)
    with pytest.raises(ValueError, match="stable id"):
        store.claim("bad device name", "owner", 1)
    # negative control: a well-formed claim on the same device now succeeds, so the
    # refusals above were validation and not a broken store.
    assert store.claim("GPU-1", "owner", 1).granted is True
    assert store.heartbeat("GPU-1", "owner", 1).granted is True
    with pytest.raises(LeaseRefusalError) as strict:
        store.claim_strict("GPU-1", "other", 1)
    assert strict.value.outcome.failure_class == FAILURE_CLASS_CAPACITY
    # and the refusal is not silently swallowed: the record still names the holder
    assert store.holder("GPU-1").owner == "owner"


def test_lease_outcome_cannot_be_constructed_with_a_confused_class():
    with pytest.raises(ValueError, match="authority\\|capacity"):
        LeaseOutcome(
            granted=False, verb="claim", device="GPU-1", code="HZ_X", reason="class omitted"
        )
    with pytest.raises(ValueError, match="must not carry a capacity terminal reason"):
        LeaseOutcome(
            granted=False,
            verb="claim",
            device="GPU-1",
            code="HZ_X",
            reason="authority refusal wearing contention",
            failure_class=FAILURE_CLASS_AUTHORITY,
            terminal_reason=TERMINAL_REASON_RESOURCE_CONTENTION,
        )
    with pytest.raises(ValueError, match="contention refusal"):
        LeaseOutcome(
            granted=False,
            verb="claim",
            device="GPU-1",
            code="HZ_X",
            reason="capacity refusal without a terminal reason",
            failure_class=FAILURE_CLASS_CAPACITY,
        )
    with pytest.raises(ValueError, match="granted outcome"):
        LeaseOutcome(granted=True, verb="claim", device="GPU-1", code="HZ_X", reason="no record")
    # negative control: a well-formed capacity refusal builds fine.
    good = LeaseOutcome(
        granted=False,
        verb="claim",
        device="GPU-1",
        code="HZ_LEASE_DEVICE_BUSY",
        reason="busy",
        failure_class=FAILURE_CLASS_CAPACITY,
        terminal_reason=TERMINAL_REASON_RESOURCE_CONTENTION,
    )
    assert good.is_terminal is False and good.fault.state is AvailabilityState.UNAVAILABLE


# ==========================================================================
# 3. pyre.py — the adapter: parity, receipts, and NOT_CHECKED that cannot pass
# ==========================================================================
def test_parity_two_lanes_same_request_same_decision_on_the_deterministic_axis():
    request = gpu_request()
    clock_a = Clock("2026-09-24T00:00:08+00:00")
    clock_b = Clock("2026-09-24T00:00:02+00:00")
    assert clock_a() != clock_b()
    # each lane measures its own record, at its own instant, with the same numbers
    lane_a = PyreSchedulingAdapter(
        InjectedMeasurement(host(observed_at="2026-09-24T00:00:00+00:00")), clock=clock_a
    )
    lane_b = PyreSchedulingAdapter(
        InjectedMeasurement(host(observed_at="2026-09-24T00:00:01+00:00")), clock=clock_b
    )
    first, second = lane_a.admit(request), lane_b.admit(request)
    assert first.decision_digest == second.decision_digest
    assert (first.state, first.code, first.placement, first.granted_batch, first.device) == (
        second.state,
        second.code,
        second.placement,
        second.granted_batch,
        second.device,
    )
    assert first.decision_digest != request.request_digest
    # negative control: the non-deterministic axes really do differ
    receipt_a = lane_a.receipt_for(request, first)
    receipt_b = lane_b.receipt_for(request, second)
    assert receipt_a.started_at != receipt_b.started_at
    assert receipt_a.receipt_digest != receipt_b.receipt_digest
    # one lane measured less free VRAM -> a different decision
    lane_c = PyreSchedulingAdapter(
        InjectedMeasurement(host(free_vram_bytes=256 * MB, observed_at="2026-09-24T00:00:01+00:00")),
        clock=clock_b,
    )
    third = lane_c.admit(request)
    assert third.decision_digest != first.decision_digest
    assert third.state is AvailabilityState.UNAVAILABLE
    # and a different request on the same healthy lane is a different decision
    assert lane_b.admit(text_request()).decision_digest != first.decision_digest


def test_parity_across_lanes_with_different_instrument_labels():
    """Two lanes naming their instrument differently still agree on the decision."""
    request = gpu_request()
    left = evaluate_admission(request, host(instrument="lane-left"), now=FROZEN)
    right = evaluate_admission(request, host(instrument="lane-right"), now=FROZEN)
    assert left.decision_digest == right.decision_digest
    # negative control: the *evidence* does differ, so the equality above is about
    # the decision axis and not a digest that ignores the measurement.
    assert left.decision.evidence_refs() != right.decision.evidence_refs()
    changed = evaluate_admission(
        request, host(instrument="lane-left", cpu_cores=6), now=FROZEN
    )
    assert changed.decision_digest != left.decision_digest


def test_adapter_emits_one_receipt_per_admission_with_measured_evidence():
    measurement = host()
    adapter = PyreSchedulingAdapter(InjectedMeasurement(measurement), clock=lambda: FROZEN)
    request = gpu_request()
    result = adapter.admit_and_record(request)
    receipt = result.receipt
    assert isinstance(receipt, ActionReceipt)
    assert receipt.request_digest == request.request_digest
    assert receipt.effect_state == "admitted"
    assert receipt.capability == "resources.admission"
    assert receipt.verifier == "independent"
    assert receipt.verification is VerificationOutcome.UNVERIFIED
    assert receipt.target_ref == f"pyre://gpu/{measurement.devices[0]}"
    numbers = "\n".join(receipt.evidence_refs)
    assert str(8 * GI) in numbers and str(24 * GI) in numbers
    assert receipt.observation_refs and all(
        ref.startswith("measurement://") for ref in receipt.observation_refs
    )
    assert result.status.startswith("AVAILABLE")
    # negative control: an unadmitted decision records no effect and carries the fault
    refused = adapter.admit_and_record(gpu_request(vram_bytes=64 * GI, batch=1))
    assert refused.receipt.effect_state == "none"
    assert refused.receipt.error is not None
    assert refused.receipt.error.state is AvailabilityState.UNAVAILABLE
    assert refused.receipt.verification is VerificationOutcome.UNVERIFIED
    assert refused.receipt.request_digest != receipt.request_digest
    # and a receipt cannot be written for a decision about some other request
    with pytest.raises(ValueError, match="must name the request"):
        adapter.receipt_for(text_request(), refused.admission)
    with pytest.raises(ValueError, match="does not belong"):
        render_status(refused.admission, receipt)


def test_not_checked_can_never_be_rendered_as_pass():
    result = PyreSchedulingAdapter.uninstrumented(clock=lambda: FROZEN).admit_and_record(
        gpu_request()
    )
    assert result.admission.state is AvailabilityState.NOT_CHECKED
    assert may_render_pass(result.admission, ("evidence/run",)) is False
    with pytest.raises(PassNotRenderableError):
        render_pass(result.admission, ("evidence/run",))
    status = render_status(result.admission, result.receipt)
    assert "NOT_CHECKED" in status and "PASS" not in status
    assert result.receipt.verification is not VerificationOutcome.PASS
    # a stale measurement is NOT_CHECKED as well, never a stale PASS
    stale = PyreSchedulingAdapter(
        InjectedMeasurement(host(observed_at="2026-09-23T00:00:00+00:00")),
        clock=lambda: FROZEN,
    )
    aged = stale.admit(gpu_request())
    assert aged.state is AvailabilityState.NOT_CHECKED
    assert aged.code == "HZ_RESOURCE_SIGNALS_STALE"
    assert PYRE_REASON_CODES[aged.code] == "RESOURCE_SIGNALS_STALE"
    assert "PASS" not in render_status(aged)
    # negative control: a measured AVAILABLE decision *with* an independent
    # observation does render PASS, so the guard is not a hard-wired failure.
    admitted = PyreSchedulingAdapter(InjectedMeasurement(host()), clock=lambda: FROZEN).admit(
        gpu_request()
    )
    assert render_pass(admitted, ("evidence/observed-by-verifier",)) == "PASS"
    with pytest.raises(PassNotRenderableError):
        render_pass(admitted, ())


def test_a_refusal_receipt_cannot_be_upgraded_to_pass_by_any_caller():
    result = PyreSchedulingAdapter(AbsentMeasurementSource(), clock=lambda: FROZEN).admit_and_record(
        gpu_request()
    )
    payload = result.receipt.to_public_dict()
    assert payload["verification"] == "UNVERIFIED"
    assert payload["effect_state"] == "none"
    assert payload["error"]["state"] == "NOT_CHECKED"
    assert payload["error"]["safe_to_retry"] is False
    # negative control: the same fields rewritten as a PASS are rejected by the
    # receipt contract itself, not by a convention in this module.
    with pytest.raises(ValueError, match="cannot report PASS"):
        ActionReceipt(
            schema_version=1,
            task_id="task-gpu-1",
            action_id=result.receipt.action_id,
            capability="resources.admission",
            request_digest=result.receipt.request_digest,
            effect_state="none",
            target_ref="pyre://none",
            started_at=FROZEN,
            finished_at=FROZEN,
            observation_refs=("evidence/invented",),
            verification=VerificationOutcome.PASS,
        )
    with pytest.raises(ValueError, match="PASS requires at least one observation"):
        ActionReceipt(
            schema_version=1,
            task_id="task-gpu-1",
            action_id="admit-forged",
            capability="resources.admission",
            request_digest=result.receipt.request_digest,
            effect_state="admitted",
            target_ref="pyre://gpu/GPU-FIXTURE-1",
            started_at=FROZEN,
            finished_at=FROZEN,
            verification=VerificationOutcome.PASS,
        )
    # negative control: the writer may not verify its own receipt either
    with pytest.raises(ValueError, match="writer may not be the verifier"):
        ActionReceipt(
            schema_version=1,
            task_id="task-gpu-1",
            action_id="admit-self",
            capability="resources.admission",
            request_digest=result.receipt.request_digest,
            effect_state="none",
            target_ref="pyre://none",
            started_at=FROZEN,
            finished_at=FROZEN,
            verifier="writer",
        )


def test_nvidia_smi_probe_is_authorized_gated_binary_gated_and_parses_pyres_query():
    unauthorized = SpyRunner()
    result = nvidia_smi_measurement(allow_physical_probe=False, clock=lambda: FROZEN, runner=unauthorized, which=lambda _n: "nvidia-smi")
    assert result.measured is False and unauthorized.calls == []
    assert result.instrument == "nvidia-smi:not-authorized"

    no_binary = SpyRunner()
    absent = nvidia_smi_measurement(
        allow_physical_probe=True, clock=lambda: FROZEN, runner=no_binary, which=lambda _n: None
    )
    assert absent.measured is False and no_binary.calls == []
    assert absent.instrument == "nvidia-smi:absent"

    probe = SpyRunner(stdout="GPU-aaa, 8000, 41\nGPU-bbb, 6000, 44\n")
    measurement = nvidia_smi_measurement(
        allow_physical_probe=True,
        clock=lambda: FROZEN,
        runner=probe,
        which=lambda _name: r"C:\Windows\System32\nvidia-smi.exe",
        core_probe=lambda: 8,
    )
    assert probe.calls == [list(NVIDIA_SMI_ARGS)]
    assert measurement.measured is True
    assert measurement.devices == ("GPU-aaa", "GPU-bbb")
    assert measurement.free_vram_bytes == 6000 * MB  # the smallest card, never the sum
    assert measurement.gpu_temperature_c == 44.0
    assert measurement.cpu_cores == 8

    garbage = nvidia_smi_measurement(
        allow_physical_probe=True,
        clock=lambda: FROZEN,
        runner=SpyRunner(stdout="nvidia-smi: command not found\n"),
        which=lambda _n: "nvidia-smi",
    )
    assert garbage.measured is False and garbage.instrument == "nvidia-smi:unparsable"
    failed = nvidia_smi_measurement(
        allow_physical_probe=True,
        clock=lambda: FROZEN,
        runner=SpyRunner(stdout="", returncode=1),
        which=lambda _n: "nvidia-smi",
    )
    assert failed.measured is False and failed.instrument == "nvidia-smi:nonzero-exit"
    # negative control: none of these may be admitted on
    for probe_result in (result, absent, garbage, failed):
        decision = evaluate_admission(gpu_request(), probe_result, now=FROZEN)
        assert decision.state is AvailabilityState.NOT_CHECKED
        assert decision.allowed is False


@pytest.mark.live
def test_real_gpu_telemetry_is_read_only_when_authorized_and_present():
    """Physical hardware stays NOT_CHECKED unless the operator opts in.

    Marked ``live`` (the marker ``pytest.ini`` already registers for real-GPU
    tests) *and* gated on ``HZ_PYRE_GPU_PROBE=1``: with no opt-in nothing is
    executed at all, so the suite never touches a card another lane may hold.
    """
    import os

    authorized = os.environ.get("HZ_PYRE_GPU_PROBE") == "1"
    measurement = nvidia_smi_measurement(allow_physical_probe=authorized, clock=lambda: FROZEN)
    decision = evaluate_admission(
        gpu_request(), measurement, now=measurement.observed_at or FROZEN
    )
    if authorized and measurement.measured:
        # Numbers and their sanity only: no throughput, no acceleration, no PASS.
        assert measurement.cpu_threads and measurement.cpu_threads >= 1
        assert measurement.free_vram_bytes is None or measurement.free_vram_bytes > 0
        assert decision.may_render_pass is (decision.state is AvailabilityState.AVAILABLE)
        assert "PASS" not in render_status(decision).replace("AVAILABLE", "")
        return
    assert measurement.measured is False
    assert decision.state is AvailabilityState.NOT_CHECKED
    assert render_status(decision).startswith("NOT_CHECKED")
    assert "PASS" not in render_status(decision)
    assert decision.fault.to_public_dict()["state"] == "NOT_CHECKED"


def test_the_hermetic_adapter_does_not_depend_on_the_pyre_import():
    """``li/resources/pyre.py`` must decide from an injected measurement only.

    This used to assert that ``pyre`` never appears in ``sys.modules``.  That was the
    wrong shape of rule and order-dependent: ``li/resources/pyre_contract.py`` binds the
    real library on purpose, so a same-session run legitimately loads it.  What actually
    matters is that the hermetic adapter needs nothing from that import — proven here by
    driving it to ``NOT_CHECKED`` with no measurement supplied.
    """
    status = pyre_import_status()
    assert status["contract_version"] == "1.1.8"
    assert status["installed_distribution"] in (True, False)
    assert "li.resources.pyre" in sys.modules
    decision = PyreSchedulingAdapter.uninstrumented(clock=lambda: FROZEN).admit(gpu_request())
    assert decision.state is AvailabilityState.NOT_CHECKED
    # negative control: the refusal is the absence of measurement, not the absence of
    # the package — the same call with a measurement reaches a real state.
    measured = PyreSchedulingAdapter(
        InjectedMeasurement(host()), clock=lambda: FROZEN
    ).admit(gpu_request())
    assert measured.state is not AvailabilityState.NOT_CHECKED


# ==========================================================================
# 4. contention through the adapter, and the class never blurs
# ==========================================================================
def test_contention_two_adapters_one_gpu_one_grant_one_contention(
    tmp_path: Path, clock: Clock
):
    store = estate(tmp_path, clock)
    measurement = host()
    first = PyreSchedulingAdapter(
        InjectedMeasurement(measurement), lease_ledger=store, clock=clock, claimant="head-1"
    )
    second = PyreSchedulingAdapter(
        InjectedMeasurement(measurement), lease_ledger=store, clock=clock, claimant="head-2"
    )
    winner = first.admit(gpu_request(task_id="head-1"))
    loser = second.admit(gpu_request(task_id="head-2"))
    assert winner.allowed is True and winner.grant_ref is not None
    assert loser.allowed is False
    assert loser.state is AvailabilityState.UNAVAILABLE
    assert loser.code == "HZ_RESOURCE_GPU_DEVICE_BUSY"
    assert loser.failure_class == FAILURE_CLASS_CAPACITY
    assert loser.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    assert "failure_class=capacity" in loser.fault.message
    assert store.holder("GPU-FIXTURE-1").owner == "head-1"
    # negative control: had the second head lacked standing instead of capacity,
    # the refusal must arrive as authority/DENIED, never as contention.
    second_store = estate(tmp_path, clock, name="estate2")
    second_store.claim("GPU-FIXTURE-1", "head-1", 5)
    clock.advance(600)  # the first claim has now expired; only epochs move forward
    fresh = InjectedMeasurement(host(observed_at=clock()))
    stale_adapter = PyreSchedulingAdapter(
        fresh,
        lease_ledger=second_store,
        clock=clock,
        claimant="head-3",
        claim_epoch=1,
    )
    authority_refusal = stale_adapter.admit(gpu_request(task_id="head-3"))
    assert authority_refusal.state is AvailabilityState.DENIED
    assert authority_refusal.code == "HZ_RESOURCE_LEASE_AUTHORITY"
    assert authority_refusal.failure_class == FAILURE_CLASS_AUTHORITY
    assert authority_refusal.terminal_reason is None
    assert authority_refusal.is_terminal is True
    # and a CPU-only request needs no lease at all, so contention is GPU-scoped
    cpu_adapter = PyreSchedulingAdapter(fresh, lease_ledger=store, clock=clock, claimant="head-2")
    cpu = cpu_adapter.admit(text_request(task_id="head-2"))
    assert cpu.state is AvailabilityState.AVAILABLE and cpu.grant_ref is None


def test_the_foreground_priority_rule_degrades_a_background_batch_only():
    measurement = host(free_vram_bytes=5 * GI)
    request = gpu_request(vram_bytes=4 * GI, batch=8)
    background = evaluate_admission(
        request, measurement, now=FROZEN, foreground_reserved_bytes=2 * GI
    )
    assert background.state is AvailabilityState.DEGRADED
    assert background.code == "HZ_RESOURCE_FOREGROUND_CONTENTION"
    assert background.placement is Placement.GPU
    assert 1 <= background.granted_batch < 8
    foreground = evaluate_admission(
        gpu_request(vram_bytes=4 * GI, batch=8, foreground_interactive=True),
        measurement,
        now=FROZEN,
        foreground_reserved_bytes=2 * GI,
    )
    assert foreground.state is AvailabilityState.AVAILABLE
    assert foreground.granted_batch == 8
    # negative control: with room for the reservation nothing is degraded, so the
    # reduction above came from the measured remainder and not from a cap.
    roomy = evaluate_admission(
        request, host(free_vram_bytes=9 * GI), now=FROZEN, foreground_reserved_bytes=2 * GI
    )
    assert roomy.state is AvailabilityState.AVAILABLE and roomy.granted_batch == 8
    hopeless = evaluate_admission(
        request, host(free_vram_bytes=1 * GI), now=FROZEN, foreground_reserved_bytes=2 * GI
    )
    assert hopeless.state is AvailabilityState.UNAVAILABLE
    assert hopeless.code == "HZ_RESOURCE_VRAM_FLOOR"


def test_ambiguous_devices_return_candidates_and_never_a_guess():
    measurement = host(devices=("GPU-A", "GPU-B"))
    ambiguous = evaluate_admission(gpu_request(), measurement, now=FROZEN)
    assert ambiguous.state is AvailabilityState.NEEDS_SELECTION
    assert ambiguous.candidates == ("GPU-A", "GPU-B")
    assert ambiguous.fault.to_public_dict()["candidates"] == ["GPU-A", "GPU-B"]
    assert ambiguous.failure_class is None and ambiguous.allowed is False
    selected = evaluate_admission(
        gpu_request(device="GPU-B"),
        host(devices=("GPU-A", "GPU-B"), free_vram_bytes=8 * GI),
        now=FROZEN,
    )
    assert selected.state is AvailabilityState.AVAILABLE
    assert selected.device == "GPU-B"
    # negative control: the selection was honored, not ignored
    assert selected.decision_digest != ambiguous.decision_digest
    with pytest.raises(ValueError, match="candidates"):
        Admission(
            state=AvailabilityState.NEEDS_SELECTION,
            code="HZ_RESOURCE_GPU_SELECTION_AMBIGUOUS",
            reason="candidates dropped",
            placement=Placement.NONE,
            measured=True,
            request_digest=gpu_request().request_digest,
            decision=measurement,
        )


def test_a_typed_request_refuses_a_number_a_model_wrote():
    for hostile in ("4096", 4.0, True, None, -1):
        with pytest.raises(ValueError):
            AdmissionRequest(
                cpu_threads=4,
                ram_bytes=2 * GI,
                vram_bytes=hostile,
                disk_bytes=GI,
                transfer_bytes=0,
                batch=8,
            )
    with pytest.raises(ValueError, match="batch"):
        AdmissionRequest(
            cpu_threads=4, ram_bytes=GI, vram_bytes=GI, disk_bytes=0,
            transfer_bytes=0, batch=0,
        )
    # negative control: the same fields with real ints are accepted
    assert gpu_request(vram_bytes=4 * GI).vram_bytes == 4 * GI
    with pytest.raises(ValueError, match="residency"):
        text_request(vram_bytes=0, model_residency=ModelResidency.RESIDENT)


def test_the_gpu_temperature_ceiling_is_a_capacity_refusal():
    hot = evaluate_admission(gpu_request(), host(gpu_temperature_c=93.0), now=FROZEN)
    assert hot.state is AvailabilityState.UNAVAILABLE
    assert hot.code == "HZ_RESOURCE_GPU_TEMPERATURE"
    assert hot.failure_class == FAILURE_CLASS_CAPACITY
    assert hot.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    # negative control: the same request on the same card at 41C is admitted
    cool = evaluate_admission(gpu_request(), host(gpu_temperature_c=41.0), now=FROZEN)
    assert cool.state is AvailabilityState.AVAILABLE
    unmeasured = evaluate_admission(gpu_request(), host(gpu_temperature_c=None), now=FROZEN)
    assert unmeasured.state is AvailabilityState.AVAILABLE  # absence is not heat


# ==========================================================================
# 5. checkpoint.py — recovery without duplicating an effect
# ==========================================================================
def test_interrupt_mid_run_then_resume_keeps_one_intent_and_a_monotonic_sequence(
    tmp_path: Path, clock: Clock
):
    root = tmp_path / "cp"
    journal = CheckpointJournal(root, {"task": "hz065"}, clock=clock)
    effects: list[str] = []

    def effect(name: str):
        def run():
            if name == "unit-2":
                raise RuntimeError("interrupted mid-run")
            effects.append(name)
            return name

        return run

    with pytest.raises(RuntimeError, match="interrupted"):
        for name in ("unit-1", "unit-2"):
            journal.run_unit(name, effect(name), effect_digest="digest-" + name)

    assert effects == ["unit-1"]
    assert journal.state_of("unit-1") == "COMPLETED"
    assert journal.state_of("unit-2") == "FAILED"
    assert journal.state_of("unit-3") == "PENDING"
    assert journal.pending(["unit-1", "unit-2", "unit-3"]) == ["unit-3"]
    before_digests = {row.record_digest for row in journal.records()}
    bytes_before = journal.events_path.read_bytes()

    # resume in a new process: a fresh journal object over the same durable root
    resumed = CheckpointJournal(root, {"task": "hz065"}, clock=clock)
    assert resumed.state_of("unit-2") == "FAILED"
    skipped = resumed.run_unit("unit-1", effect("unit-1"), effect_digest="digest-unit-1")
    assert skipped.performed is False
    assert skipped.code == "HZ_CHECKPOINT_ALREADY_COMPLETED"
    retried = resumed.run_unit("unit-2", effect("unit-2"), effect_digest="digest-unit-2")
    assert retried.performed is False and retried.code == "HZ_CHECKPOINT_EFFECT_UNCERTAIN"
    third = resumed.run_unit("unit-3", effect("unit-3"), effect_digest="digest-unit-3")
    assert third.performed is True
    assert effects == ["unit-1", "unit-3"]  # nothing ran twice

    for name in ("unit-1", "unit-2", "unit-3"):
        assert intents(resumed, name) == 1, name
        sequences = resumed.sequences_for(name)
        assert sequences == tuple(range(1, len(sequences) + 1)), name
    written = resumed.events_path.read_bytes()
    assert written.startswith(bytes_before)  # append-only: no record rewritten
    assert before_digests <= {row.record_digest for row in resumed.records()}
    assert resumed.verify() == (True, "OK")
    # the failed task closes only with evidence, never with a re-run
    closed = resumed.reconcile("unit-2", "evidence/unit-2-observed")
    assert closed.sequence == 3
    assert resumed.state_of("unit-2") == "COMPLETED"
    assert intents(resumed, "unit-2") == 1
    assert effects == ["unit-1", "unit-3"]
    assert resumed.verify() == (True, "OK")


def test_a_hard_kill_mid_effect_resumes_as_uncertain_and_never_re_executes(tmp_path: Path):
    """The process died holding an open intent and wrote no terminal record."""
    root = tmp_path / "cp2"
    first = CheckpointJournal(root, {"w": 1})
    intent, already = first.begin("unit-x", "digest-x")
    assert already is False and intent.event == "intent"
    del first  # process gone

    calls: list[int] = []
    second = CheckpointJournal(root, {"w": 1})
    assert second.state_of("unit-x") == "UNCERTAIN"
    outcome = second.run_unit("unit-x", lambda: calls.append(1), effect_digest="digest-x")
    assert isinstance(outcome, UnitOutcome)
    assert outcome.performed is False and outcome.state == "UNCERTAIN"
    assert outcome.code == "HZ_CHECKPOINT_EFFECT_UNCERTAIN"
    assert calls == [] and second.pending(["unit-x"]) == []
    assert "duplicate" in outcome.detail
    # negative control: a *different* task in the same journal still runs, so the
    # block above was this task's uncertainty and not a frozen journal.
    ran: list[str] = []
    other = second.run_unit("unit-y", lambda: ran.append("y"), effect_digest="digest-y")
    assert other.performed is True and ran == ["y"]
    with pytest.raises(CheckpointConflictError, match="NOT_UNCERTAIN"):
        second.reconcile("unit-y", "evidence/y")
    resolved = second.reconcile("unit-x", "evidence/x-reconciled")
    assert resolved.event == "reconciled" and second.state_of("unit-x") == "COMPLETED"
    assert intents(second, "unit-x") == 1
    assert calls == [] and ran == ["y"]
    assert second.verify() == (True, "OK")


def test_begin_is_idempotent_and_appends_nothing_on_a_second_call(tmp_path: Path):
    journal = CheckpointJournal(tmp_path / "cp3", {"w": 2})
    first, _ = journal.begin("t", "digest")
    path = journal.events_path
    digest_before = file_digest(path)
    second, already = journal.begin("t", "digest")
    assert already is True
    assert second.record_digest == first.record_digest
    assert file_digest(path) == digest_before
    # negative control: a *different* task does append, and an intent without a
    # declared effect is rejected.
    other, _ = journal.begin("t2", "digest2")
    assert file_digest(path) != digest_before and other.sequence == 1
    with pytest.raises(ValueError, match="effect it declares"):
        journal.append("t3", "intent")
    with pytest.raises(CheckpointConflictError, match="ILLEGAL_EVENT"):
        journal.append("t3", "observed")
    # and nothing above left a record behind
    assert len(journal.records()) == 2
    assert journal.verify() == (True, "OK")


def test_the_checkpoint_history_shape_is_legal_data_and_enforced_at_write_time(
    tmp_path: Path,
):
    assert LEGAL_TASK_HISTORIES == (
        ("intent",),
        ("intent", "observed"),
        ("intent", "failed"),
        ("intent", "reconciled"),
        ("intent", "failed", "reconciled"),
    )
    assert ALLOWED_NEXT_EVENTS["observed"] == frozenset()
    journal = CheckpointJournal(tmp_path / "cp10", {"w": 10})
    journal.run_unit("done", lambda: 1, effect_digest="d-done")
    assert tuple(r.event for r in journal.records_for("done")) == ("intent", "observed")
    # a completed task cannot be re-opened, nor written twice, by a later caller
    with pytest.raises(CheckpointConflictError, match="ILLEGAL_EVENT"):
        journal.observe("done", "evidence/second-look")
    with pytest.raises(CheckpointConflictError, match="CONTRADICTION"):
        journal.begin("done", "d-done-again")
    with pytest.raises(CheckpointConflictError, match="NOT_UNCERTAIN"):
        journal.reconcile("done", "evidence/second-look")
    assert journal.verify() == (True, "OK")
    assert len(journal.records_for("done")) == 2
    assert journal_digest(journal)
    # negative control: the legal shapes in the table are all reachable
    open_intent = CheckpointJournal(tmp_path / "cp11", {"w": 11})
    open_intent.begin("x", "d-x")
    assert open_intent.verify() == (True, "OK")
    open_intent.reconcile("x", "evidence/x")
    assert tuple(r.event for r in open_intent.records_for("x")) == ("intent", "reconciled")
    assert open_intent.verify() == (True, "OK")
    with pytest.raises(ValueError, match="observation reference"):
        CheckpointRecord(
            task_id="z",
            sequence=1,
            event="observed",
            at=FROZEN,
            workload=open_intent.workload,
            index=0,
            previous_digest=None,
        )


def test_the_journal_is_bound_to_one_workload_identity(tmp_path: Path):
    journal = CheckpointJournal(tmp_path / "cp4", {"set": "alpha"})
    journal.run_unit("a", lambda: 1, effect_digest="d-a")
    with pytest.raises(CheckpointConflictError, match="IDENTITY_MISMATCH"):
        CheckpointJournal(tmp_path / "cp4", {"set": "beta"})
    # negative control: the same identity reopens it and reads the same records
    again = CheckpointJournal(tmp_path / "cp4", {"set": "alpha"})
    assert again.state_of("a") == "COMPLETED"
    assert again.verify()[0] is True
    assert journal_digest(again) == journal_digest(journal)


def test_tampering_with_the_durable_journal_is_detected(tmp_path: Path):
    journal = CheckpointJournal(tmp_path / "cp5", {"w": 5})
    journal.run_unit("a", lambda: 1, effect_digest="d-a")
    journal.run_unit("b", lambda: 2, effect_digest="d-b")
    assert journal.verify() == (True, "OK")
    lines = journal.events_path.read_text(encoding="utf-8").splitlines()

    # (1) a lost record: drop the first line, the global index is no longer contiguous
    lost = tmp_path / "cp6"
    (lost / "checkpoints").mkdir(parents=True)
    _write_identity(lost, journal.workload, {"w": 5})
    (lost / "checkpoints" / "events.jsonl").write_text(
        "\n".join(lines[1:]) + "\n", encoding="utf-8", newline="\n"
    )
    assert CheckpointJournal(lost, {"w": 5}).verify() == (False, "INDEX_NOT_CONTIGUOUS")

    # (2) a broken per-task sequence: hand-write a record that skipped ahead
    jumped = tmp_path / "cp7"
    (jumped / "checkpoints").mkdir(parents=True)
    _write_identity(jumped, journal.workload, {"w": 5})
    rows = journal.records()
    forged = CheckpointRecord(
        task_id="a",
        sequence=9,
        event="reconciled",
        at=FROZEN,
        workload=journal.workload,
        index=3,
        previous_digest=rows[1].record_digest,
        observation_ref="evidence/forged",
    )
    (jumped / "checkpoints" / "events.jsonl").write_text(
        "\n".join([lines[0], lines[1], lines[2], forged.to_json_line()]) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    ok, why = CheckpointJournal(jumped, {"w": 5}).verify()
    assert ok is False and why == "SEQUENCE_NOT_MONOTONIC:a"

    # (3) an event from another workload is not this journal's history
    foreign = tmp_path / "cp8"
    (foreign / "checkpoints").mkdir(parents=True)
    _write_identity(foreign, journal.workload, {"w": 5})
    stranger = CheckpointRecord(
        task_id="z",
        sequence=1,
        event="intent",
        at=FROZEN,
        workload=workload_digest_other(),
        index=1,
        previous_digest=None,
        effect_digest="d-z",
    )
    (foreign / "checkpoints" / "events.jsonl").write_text(
        "\n".join([lines[0], stranger.to_json_line()]) + "\n", encoding="utf-8", newline="\n"
    )
    with pytest.raises(CheckpointConflictError, match="EVENT_IDENTITY_MISMATCH"):
        CheckpointJournal(foreign, {"w": 5}).records()

    # negative control: the untouched journal still verifies clean
    assert journal.verify() == (True, "OK")


def _write_identity(root: Path, workload: str, identity: dict) -> None:
    (root / "checkpoints" / "workload_identity.json").write_text(
        json.dumps(
            {"schema": "hz065.workload_identity/v1", "workload": workload, "identity": identity},
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )


def workload_digest_other() -> str:
    return canonical_digest({"schema": "hz065.workload_identity/v1", "identity": {"w": 999}})


def test_a_resource_ledger_is_never_opened_on_an_inherited_lane_path(tmp_path: Path):
    repo = tmp_path / "repo"
    for protected in sorted(PROTECTED_LANE_SEGMENTS):
        (repo / protected).mkdir(parents=True)
        with pytest.raises(ValueError, match="protected lane path"):
            CheckpointJournal(repo / protected / "runs", {"w": 1})
    # negative control: a sibling directory works
    journal = CheckpointJournal(repo / "scratch" / "runs", {"w": 1})
    assert journal.root == repo / "scratch" / "runs"
    assert journal.events_path.parent.parent == repo / "scratch" / "runs"


def test_the_decision_matrix_never_permits_a_refusal_state():
    """Whole cross-product of the measured probes: no cell may contradict itself.

    For every combination of core/thread/vRAM/residency the decision must be one
    §5.5 state, must name a placement exactly when it permits, and must never
    report a non-success state as allowed.
    """
    import itertools

    from li.hz.availability import NON_SUCCESS_STATES

    cells = 0
    for cores, threads, vram, residency in itertools.product(
        (None, 2, 4, 8), (None, 4, 8, 16), (None, 0, 4 * GI, 64 * GI),
        (ModelResidency.NONE, ModelResidency.RESIDENT),
    ):
        measurement = HostMeasurement(
            measured=True,
            instrument="matrix",
            observed_at=FROZEN,
            cpu_cores=cores,
            cpu_threads=threads,
            free_ram_bytes=24 * GI,
            commit_available_bytes=32 * GI,
            free_disk_bytes=200 * GI,
            free_vram_bytes=vram,
            devices=("GPU-1",) if vram else (),
        )
        request = gpu_request(
            vram_bytes=vram or 0,
            # the request type refuses a residency ask with no declared VRAM, so
            # this cell asks for the device instead and still takes the GPU path
            model_residency=ModelResidency.NONE if not vram else residency,
            gpu_required=not vram,
        )
        decision = evaluate_admission(request, measurement, now=FROZEN)
        cells += 1
        assert decision.state.value in AVAILABILITY_STATES, decision.state
        assert decision.allowed is (
            decision.state.value not in NON_SUCCESS_STATES
        ), decision.to_public_dict()
        assert (decision.placement is Placement.NONE) is not decision.allowed
        assert decision.failure_class == FAILURE_CLASS_BY_STATE[decision.state.value]
        if decision.terminal_reason is not None:
            assert decision.failure_class == FAILURE_CLASS_CAPACITY
        # below the floor the GPU is never admitted, in any cell
        if (cores is None or threads is None or cores < CPU_MIN_CORES
                or threads < CPU_MIN_THREADS):
            assert decision.placement is not Placement.GPU, decision.to_public_dict()
    assert cells == 4 * 4 * 4 * 2


def test_a_scheduled_task_admits_before_it_opens_an_intent(tmp_path: Path, clock: Clock):
    """The HZ-065 slice: the measured decision gates the checkpoint, in that order."""
    store = estate(tmp_path, clock)
    adapter = PyreSchedulingAdapter(
        InjectedMeasurement(host()), lease_ledger=store, clock=clock, claimant="head-1"
    )
    journal = CheckpointJournal(tmp_path / "cp9", {"slice": 1}, clock=clock)
    executed: list[str] = []

    admission, outcome = adapter.schedule(
        gpu_request(task_id="head-1"), journal
    ).execute(lambda: executed.append("head-1"))
    assert admission.allowed is True and outcome.performed is True
    assert executed == ["head-1"] and journal.state_of("head-1") == "COMPLETED"
    assert journal.sequences_for("head-1") == (1, 2)

    # a request the measurement refuses must not even write an intent
    blocked_admission, blocked = adapter.schedule(
        gpu_request(task_id="head-9", vram_bytes=64 * GI, batch=1), journal
    ).execute(lambda: executed.append("head-9"))
    assert blocked_admission.allowed is False
    assert blocked.performed is False and blocked.state == "PENDING"
    assert executed == ["head-1"] and journal.records_for("head-9") == ()

    # contention on the estate claim is refused the same way, with no intent either
    rival = PyreSchedulingAdapter(
        InjectedMeasurement(host()), lease_ledger=store, clock=clock, claimant="head-2"
    )
    loser_admission, loser = rival.schedule(gpu_request(task_id="head-2"), journal).execute(
        lambda: executed.append("head-2")
    )
    assert loser_admission.terminal_reason == TERMINAL_REASON_RESOURCE_CONTENTION
    assert loser.performed is False and executed == ["head-1"]
    assert journal.records_for("head-2") == ()
    assert store.holder("GPU-FIXTURE-1").owner == "head-1"
    assert journal.verify() == (True, "OK")
    # negative control: the admitted head's own records are all still there
    assert intents(journal, "head-1") == 1
    assert file_digest(store.path_for("GPU-FIXTURE-1"))
