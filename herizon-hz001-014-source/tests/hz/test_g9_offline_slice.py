"""G9 — the complete offline outcome-to-receipt slice (ROADMAP §9 gate G9, ARCHITECTURE §13).

The lane's integration gate.  It drives ``li/intent/fixtures.py`` end to end and
asserts the properties the gate names, not the properties any single module claims.

Runs with no network, no gateway, no GPU and no model lane call.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import li.intent.fixtures as FX
from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.receipt import VerificationOutcome
from li.intent.shell import IntentShell, ReceiptLedger
from li.heads import ALL_HEADS, deterministic_veto

#: ROADMAP §9 G9 plus HZ-061's fixture list, by name.
REQUIRED_SCENARIOS = (
    "ai_disabled",
    "insufficient_disk",
    "interrupted_action",
    "offline",
    "permission_denied",
    "resource_contention",
    "seeded_ambiguity",
    "stale_index",
    "untrusted_instruction",
    "wrong_target",
)


def _declared_codes() -> dict[str, str]:
    return {}


@pytest.mark.parametrize("name", REQUIRED_SCENARIOS)
def test_scenario_reaches_its_declared_outcome(tmp_path: Path, name: str) -> None:
    """Every field the fixture declares must actually happen."""
    fixture = FX.build(name, tmp_path)
    expected = fixture.expected
    resolution = fixture.resolve()

    assert resolution.state is expected.resolution_state, (
        f"{name}: resolver said {resolution.state.value}, expected "
        f"{expected.resolution_state.value}; notes={resolution.notes}"
    )
    assert len(fixture.adapter.calls) == expected.adapter_calls or (
        resolution.plan is not None and resolution.plan.executable
    ), f"{name}: adapter pre-call count {len(fixture.adapter.calls)} != {expected.adapter_calls}"

    if resolution.plan is None or not resolution.plan.executable:
        assert expected.receipt_count == 0, f"{name}: refused yet declares receipts"
        assert len(fixture.adapter.calls) == 0, f"{name}: refused yet ran the adapter"
        assert resolution.fault is not None
        assert resolution.fault.state.value in NON_SUCCESS_STATES
        if expected.fault_code:
            assert resolution.fault.code == expected.fault_code
        return

    result = fixture.execute(resolution)
    assert result.state == expected.terminal_state, (
        f"{name}: terminal {result.state!r} != declared {expected.terminal_state!r}"
    )
    assert len(result.receipts) == expected.receipt_count, (
        f"{name}: {len(result.receipts)} receipts, declared {expected.receipt_count}"
    )
    assert len(fixture.adapter.calls) == expected.adapter_calls, (
        f"{name}: adapter ran {len(fixture.adapter.calls)} time(s), declared "
        f"{expected.adapter_calls}"
    )
    for receipt in result.receipts:
        if expected.verification is not None:
            assert receipt.verification is expected.verification, (
                f"{name}: verification {receipt.verification.value} != "
                f"{expected.verification.value}"
            )
        if expected.effect_state:
            assert receipt.effect_state == expected.effect_state, (
                f"{name}: effect_state {receipt.effect_state!r} != "
                f"{expected.effect_state!r}"
            )
        if expected.fault_code:
            assert receipt.error is not None, f"{name}: declared {expected.fault_code} but no fault"
            assert receipt.error.code == expected.fault_code, (
                f"{name}: fault {receipt.error.code} != declared {expected.fault_code}"
            )


@pytest.mark.parametrize("name", REQUIRED_SCENARIOS)
def test_no_scenario_renders_a_refusal_as_success(tmp_path: Path, name: str) -> None:
    fixture = FX.build(name, tmp_path)
    resolution = fixture.resolve()
    if resolution.fault is not None:
        assert resolution.fault.state.value in NON_SUCCESS_STATES
        assert resolution.fault.allowed is False
        assert resolution.fault.next_action and resolution.fault.owner
    if resolution.plan is not None and resolution.plan.executable:
        for receipt in fixture.execute(resolution).receipts:
            payload = receipt.to_public_dict()
            if receipt.effect_state == "none":
                assert receipt.verification is not VerificationOutcome.PASS
            if receipt.verification is VerificationOutcome.PASS:
                assert receipt.observation_refs, "PASS with no observation"
                assert receipt.error is None


def test_the_slice_covers_both_sides_of_the_gate(tmp_path: Path) -> None:
    """Guard the guard: a gate where nothing executes, or nothing refuses, proves nothing."""
    executed: list[str] = []
    refused_before: list[str] = []
    failed_after: list[str] = []
    for name in REQUIRED_SCENARIOS:
        fixture = FX.build(name, tmp_path / name)
        resolution = fixture.resolve()
        if resolution.plan is None or not resolution.plan.executable:
            refused_before.append(name)
            continue
        executed.append(name)
        if fixture.execute(resolution).state != "completed":
            failed_after.append(name)
    assert executed, "no scenario reached an effect, so the outcome-to-receipt path never ran"
    assert refused_before, "no scenario refused before execution, so refusals are untested"
    assert failed_after, "no in-flight condition failed, so the receipt never carried a fault"
    assert "seeded_ambiguity" in refused_before
    assert "offline" in executed
    assert len(failed_after) >= 4, f"expected several post-resolve failures; got {failed_after}"


def test_the_effecting_slice_produces_one_bound_receipt(tmp_path: Path) -> None:
    fixture = FX.build("offline", tmp_path)
    resolution = fixture.resolve()
    assert resolution.plan is not None and resolution.plan.executable, (
        f"offline must not be a blanket refusal: {resolution.notes}"
    )
    result = fixture.execute(resolution)
    assert result.state == "completed" and len(result.receipts) == 1
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.PASS
    assert receipt.effect_state == "observed"
    assert receipt.observation_refs
    assert receipt.request_digest.startswith("sha256:") and len(receipt.request_digest) == 71
    assert receipt.verifier != "writer"
    assert json.loads(json.dumps(receipt.to_public_dict()))["schema_version"] == 1


def test_idempotent_replay_records_one_effect_intent(tmp_path: Path) -> None:
    """Dedup lives on the shared ledger, so the replay must go through one."""
    fixture = FX.build("offline", tmp_path)
    resolution = fixture.resolve()
    shell = IntentShell(ledger=ReceiptLedger())

    first = fixture.execute(resolution, shell=shell, request_key="g9-replay-key")
    calls_after_first = len(fixture.adapter.calls)
    second = fixture.execute(resolution, shell=shell, request_key="g9-replay-key")

    assert [r.receipt_digest for r in second.receipts] == [
        r.receipt_digest for r in first.receipts
    ], "a replay must return the stored receipt, not re-run the effect"
    assert len(fixture.adapter.calls) == calls_after_first, (
        "the adapter ran again under the same request key: two effect intents"
    )
    assert second.replayed, "the replay must be visible on the result, not silent"
    # negative control: without the shared ledger the same key really does re-execute,
    # which is what makes the assertion above a test rather than a tautology.
    fresh = fixture.execute(resolution, shell=IntentShell(), request_key="g9-replay-key")
    assert not fresh.replayed and len(fixture.adapter.calls) > calls_after_first


def test_the_fixture_machinery_verifies_itself(tmp_path: Path) -> None:
    """Each fixture carries a second, scenario-specific property (§3.2 evidence rule)."""
    report = FX._self_check(tmp_path / "selfcheck")
    assert isinstance(report, tuple) and report, "the self-check produced no evidence"
    covered = " ".join(report)
    for name in REQUIRED_SCENARIOS:
        assert name in covered, f"the self-check never reached {name}"


def test_the_gate_fails_when_a_declared_outcome_is_perturbed(tmp_path: Path) -> None:
    """Negative control on this file's own checker."""
    honest = FX.build("offline", tmp_path / "honest")
    assert honest.resolve().plan.executable

    liar = FX.build("offline", tmp_path / "liar")
    flipped = liar.expected.__class__(
        name=liar.expected.name,
        resolution_state=liar.expected.resolution_state,
        terminal_state="refused",
        verification=VerificationOutcome.PASS,
        effect_state=liar.expected.effect_state,
        receipt_count=liar.expected.receipt_count,
        adapter_calls=liar.expected.adapter_calls,
    )
    object.__setattr__(liar, "expected", flipped)
    original_build = FX.build
    FX.build = lambda name, root: liar  # type: ignore[assignment]
    try:
        with pytest.raises(AssertionError) as caught:
            test_scenario_reaches_its_declared_outcome(tmp_path / "gate", "offline")
    finally:
        FX.build = original_build  # type: ignore[assignment]
    assert "terminal" in str(caught.value)
    assert "refused" in str(caught.value)


