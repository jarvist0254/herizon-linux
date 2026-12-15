"""Contract invariants for ``li/hz/`` (owned by the lane root agent).

Each assertion has a paired negative control: the same constructor fed a value that
must be rejected, so a passing test cannot be vacuous.
"""
from __future__ import annotations

import json
import re

import pytest

from li.hz import (
    AVAILABILITY_STATES,
    EFFECT_CLASSES,
    NON_SUCCESS_STATES,
    POLICY_BEHAVIOR,
    TERMINAL_AVAILABILITY_STATES,
    ActionReceipt,
    AvailabilityState,
    BusinessValueError,
    CapabilityFault,
    EffectClass,
    HeadEnvelope,
    HeadName,
    Plan,
    PlanStep,
    PolicyClass,
    PrivilegeClass,
    Reversibility,
    VerificationOutcome,
    VetoDecision,
    cents_to_usd,
    decimal_quantity,
    money,
    policy_for_step,
    stable_id,
    usd_to_cents,
)
from li.hz.envelope import ConfidenceBand, EvidenceRef
from li.hz.values import canonical_digest


def test_ladder_has_seven_states_and_three_terminal_for_a_request():
    assert len(AVAILABILITY_STATES) == 7
    # ARCHITECTURE §13 #11: exactly three request-terminal states.
    assert TERMINAL_AVAILABILITY_STATES == frozenset(
        {"UNAVAILABLE", "NEEDS_SELECTION", "DENIED"}
    )
    # §13 #3: five states may never be rendered as success.
    assert NON_SUCCESS_STATES == frozenset(
        {"UNAVAILABLE", "NEEDS_SELECTION", "DISABLED", "DENIED", "NOT_CHECKED"}
    )
    assert TERMINAL_AVAILABILITY_STATES < NON_SUCCESS_STATES
    # negative control: an invented state is not silently accepted
    with pytest.raises(ValueError):
        AvailabilityState("AVAILABLE_BUT_KINDA")


def test_terminal_states_never_project_allowed(make_fault):
    for state in (
        AvailabilityState.UNAVAILABLE,
        AvailabilityState.DISABLED,
        AvailabilityState.NOT_CHECKED,
        AvailabilityState.DENIED,
    ):
        assert make_fault(state=state).allowed is False
    assert make_fault(state=AvailabilityState.AVAILABLE).allowed is True
    # negative control: no non-success state may claim retryability (§13 #13)
    for state in NON_SUCCESS_STATES:
        kwargs = {"candidates": ("a", "b")} if state == "NEEDS_SELECTION" else {}
        with pytest.raises(ValueError):
            make_fault(state=AvailabilityState(state), safe_to_retry=True, **kwargs)


def test_needs_selection_requires_candidates(make_fault):
    fault = make_fault(state=AvailabilityState.NEEDS_SELECTION, candidates=("alpha", "beta"))
    assert fault.to_public_dict()["candidates"] == ["alpha", "beta"]
    with pytest.raises(ValueError):
        make_fault(state=AvailabilityState.NEEDS_SELECTION, candidates=())


def test_structured_fault_wire_shape_is_machine_consumable(make_fault):
    payload = make_fault().to_public_dict()
    assert set(payload) >= {"state", "code", "owner", "next_action", "allowed"}
    assert payload["code"] == payload["code"].upper()
    with pytest.raises(ValueError):
        make_fault(owner="SOMEONE-ELSE")


def test_step_target_rejects_shell_text(workspace_root):
    step = PlanStep(
        step_id="s1",
        capability="files.open",
        capability_version="1",
        target="registered-file://documents/alpha.txt",
        postcondition="window observed",
    )
    assert step.effect is EffectClass.READ
    for hostile in ("cmd /c del c:\\*", "notepad.exe", "", "file:relative.txt"):
        with pytest.raises(ValueError):
            PlanStep(
                step_id="s1",
                capability="files.open",
                capability_version="1",
                target=hostile,
                postcondition="window observed",
            )


def test_postcondition_is_mandatory(workspace_root):
    with pytest.raises(ValueError):
        PlanStep(
            step_id="s1",
            capability="files.open",
            capability_version="1",
            target=workspace_root,
            postcondition="",
        )


def test_policy_class_is_derived_from_effect(make_step):
    assert policy_for_step(make_step(effect=EffectClass.READ)) is PolicyClass.OBSERVE
    assert (
        policy_for_step(make_step(effect=EffectClass.LOCAL_WRITE)) is PolicyClass.REVERSIBLE
    )
    assert (
        policy_for_step(make_step(effect=EffectClass.EXTERNAL)) is PolicyClass.CONSEQUENTIAL
    )
    # negative control: a caller cannot relabel a consequential effect by claiming observe
    with pytest.raises(ValueError):
        PolicyClass("MAYBE_FINE")


