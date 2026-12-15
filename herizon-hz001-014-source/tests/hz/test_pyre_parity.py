"""HZ-065 parity: the hermetic adapter and the real PyRe on identical inputs.

``li/resources/pyre.py`` re-implements admission so a shipped image can decide without
the PyRe tree.  That is only safe if it decides the *same way*, so this file feeds both
models the same numbers and records every axis where they agree and where they do not.

A divergence is not a failure here; an *undocumented* divergence is.  ``KNOWN_DIVERGENCE``
below is the register the handback cites, and
:func:`test_no_undocumented_divergence_appears` fails if the two models drift somewhere
new.
"""
from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from li.resources.admission import AdmissionRequest, HostMeasurement, evaluate_admission
from li.resources.pyre_contract import HostAdmissionBridge, pyre_presence
from li.hz.availability import AvailabilityState

GI = 1024**3
MB = 1024**2
FROZEN = "2026-09-24T00:00:00+00:00"

#: Axes where the two models are expected to answer identically.
PARITY_AXES = ("ram", "disk", "commit")

#: Axis where the two models answer differently, per oracle.
#:
#: PyRe exposes two admission functions and they are not the same contract:
#:   * ``host_admission.can_admit_host`` floors RAM, commit and disk only.  It records
#:     ``free_vram_bytes`` but has no VRAM parameter, so a VRAM-short request is ADMITTED.
#:   * ``controller_resources.decide_admission`` — the function ``li/resources/admission.py``
#:     names in its own header — DOES floor VRAM (``MIN_VRAM_BYTES`` = 512 MiB, plus a
#:     per-request ``gpu_free_floor_bytes``).
#: So the lane's VRAM flooring is faithful to the *controller* oracle and diverges only
#: from the host-admission oracle.  :func:`test_controller_resources_is_the_stronger_oracle`
#: pins that, and both oracles are swept below.
KNOWN_DIVERGENCE: dict[str, str] = {
    "vram_vs_host_admission": (
        "pyre.host_admission.can_admit_host has no vram parameter, so it admits a "
        "VRAM-short request that the lane refuses. pyre.controller_resources."
        "decide_admission does floor VRAM and agrees with the lane, which is why the "
        "lane is measured against the controller, not the host-admission shortcut."
    ),
    "floor_semantics": (
        "decide_admission refuses when available - reserved < floor (a residual "
        "headroom rule). li/resources/admission.py originally compared available < need, "
        "which is a floor of zero and never fired the shortfalls it names. Fixed as part "
        "of HZ-065 parity; guarded by "
        ":func:`test_the_residual_floor_actually_bites`."
    ),
}

PRESENCE = pyre_presence()
needs_pyre = pytest.mark.skipif(
    not PRESENCE.available, reason=f"PyRe not importable: {PRESENCE.reason}"
)


def measurement(**kw: Any) -> HostMeasurement:
    kw.setdefault("measured", True)
    kw.setdefault("instrument", "parity-fixture")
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


def real_snapshot(**kw: Any) -> Any:
    """The same numbers, through PyRe's own snapshot type."""
    from li.resources.pyre_contract import _import

    host = _import("pyre.host_admission")
    fields = {
        "free_ram_bytes": 24 * GI,
        "total_ram_bytes": 64 * GI,
        "process_rss_bytes": 22 * MB,
        "process_private_bytes": 11 * MB,
        "commit_available_bytes": 32 * GI,
        "commit_total_bytes": None,
        "commit_unavailable": False,
        "logical_cpus": 16,
        "free_disk_bytes": 200 * GI,
        "scratch_output_estimate_bytes": None,
        "gpu_identity_known": True,
        "gpu_backend": "cuda",
        "gpu_runtime": "12.4",
        "free_vram_bytes": 8 * GI,
        "queue_depth": None,
        "profile_id": None,
        "observed_at": 1_790_000_000.0,
    }
    fields.update(kw)
    return host.HostAdmissionSnapshot(**fields)


def hermetic(request: AdmissionRequest, probe: HostMeasurement):
    return evaluate_admission(request, probe, now=probe.observed_at or FROZEN)


def real(request: AdmissionRequest, probe: HostMeasurement):
    """Ask PyRe to decide the same request, floors matched to the lane's own floors."""
    from li.resources.pyre_contract import _import

    host = _import("pyre.host_admission")
    admitted, code = host.can_admit_host(
        real_snapshot(
            free_ram_bytes=probe.free_ram_bytes,
            commit_available_bytes=probe.commit_available_bytes,
            free_disk_bytes=probe.free_disk_bytes,
            free_vram_bytes=probe.free_vram_bytes,
            logical_cpus=probe.cpu_threads,
        ),
        ram_floor_bytes=2 * GI,
        disk_floor_bytes=1 * GI,
        commit_floor_bytes=1 * GI,
        ram_reservation_bytes=request.ram_bytes,
        disk_reservation_bytes=request.disk_bytes,
    )
    return admitted, code