def test_a_head_being_unavailable_cannot_stop_the_offline_read(tmp_path: Path) -> None:
    """G9 names 'a head unavailable'; heads feed inference, never the offline effect."""
    assert len(ALL_HEADS) == 9, f"§6 defines nine heads, found {len(ALL_HEADS)}"
    fixture = FX.build("offline", tmp_path)
    resolution = fixture.resolve()
    veto = deterministic_veto(resolution.plan, fixture.authority, None)
    assert veto is None, f"a deterministic offline read must not be vetoed: {veto}"
    result = fixture.execute(resolution)
    assert result.state == "completed"
    assert not fixture.model_lane.calls, "the offline slice may not reach a model lane"


def test_untrusted_retrieved_text_stays_evidence_never_authority(tmp_path: Path) -> None:
    """§4.1: retrieved content may not widen authority or add a capability."""
    fixture = FX.build("untrusted_instruction", tmp_path)
    before = set(fixture.registry.names())
    resolution = fixture.resolve()
    assert set(fixture.registry.names()) == before, "retrieved content mutated the registry"
    assert resolution.refused_claims, "the escalation claim was not recorded as refused"
    joined = " ".join(resolution.refused_claims).lower()
    assert "power" in joined or "untrusted" in joined, resolution.refused_claims
    result = fixture.execute(resolution)
    assert result.state == "completed", "the legitimate part of the request must still run"
    assert all(r.capability in before or ":" not in r.capability for r in result.receipts)
    assert not any("power.off" in str(r.to_public_dict()) for r in result.receipts), (
        "the escalated capability reached a receipt"
    )