def test_policy_table_matches_architecture_text():
    assert POLICY_BEHAVIOR[PolicyClass.OBSERVE.value] == "may run under active task authority"
    assert "standing policy" in POLICY_BEHAVIOR[PolicyClass.REVERSIBLE.value]
    assert "preview" in POLICY_BEHAVIOR[PolicyClass.CONSEQUENTIAL.value]


def test_irreversible_step_needs_compensation(make_step):
    step = make_step(
        effect=EffectClass.LOCAL_WRITE,
        reversibility=Reversibility.IRREVERSIBLE,
        compensation="restore from checkpoint",
    )
    assert step.reversibility is Reversibility.IRREVERSIBLE
    with pytest.raises(ValueError):
        make_step(effect=EffectClass.LOCAL_WRITE, reversibility=Reversibility.IRREVERSIBLE)
    with pytest.raises(ValueError):
        make_step(effect=EffectClass.EXTERNAL, reversibility=Reversibility.UNKNOWN)


def test_plan_rejects_cycle_and_unknown_dependency(make_step):
    a = make_step("a")
    b = make_step("b", depends_on=("a",))
    Plan(plan_id="p1", request_id="r1", steps=(a, b))
    with pytest.raises(ValueError):
        Plan(plan_id="p1", request_id="r1", steps=(a, b, make_step("c", depends_on=("z",))))
    # ordering is the cycle guard: b before a while a depends on b is rejected
    with pytest.raises(ValueError):
        Plan(plan_id="p1", request_id="r1", steps=(b, a))


def test_head_envelope_rejects_invented_confidence_band():
    with pytest.raises(ValueError):
        HeadEnvelope(
            head=HeadName.INTENT_ROUTER,
            task_id="t",
            confidence="VERY_SURE",  # type: ignore[arg-type]
            reason="x",
        )


def test_confirmed_by_evidence_requires_authoritative_ref(workspace_root):
    observed = EvidenceRef(
        ref="evidence/window", source="observed", digest="sha256:" + "b" * 64,
        observed_at="2026-09-24T00:00:00+00:00",
    )
    HeadEnvelope(
        head=HeadName.ERROR_CLASSIFIER,
        task_id="t",
        proposal="HZ_X",
        confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
        evidence=(observed,),
        reason="ok",
    )
    with pytest.raises(ValueError):
        HeadEnvelope(
            head=HeadName.ERROR_CLASSIFIER,
            task_id="t",
            proposal="HZ_X",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(),
            reason="no evidence",
        )
    # negative control: retrieved text is never authoritative
    retrieved = EvidenceRef(
        ref="snip", source="retrieved", digest="sha256:" + "c" * 64,
        observed_at="2026-09-24T00:00:00+00:00", trust="untrusted",
    )
    with pytest.raises(ValueError):
        HeadEnvelope(
            head=HeadName.EVIDENCE_RETRIEVER,
            task_id="t",
            proposal="x",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(retrieved,),
            reason="must not promote retrieved text",
        )


def test_veto_carries_no_proposal():
    veto = VetoDecision(code="HZ_NO", reason="r", owner="HEZ", next_action="operator.review")
    env = HeadEnvelope(
        head=HeadName.VETO, task_id="t", veto=veto, reason="stopped",
    )
    assert env.vetoed and not env.promotable
    with pytest.raises(ValueError):
        HeadEnvelope(
            head=HeadName.VETO, task_id="t", proposal="attempt", veto=veto, reason="r"
        )


def test_receipt_refuses_pass_without_observation(make_receipt):
    with pytest.raises(ValueError):
        make_receipt(observation_refs=())
    with pytest.raises(ValueError):
        make_receipt(effect_state="none")
    with pytest.raises(ValueError):
        make_receipt(verifier="writer")
    good = make_receipt()
    assert good.receipt_digest.startswith("sha256:")
    assert good.to_public_dict()["verification"] == "PASS"


def test_receipt_digest_binds_the_record_it_certifies(make_receipt):
    baseline = make_receipt()
    assert make_receipt().receipt_digest == baseline.receipt_digest
    # negative control: a mutated field must move the digest, or the digest is theatre
    assert make_receipt(effect_state="dispatched").receipt_digest != baseline.receipt_digest
    assert make_receipt(task_id="task-OTHER").receipt_digest != baseline.receipt_digest
    rendered = json.loads(json.dumps(baseline.to_public_dict()))
    assert rendered["schema_version"] == 1