@needs_pyre
@pytest.mark.parametrize(
    "ram_free, disk_free, commit_free, ram_need, disk_need",
    [
        (24 * GI, 200 * GI, 32 * GI, 2 * GI, 1 * GI),      # comfortable
        (24 * GI, 200 * GI, 32 * GI, 23 * GI, 1 * GI),     # nearly all RAM
        (24 * GI, 200 * GI, 32 * GI, 30 * GI, 1 * GI),     # over RAM
        (24 * GI, 200 * GI, 32 * GI, 2 * GI, 400 * GI),    # over disk
        (1 * GI, 200 * GI, 32 * GI, 2 * GI, 1 * GI),       # under RAM floor
        (24 * GI, 900 * MB, 32 * GI, 2 * GI, 1 * GI),      # under disk floor
        (24 * GI, 200 * GI, 32 * GI, 0, 0),                # nothing reserved
    ],
)
def test_ram_disk_commit_axes_parity(
    ram_free: int, disk_free: int, commit_free: int, ram_need: int, disk_need: int
) -> None:
    probe = measurement(
        free_ram_bytes=ram_free, free_disk_bytes=disk_free, commit_available_bytes=commit_free
    )
    request = AdmissionRequest(
        task_id="parity",
        cpu_threads=4,
        ram_bytes=ram_need,
        vram_bytes=0,
        disk_bytes=disk_need,
        transfer_bytes=0,
        batch=1,
    )
    mine = hermetic(request, probe)
    pyre_admitted, pyre_code = real(request, probe)
    assert mine.state in (AvailabilityState.AVAILABLE, AvailabilityState.UNAVAILABLE), (
        f"the lane produced {mine.state}; parity needs an admit/refuse answer, not a question"
    )
    assert mine.allowed is pyre_admitted, (
        f"PARITY BREAK on the ram/disk/commit axes: lane={mine.state.value} "
        f"({getattr(mine.fault, 'code', '')}) vs pyre={pyre_code} "
        f"at ram_free={ram_free} disk_free={disk_free} need={ram_need}/{disk_need}"
    )


@needs_pyre
def test_vram_divergence_is_real_and_stays_documented():
    """Prove the register is describing an actual behaviour, not a rumour.

    If PyRe ever gains a VRAM floor this fails, and the register must be updated
    rather than the test deleted.
    """
    probe = measurement(free_vram_bytes=1 * GI)
    request = AdmissionRequest(
        task_id="vram-parity",
        cpu_threads=4,
        ram_bytes=1 * GI,
        vram_bytes=8 * GI,
        disk_bytes=1 * GI,
        transfer_bytes=0,
        batch=1,
    )
    mine = hermetic(request, probe)
    pyre_admitted, pyre_code = real(request, probe)

    assert mine.state is AvailabilityState.UNAVAILABLE, (
        "the lane adapter stopped flooring VRAM; the register is now stale"
    )
    assert pyre_admitted is True, (
        f"PyRe now refuses on VRAM ({pyre_code}); KNOWN_DIVERGENCE must be retired"
    )
    assert "vram_vs_host_admission" in KNOWN_DIVERGENCE
    import inspect

    import li.resources.pyre_contract as contract

    signature = inspect.signature(
        contract._import("pyre.host_admission").can_admit_host
    )
    assert not any("vram" in name for name in signature.parameters), (
        "can_admit_host gained a VRAM parameter while this test still asserts it has none"
    )