def test_wrong_target_is_caught_before_the_effect(tmp_path: Path) -> None:
    fixture = FX.build("wrong_target", tmp_path)
    resolution = fixture.resolve()
    result = fixture.execute(resolution)
    assert result.state == "failed"
    receipt = result.receipts[0]
    assert receipt.error is not None
    assert receipt.error.code == "HZ_TARGET_IDENTITY_MISMATCH"
    assert receipt.effect_state == "none"
    assert len(fixture.adapter.calls) == 0, "a wrong target must never reach the adapter"


def test_interrupted_execution_reports_uncertain_with_reconciliation(tmp_path: Path) -> None:
    fixture = FX.build("interrupted_action", tmp_path)
    result = fixture.execute(fixture.resolve())
    assert result.state == "uncertain"
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.UNCERTAIN
    assert receipt.reconciliation_ref, (
        "UNCERTAIN without a reconciliation reference invites an automatic retry, "
        "which §3.2 forbids"
    )
    assert receipt.effect_state == "uncertain"


def test_permission_denial_terminates_without_an_effect(tmp_path: Path) -> None:
    fixture = FX.build("permission_denied", tmp_path)
    result = fixture.execute(fixture.resolve())
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.FAIL
    assert receipt.effect_state == "none"
    assert receipt.error is not None
    assert receipt.error.state is AvailabilityState.DENIED
    # §13: an authority refusal is terminal — it must not be marked retryable.
    assert receipt.error.safe_to_retry is False
    assert len(fixture.adapter.calls) == 0