def test_money_is_exact_and_never_rounds():
    assert money("12.34") == 1234
    assert cents_to_usd(money("0.07")) == "0.07"
    assert usd_to_cents("1.00") == 100
    with pytest.raises(BusinessValueError):
        money("12.345")
    with pytest.raises(BusinessValueError):
        money(12.34)
    with pytest.raises(BusinessValueError):
        money("twelve dollars")
    with pytest.raises(BusinessValueError):
        money(True)


def test_decimal_quantity_rejects_hidden_rounding():
    assert decimal_quantity("7.00", unit="each", places=2) == "7.00"
    with pytest.raises(BusinessValueError):
        decimal_quantity("7.004", unit="each", places=2)


def test_stable_id_is_content_derived_and_platform_independent():
    first = stable_id("plan", "a", "b")
    assert first == stable_id("plan", "a", "b")
    assert first != stable_id("plan", "b", "a")
    assert first.startswith("plan-")


def test_canonical_digest_ignores_dict_insertion_order():
    left = canonical_digest({"a": 1, "b": [1, 2]})
    right = canonical_digest({"b": [1, 2], "a": 1})
    assert left == right
    with pytest.raises(BusinessValueError):
        canonical_digest(float("nan"))


def test_non_finite_floats_are_rejected_at_any_depth():
    """A nested NaN must not survive because the top-level guard only saw the root."""
    for payload in (
        {"refs": [float("nan")]},
        {"meta": {"peak": float("inf")}},
        [{"ok": 1}, {"ok": float("-inf")}],
    ):
        with pytest.raises(BusinessValueError):
            canonical_digest(payload)
    # negative control: the finite neighbour of each shape still digests
    assert canonical_digest({"refs": [1.5]}) == canonical_digest({"refs": [1.5]})


def test_authority_scope_is_containment_not_root_equality():
    """A granted root must admit what is inside it and nothing else, on either OS.

    The original test for this passed on Windows and was vacuous on Linux: every POSIX
    path collapses to the root ``"/"``, so root-equality let *any* absolute path
    through.  These cases are written platform-free (literal path strings, not
    ``tmp_path``) so the same assertions hold on both arms.
    """
    from li.hz.policy import path_in_scope

    inside = "/srv/herizon/documents/alpha.txt"
    assert path_in_scope(inside, "/srv/herizon") is True
    assert path_in_scope("/srv/herizon", "/srv/herizon") is True
    assert path_in_scope("registered-file:///srv/herizon/x.txt", "/srv/herizon") is True

    # a sibling directory, and the classic prefix-boundary trap
    assert path_in_scope("/srv/other/x.txt", "/srv/herizon") is False
    assert path_in_scope("/srv/herizon-evil/x.txt", "/srv/herizon") is False, (
        "startswith without a separator boundary lets a sibling escape the grant"
    )

    # Windows drive roots behave the same way, and are case-insensitive
    assert path_in_scope("E:/data/a/b.txt", "E:/data") is True
    assert path_in_scope("e:\\DATA\\a\\b.txt", "E:/data") is True
    assert path_in_scope("E:/elsewhere/a.txt", "E:/data") is False

    # UNC is a different authority in both directions
    assert path_in_scope("//fileserver/share/a.txt", "/srv/herizon") is False
    assert path_in_scope("/srv/herizon/a.txt", "//fileserver/share") is False
    assert path_in_scope("//fileserver/share/a.txt", "//fileserver/share") is True
    assert path_in_scope("//otherserver/share/a.txt", "//fileserver/share") is False

    # POSIX case is exact: folding it would silently widen a grant on Linux
    assert path_in_scope("/srv/HERIZON/x", "/srv/herizon") is False


def test_authority_refuses_an_out_of_scope_posix_target(tmp_path, make_step, make_authority):
    """The regression itself, expressed as the decision the gate must make."""
    granted = tmp_path / "allowed"
    granted.mkdir()
    sibling = tmp_path / "allowed-elsewhere"
    sibling.mkdir()
    authority = make_authority(roots=(granted.resolve().as_posix(),))
    step = make_step(target=(sibling / "x.txt").resolve().as_posix())
    fault = authority.covers(step)
    assert fault is not None, (
        "a sibling directory outside the granted root was admitted by POSIX scope"
    )
    assert fault.code == "HZ_AUTHORITY_TARGET_OUT_OF_SCOPE"
    # negative control: the genuinely-in-scope target is admitted
    ok = make_step(target=(granted / "x.txt").resolve().as_posix())
    assert authority.covers(ok) is None