@needs_pyre
def test_controller_resources_is_the_stronger_oracle_on_vram():
    """``decide_admission`` does floor VRAM, so the lane's VRAM rule is faithful there.

    Recorded because the opposite was first claimed from the weaker oracle alone.
    """
    from li.resources.pyre_contract import _import

    cr = _import("pyre.controller_resources")
    probe = measurement(free_vram_bytes=1 * GI)
    signals = cr.ResourceSnapshot(
        ram_available_bytes=probe.free_ram_bytes,
        commit_available_bytes=probe.commit_available_bytes,
        disk_available_bytes=probe.free_disk_bytes,
        gpu_free_bytes={"GPU-FIXTURE-1": probe.free_vram_bytes},
        gpu_temperature_c={"GPU-FIXTURE-1": probe.gpu_temperature_c},
        observed_at=cr.utc_now().isoformat(),
    )
    want = AdmissionRequest(
        task_id="vram-oracle",
        cpu_threads=2,
        ram_bytes=1 * GI,
        vram_bytes=8 * GI,
        disk_bytes=1 * GI,
        transfer_bytes=0,
        batch=1,
    )
    decision = cr.decide_admission(
        signals,
        cr.ResourceRequest(
            backend="cuda",
            cpu_slots=want.cpu_threads,
            ram_reservation_bytes=want.ram_bytes,
            commit_reservation_bytes=want.ram_bytes + want.transfer_bytes,
            vram_reservation_bytes=want.vram_bytes,
            gpu_free_floor_bytes=int(cr.MIN_VRAM_BYTES),
            device_key="GPU-FIXTURE-1",
        ),
    )
    mine = hermetic(want, probe)
    assert decision.reason == "VRAM_FLOOR", (
        f"expected the controller to floor VRAM, got {decision.reason}"
    )
    assert decision.allowed is False
    assert mine.allowed is False, (
        "the controller refuses on VRAM while the lane admitted it"
    )
    assert "vram_vs_host_admission" in KNOWN_DIVERGENCE


def test_the_residual_floor_actually_bites():
    """The regression this file exists for: a floor of zero is not a floor.

    24 GiB free, 23 GiB asked, PyRe's 2 GiB global RAM floor: PyRe refuses.  Before the
    fix the lane admitted, because it only asked ``available < need``.
    """
    probe = measurement(free_ram_bytes=24 * GI, commit_available_bytes=40 * GI)
    request = AdmissionRequest(
        task_id="residual",
        cpu_threads=4,
        ram_bytes=23 * GI,
        vram_bytes=0,
        disk_bytes=1 * GI,
        transfer_bytes=0,
        batch=1,
    )
    decision = hermetic(request, probe)
    assert decision.state is AvailabilityState.UNAVAILABLE, (
        "a 23 GiB ask out of 24 GiB free was admitted with a 2 GiB residual floor"
    )
    assert decision.fault is not None
    assert decision.fault.code == "HZ_RESOURCE_RAM_FLOOR"

    # negative control: the same adapter still admits when the headroom genuinely exists,
    # so the refusal above is the floor and not a broken comparator.
    roomy = measurement(free_ram_bytes=48 * GI, commit_available_bytes=60 * GI)
    assert hermetic(request, roomy).state is AvailabilityState.AVAILABLE


def test_floors_come_from_pyre_when_present_and_are_not_zero():
    from li.resources.admission import (
        PYRE_MIN_COMMIT_BYTES,
        PYRE_MIN_DISK_BYTES,
        PYRE_MIN_RAM_BYTES,
        pyre_global_floors,
        pyre_vram_floor,
    )

    ram, commit, disk = pyre_global_floors()
    assert (ram, commit, disk) == (PYRE_MIN_RAM_BYTES, PYRE_MIN_COMMIT_BYTES,
                                   PYRE_MIN_DISK_BYTES)
    assert ram > 0 and commit > 0 and disk > 0 and pyre_vram_floor() > 0, (
        "a zero floor silently turns the governor into a fit-check"
    )


@needs_pyre
def test_no_undocumented_divergence_appears() -> None:
    """Sweep the shared axes; any disagreement outside the register fails the gate."""
    unexpected: list[str] = []
    for ram_free in (4 * GI, 24 * GI):
        for disk_free in (4 * GI, 200 * GI):
            for need in (1 * GI, 3 * GI):
                probe = measurement(free_ram_bytes=ram_free, free_disk_bytes=disk_free)
                request = AdmissionRequest(
                    task_id="sweep",
                    cpu_threads=2,
                    ram_bytes=min(need, ram_free // 2),
                    vram_bytes=0,
                    disk_bytes=min(need, disk_free // 2),
                    transfer_bytes=0,
                    batch=1,
                )
                mine = hermetic(request, probe)
                pyre_admitted, pyre_code = real(request, probe)
                if mine.allowed is not pyre_admitted:
                    unexpected.append(
                        f"ram_free={ram_free} disk_free={disk_free} need={need}: "
                        f"lane={mine.state.value} pyre={pyre_code}"
                    )
    assert not unexpected, (
        "undocumented admission divergence (axes "
        + "/".join(PARITY_AXES)
        + "):\n  "
        + "\n  ".join(unexpected)
    )


@needs_pyre
def test_the_real_snapshot_schema_string_is_what_we_assert():
    snap = real_snapshot()
    assert snap.schema == "pyre_host_admission_snapshot/v1"
    assert dataclasses.is_dataclass(snap)
    verdict = HostAdmissionBridge().admit(disk_floor_bytes=0)
    assert verdict.snapshot["schema"] == snap.schema
    assert verdict.decided_by.startswith("pyre.host_admission.")