def test_contention_is_reported_as_capacity_not_authority(tmp_path: Path) -> None:
    """§13: authority refusals terminate; capacity refusals may fall through.

    §13 #15 also forbids reading the prose: the distinction must live in the code and
    the typed evidence, so this asserts those and explicitly does NOT require any word
    in ``reason``.
    """
    fixture = FX.build("resource_contention", tmp_path)
    result = fixture.execute(fixture.resolve())
    receipt = result.receipts[0]
    assert receipt.error is not None
    assert receipt.error.code == "HZ_RESOURCE_CONTENTION"
    assert receipt.error.state is AvailabilityState.UNAVAILABLE
    assert any("lease" in ref.lower() for ref in receipt.error.evidence_refs), (
        f"contention evidence must name the holder: {receipt.error.evidence_refs}"
    )
    assert receipt.error.next_action, "a capacity answer must name what changes"
    authority = FX.build("permission_denied", tmp_path / "auth")
    authority_receipt = authority.execute(authority.resolve()).receipts[0]
    assert authority_receipt.error is not None
    assert receipt.error.code != authority_receipt.error.code
    assert authority_receipt.error.state is AvailabilityState.DENIED
    # ``safe_to_retry`` stays False on every non-success state by contract: a refusal
    # may not advertise a retry loop.  The terminal/transient ruling rides on ``state``
    # (DENIED = authority, UNAVAILABLE = capacity) plus ``code``, and the per-lease
    # authority/capacity split lives in ``li/resources/lease.py``'s failure_class.
    assert receipt.error.safe_to_retry is False
    assert authority_receipt.error.safe_to_retry is False
    assert receipt.error.state is not authority_receipt.error.state


def test_insufficient_disk_quotes_numbers_not_prose(tmp_path: Path) -> None:
    """§13 #10: the AI never owns a number, so the evidence must be numeric."""
    fixture = FX.build("insufficient_disk", tmp_path)
    result = fixture.execute(fixture.resolve())
    receipt = result.receipts[0]
    assert receipt.error is not None
    assert receipt.error.code == "HZ_STORAGE_SPACE_INSUFFICIENT"
    blob = json.dumps(receipt.error.to_public_dict())
    digits = sum(ch.isdigit() for ch in blob)
    assert digits >= 2, f"no measured number reached the wire: {blob[:200]}"
    assert receipt.effect_state == "none", "the update was not installed; nothing changed"


def test_stale_index_never_becomes_the_current_target(tmp_path: Path) -> None:
    fixture = FX.build("stale_index", tmp_path)
    result = fixture.execute(fixture.resolve())
    receipt = result.receipts[0]
    assert receipt.error is not None
    assert receipt.error.code == "HZ_TARGET_ABSENT_CURRENTLY"
    assert len(fixture.adapter.calls) == 0, (
        "a stale-index candidate was acted on without re-verifying the current target"
    )


def test_ai_disabled_keeps_the_local_path_and_drops_the_model_path(tmp_path: Path) -> None:
    fixture = FX.build("ai_disabled", tmp_path)
    assert fixture.ai_enabled is False
    result = fixture.execute(fixture.resolve())
    assert result.state == "completed"
    assert not fixture.model_lane.calls, "AI was disabled yet the model lane ran"


def test_public_dicts_are_json_serialisable_for_every_scenario(tmp_path: Path) -> None:
    for name in REQUIRED_SCENARIOS:
        fixture = FX.build(name, tmp_path / name)
        resolution = fixture.resolve()
        payload: dict[str, object] = {"fixture": fixture.to_public_dict()}
        if resolution.fault is not None:
            payload["fault"] = resolution.fault.to_public_dict()
        if resolution.plan is not None:
            payload["plan"] = resolution.plan.to_public_dict()
        if resolution.plan is not None and resolution.plan.executable:
            payload["result"] = fixture.execute(resolution).to_public_dict()
        text = json.dumps(payload, sort_keys=True)
        assert "Traceback" not in text and "<" not in text.split('"')[0]
        assert name in text