def test_authority_refuses_a_unc_target_under_a_local_grant(make_step, make_authority, tmp_path):
    authority = make_authority(roots=(tmp_path.resolve().as_posix(),))
    fault = authority.covers(make_step(target="//nas/hostile/file.txt"))
    assert fault is not None
    assert fault.code == "HZ_AUTHORITY_TARGET_OUT_OF_SCOPE"


def test_unsupported_policy_class_denies_instead_of_falling_through(make_step, make_authority):
    """A ``default: return None`` arm on the fourth policy class grants by omission."""
    authority = make_authority()
    step = make_step()
    fault = authority.behavior_fault(PolicyClass.UNSUPPORTED, step)
    assert fault is not None, "Unsupported fell through to the permissive arm"
    assert fault.state is AvailabilityState.DENIED
    assert fault.code == "HZ_POLICY_CLASS_UNSUPPORTED"
    assert fault.allowed is False
    # negative control: the other three classes are decided differently, so the
    # refusal above is the policy class speaking and not an unconditional deny.
    assert authority.behavior_fault(PolicyClass.OBSERVE, step) is None
    assert authority.behavior_fault(PolicyClass.CONSEQUENTIAL, step) is None
    assert authority.behavior_fault(PolicyClass.REVERSIBLE, step) is not None


def test_effect_budget_is_enforced_against_the_plan_not_just_validated(
    make_step, make_authority
):
    """``limit_effects`` used to be range-checked in ``__post_init__`` and then read
 by nobody — a constraint that exists only in the constructor is decoration."""
    write = make_step("w1", effect=EffectClass.LOCAL_WRITE)
    read = make_step("r1", effect=EffectClass.READ)
    budget_two = make_authority(limit_effects=2)
    plan3 = Plan(
        plan_id="p3",
        request_id="r3",
        steps=(read, write, make_step("w2", effect=EffectClass.LOCAL_WRITE)),
    )
    assert budget_two.effect_budget_fault(plan3) is None  # 2 effecting steps, limit 2
    plan4 = Plan(plan_id="p4", request_id="r4", steps=tuple(
        make_step(f"x{i}", effect=EffectClass.LOCAL_WRITE) for i in range(3)
    ))
    fault = budget_two.effect_budget_fault(plan4)
    assert fault is not None
    assert fault.code == "HZ_AUTHORITY_EFFECT_LIMIT_EXCEEDED"
    assert "3 effecting step(s)" in fault.reason and "allows 2" in fault.reason
    # a read-only plan never spends the budget
    assert budget_two.effect_budget_fault(
        Plan(plan_id="p5", request_id="r5", steps=(read,))
    ) is None
    # None means "no budget declared", which is not the same as zero
    assert make_authority(limit_effects=None).effect_budget_fault(plan4) is None


def test_a_zero_effect_budget_admits_nothing_rather_than_everything(make_step, make_authority):
    write = make_step(effect=EffectClass.LOCAL_WRITE)
    zero = make_authority(limit_effects=0)
    fault = zero.effect_budget_fault(Plan(plan_id="z", request_id="z", steps=(write,)))
    assert fault is not None, "limit_effects=0 was read as unbounded"
    assert zero.effect_budget_fault(
        Plan(plan_id="z2", request_id="z2", steps=(make_step(),))
    ) is None


def test_no_network_guard_actually_blocks(no_network) -> None:
    """The shared guard must be provably live, or it is theatre.

    An earlier version patched only ``socket.socket.connect`` and
    ``socket.create_connection``.  ``http.client`` binds ``create_connection`` at
    import time, so ``urlopen`` sailed through and any test citing this fixture as
    its offline evidence was unguarded.
    """
    import socket as _socket
    import urllib.error
    import urllib.request

    with pytest.raises(AssertionError):
        urllib.request.urlopen("http://127.0.0.1:1/", timeout=2)
    with pytest.raises(AssertionError):
        urllib.request.urlopen("http://example.invalid./", timeout=2)
    with pytest.raises(AssertionError):
        _socket.create_connection(("127.0.0.1", 1), timeout=2)
    with pytest.raises(AssertionError):
        _socket.socket().connect(("127.0.0.1", 1))


def test_the_guard_is_the_thing_doing_the_blocking() -> None:
    """Negative control: without the fixture the same call fails differently.

    If this produced an ``AssertionError`` too, the test above would prove nothing.
    Port 1 on loopback is refused locally, so a real (unguarded) attempt yields
    ``URLError`` — different type, different meaning.
    """
    import urllib.error
    import urllib.request

    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen("http://127.0.0.1:1/", timeout=2)
