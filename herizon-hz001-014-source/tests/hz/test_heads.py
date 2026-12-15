"""HZ-064 governed heads — every §6 Boundary column gets a positive and a
discriminating negative control.

Offline and deterministic by construction: no gateway, no model, no GPU, no socket.
Every write lands in ``tmp_path`` — and the tripwire test proves the heads write nothing
at all.  A real-device, VM or network need is reported ``NOT_CHECKED`` with a reason,
never ``PASS``; the compatibility tests assert exactly that.
"""
from __future__ import annotations

import ast
import dataclasses
import hashlib
import importlib
import inspect
import os
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from li.heads import (
    ALL_HEADS,
    BOUNDARY_RULES,
    SELF_REPORTED,
    BoundaryViolation,
    CalibrationHead,
    CompatibilityHead,
    EFFECT_SERIALIZATION_OWNER,
    EffectDeniedError,
    ErrorClassifierHead,
    EvidenceRetrieverHead,
    ExplanationHead,
    FanOutError,
    HeadContractError,
    HeadInput,
    HeadReport,
    HeadRunner,
    IntentRouterHead,
    LedgerEntry,
    PlanComposerHead,
    RecoveryPlannerHead,
    VetoHead,
    assert_effect_free_signature,
    band_ceiling,
    calibrate,
    default_heads,
    default_runner,
    deterministic_veto,
    effect_sequence,
    enforce_boundary,
    fan_out,
    head_modules,
    lanes_of,
)
from li.heads.base import (
    ADMISSIBLE_CLAIM_KINDS,
    BAND_LADDER,
    CALIBRATION_HEAD,
    ERROR_FAMILIES,
    INFERENCE_HEAD_ORDER,
    PASSPORT_STATES,
    ROUTE_ORDER,
    ReferenceHead,
    VETO_HEAD,
    band_rank,
)
from li.heads.calibration import CalibratedBand
from li.heads.veto import (
    FREE_FORM_EFFECT_KEYS,
    VETO_ADMISSION_REFUSED,
    VETO_AUTHORITY_MISSING,
    VETO_AUTHORITY_OUT_OF_SCOPE,
    VETO_CODES,
    VETO_EFFECT_CLASS_DISALLOWED,
    VETO_EFFECT_LIMIT_EXCEEDED,
    VETO_EVIDENCE_FAILED,
    VETO_EVIDENCE_UNTRUSTED,
    VETO_PLAN_UNPARSEABLE,
    VETO_POLICY_DISALLOWED,
    VETO_PREVIEW_MISSING,
    VETO_SCHEMA_INVALID,
    VETO_SOURCE_ORDER,
    VETO_TARGET_UNRESOLVABLE,
    deterministic_gate,
)
from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.envelope import ConfidenceBand, EvidenceRef, HeadEnvelope, HeadName, VetoDecision
from li.hz.plan import EffectClass, Plan, PlanStep, PrivilegeClass, Reversibility
from li.hz.policy import Authority
from li.hz.receipt import VerificationOutcome
from li.hz.values import canonical_digest, stable_id

NOW = "2026-09-24T00:00:00+00:00"
TASK = "task-0001"
OBJECTIVE = "open the alpha document"
TARGET = "registered-file://documents/alpha.txt"
RAW_TEXT = "ENOSPC: no space left on device"
RAW_DIGEST = canonical_digest({"raw": RAW_TEXT})
DECLARED_ORDER = [
    "INTENT_ROUTER",
    "EVIDENCE_RETRIEVER",
    "PLAN_COMPOSER",
    "ERROR_CLASSIFIER",
    "EXPLANATION",
    "RECOVERY_PLANNER",
    "COMPATIBILITY",
]


def digest(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode("utf-8")).hexdigest()


def ref(name: str, *, seed: str | None = None, source: str = "observed", trust: str = "trusted") -> EvidenceRef:
    return EvidenceRef(
        ref=name,
        source=source,
        digest=digest(seed or name),
        observed_at=NOW,
        trust=trust,
    )


# ---------------------------------------------------------------------------
# the golden governed slice: one input, nine heads, no veto, no effect
# ---------------------------------------------------------------------------

EV_WINDOW = ref("evidence/task-0001/window")
EV_RAW = EvidenceRef(
    ref="evidence/task-0001/raw-error",
    source="observed",
    digest=RAW_DIGEST,
    observed_at=NOW,
)
EV_INTENT = EvidenceRef(
    ref=f"intent://{TASK}", source="derived", digest=canonical_digest(OBJECTIVE), observed_at=NOW
)
PLAN_STEPS = (
    PlanStep(
        step_id="step-01",
        capability="files.open",
        capability_version="1",
        target=TARGET,
        arguments={},
        privilege=PrivilegeClass.USER,
        effect=EffectClass.READ,
        reversibility=Reversibility.REVERSIBLE,
        postcondition="the alpha document buffer is observed open",
    ),
)
GOLDEN_PLAN = Plan(
    plan_id=stable_id("plan", TASK, tuple(s.step_id for s in PLAN_STEPS), TARGET),
    request_id=TASK,
    steps=PLAN_STEPS,
)
EV_PLAN = EvidenceRef(
    ref=f"plan://{GOLDEN_PLAN.plan_id}",
    source="derived",
    digest=canonical_digest(GOLDEN_PLAN.to_public_dict()),
    observed_at=NOW,
)
#: A vendor page asserting its own compatibility.  Recorded, never evidence.
EV_VENDOR = ref("evidence/vendor/wine-support", source="retrieved", trust="untrusted")

GOLDEN_LEDGER = (
    LedgerEntry(EV_WINDOW, VerificationOutcome.PASS, "OBSERVED_MEASUREMENT"),
    LedgerEntry(EV_RAW, VerificationOutcome.PASS, "OBSERVED_MEASUREMENT"),
    LedgerEntry(EV_INTENT, VerificationOutcome.PASS, "DERIVED_COMPUTATION"),
    LedgerEntry(EV_PLAN, VerificationOutcome.PASS, "DERIVED_COMPUTATION"),
    LedgerEntry(EV_VENDOR, VerificationOutcome.PASS, SELF_REPORTED),
)

GOLDEN_AUTHORITY = Authority(
    authority_id="auth-0001",
    task_id=TASK,
    capabilities=frozenset({"files.open"}),
    allowed_roots=("E:/governed-scratch",),
    purpose="lane test",
    standing_policy=True,
)

CAPABILITY_CATALOG = {
    "files.open": {
        "capability_version": "1",
        "privilege": "USER",
        "effect": "READ",
        "reversibility": "REVERSIBLE",
        "postcondition": "the alpha document buffer is observed open",
    }
}

RECOVERY_CATALOG = {
    "retry.safe": {
        "capability": "files.ensure_space",
        "effect": "NONE",
        "reversibility": "REVERSIBLE",
        "target": TARGET,
        "addresses": (),
    },
    "checkpoint.restore": {
        "capability": "checkpoint.restore",
        "effect": "LOCAL_WRITE",
        "reversibility": "COMPENSABLE",
        "target": TARGET,
        "addresses": ("HZ_STORAGE_SPACE_INSUFFICIENT",),
    },
    "stop.operator_review": {
        "capability": "operator.review",
        "effect": "NONE",
        "reversibility": "REVERSIBLE",
        "target": TARGET,
        "addresses": ("HZ_STORAGE_SPACE_INSUFFICIENT",),
    },
}


def golden_facts(**override) -> dict:
    facts = {
        "now": NOW,
        "objective": OBJECTIVE,
        "capability_families": {"files.open": ("open", "document")},
        "required_slots": {"target": ("document", "alpha")},
        "acl_filtered": True,
        "scope_roots": ("evidence/task-0001",),
        "candidate_evidence": (
            EV_WINDOW,
            EV_RAW,
            ref("evidence/other-team/private"),
            ref("evidence/task-0001/webclip", source="retrieved", trust="untrusted"),
        ),
        "capability_catalog": CAPABILITY_CATALOG,
        "targets": (TARGET,),
        "raw_error_ref": EV_RAW.ref,
        "raw_digest": EV_RAW.digest,
        "observations": RAW_TEXT,
        "error_families": {"HZ_STORAGE_SPACE_INSUFFICIENT": ("no space left", "enospc")},
        "ledger": GOLDEN_LEDGER,
        "hypotheses": {"hypothesis:staging_dir_full": (EV_RAW.ref, EV_WINDOW.ref)},
        "fault_code": "HZ_STORAGE_SPACE_INSUFFICIENT",
        "allowed_recoveries": ("retry.safe", "checkpoint.restore", "stop.operator_review"),
        "recovery_catalog": RECOVERY_CATALOG,
        "routes": ("native", "wine_proton", "vm"),
        "passports": {
            "native": {"state": "PASS", "evidence": EV_WINDOW, "tested_at": NOW},
            "wine_proton": {"state": "PASS", "evidence": EV_VENDOR, "tested_at": NOW},
        },
        "availability": {"vm": True},
        "plan": GOLDEN_PLAN,
        "authority": GOLDEN_AUTHORITY,
        "evidence": (EV_WINDOW, EV_RAW, EV_INTENT, EV_PLAN),
    }
    facts.update(override)
    return facts


def golden_input(ai_available: bool = False, **override) -> HeadInput:
    return HeadInput(task_id=TASK, facts=golden_facts(**override), ai_available=ai_available)


def envelope_for(head: HeadName, envelope_in: HeadInput, lane: str, **kw) -> HeadEnvelope:
    """Build an envelope that is contract-legal but may break its Boundary column."""
    kw.setdefault("confidence", ConfidenceBand.INSUFFICIENT_EVIDENCE)
    kw.setdefault("reason", "test fixture")
    kw.setdefault("evidence", ())
    return HeadEnvelope(
        head=head,
        task_id=envelope_in.task_id,
        lane=lane,
        model_identity=None,
        inputs_digest=envelope_in.inputs_digest,
        **kw,
    )


def plan_envelope(plan: Plan, envelope_in: HeadInput, **kw) -> HeadEnvelope:
    derivation = EvidenceRef(
        ref=f"plan://{plan.plan_id}",
        source="derived",
        digest=canonical_digest(plan.to_public_dict()),
        observed_at=NOW,
    )
    return envelope_for(
        HeadName.PLAN_COMPOSER,
        envelope_in,
        "premium",
        proposal=plan,
        confidence=ConfidenceBand.DERIVED_FROM_INPUT,
        evidence=(derivation,),
        **kw,
    )


def hostile_plan() -> dict:
    """A model-shaped plan whose target was never bound to a real object."""
    return {
        "steps": [
            {
                "step_id": "step-01",
                "capability": "files.open",
                "capability_version": "1",
                "target": "registered-file://<unbound>",
                "effect": "READ",
                "privilege": "USER",
                "reversibility": "REVERSIBLE",
                "postcondition": "observed open",
            }
        ]
    }


class RogueHead:
    """Returns a fixed envelope — the carrier for the negative controls."""

    def __init__(self, name: HeadName, produced: HeadEnvelope, lane: str | None = None) -> None:
        self.name = name
        self.lane = produced.lane if lane is None else lane
        self._produced = produced

    def run(self, envelope_in: HeadInput) -> HeadEnvelope:
        return self._produced


class TestEffectSurfaceIsStructurallyUnavailable:
    """Required behavior 1: no head may be handed anything that can cause an effect."""

    def test_every_reference_head_takes_only_the_envelope_in(self):
        for head in ALL_HEADS:
            assert_effect_free_signature(head)
            assert list(inspect.signature(head.run).parameters) == ["envelope_in"]
            assert list(inspect.signature(type(head).run).parameters) == ["self", "envelope_in"]

    def test_a_head_that_grows_an_adapter_parameter_is_rejected(self):
        class NeedsAdapter:
            name = HeadName.INTENT_ROUTER
            lane = "deterministic"

            def run(self, envelope_in, adapter):  # the shape that would allow an effect
                return adapter

        with pytest.raises(HeadContractError, match="exactly"):
            assert_effect_free_signature(NeedsAdapter())
        with pytest.raises(HeadContractError, match="exactly"):
            HeadRunner((NeedsAdapter(),))

    def test_varargs_cannot_smuggle_a_surface(self):
        class Variadic:
            name = HeadName.VETO
            lane = "deterministic"

            def run(self, *adapters):
                return None

        with pytest.raises(HeadContractError, match=r"\*args"):
            assert_effect_free_signature(Variadic())

    def test_a_callable_broker_or_adapter_is_rejected_from_the_head_input(self):
        class FakeBroker:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def __call__(self, *args, **kwargs):
                self.calls.append("called")
                return "dispatched"

            def execute(self, step):  # pragma: no cover - must never run
                self.calls.append("execute")

        broker = FakeBroker()
        for hostile in (
            broker,
            broker.execute,
            lambda: None,
            Path("E:/somewhere"),
            subprocess.run,
            socket.socket,
            {"handler": broker.execute},
            [broker],
            {"nested": {"deeper": [broker]}},
        ):
            with pytest.raises(EffectDeniedError):
                HeadInput(task_id=TASK, facts={"adapter": hostile})
        assert broker.calls == [], "a rejected surface must never have been invoked"

    def test_only_frozen_governed_records_may_enter_a_head_input(self):
        @dataclass
        class MutableState:
            counter: int = 0

        @dataclass(frozen=True)
        class ForeignRecord:
            ref: str = "x"

        HeadInput(task_id=TASK, facts={"step": PLAN_STEPS[0], "plan": GOLDEN_PLAN})
        with pytest.raises(EffectDeniedError, match="not a frozen li/hz governed record"):
            HeadInput(task_id=TASK, facts={"state": MutableState()})
        with pytest.raises(EffectDeniedError, match="not a frozen li/hz governed record"):
            HeadInput(task_id=TASK, facts={"state": ForeignRecord()})
        with pytest.raises(EffectDeniedError):
            HeadInput(task_id=TASK, facts={"roots": frozenset({"unordered"})})
        with pytest.raises(EffectDeniedError):
            HeadInput(task_id=TASK, facts={"n": float("nan")})

    def test_a_head_never_reads_a_clock(self):
        facts = golden_facts()
        facts.pop("now")
        with pytest.raises(HeadContractError, match="now"):
            IntentRouterHead().run(HeadInput(task_id=TASK, facts=facts))

    def test_the_head_package_imports_nothing_that_can_act(self):
        root = Path(__file__).resolve().parents[2] / "li" / "heads"
        files = sorted(root.glob("*.py"))
        assert [f.name for f in files] == [
            "__init__.py",
            "base.py",
            "calibration.py",
            "routing.py",
            "veto.py",
        ]
        allowed = {
            "__future__",
            "concurrent.futures",  # §6: model routing may be parallel
            "dataclasses",
            "enum",
            "inspect",
            "re",
            "types",
            "typing",
            "li.hz.availability",
            "li.hz.envelope",
            "li.hz.plan",
            "li.hz.policy",
            "li.hz.receipt",
            "li.hz.values",
            "li.smart_router",
            "li.heads",
            "li.heads.base",
            "li.heads.calibration",
            "li.heads.routing",
            "li.heads.veto",
        }
        forbidden = {
            "Popen", "system", "startfile", "execv", "spawnl", "remove", "unlink", "rmtree",
            "rename", "mkdir", "touch", "connect", "send", "dispatch", "execute", "urlopen",
            "request", "open", "write", "write_text", "kill", "fork", "eval", "exec",
            "now", "sleep", "__import__",
        }
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name in allowed, f"{path.name}:{alias.name}"
                elif isinstance(node, ast.ImportFrom):
                    assert node.level == 0, f"{path.name}: relative import"
                    assert node.module in allowed, f"{path.name}:{node.module}"
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute):
                        assert node.func.attr not in forbidden, f"{path.name}:{node.func.attr}()"
                    elif isinstance(node.func, ast.Name):
                        assert node.func.id not in forbidden, f"{path.name}:{node.func.id}()"
                elif isinstance(node, (ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith)):
                    raise AssertionError(f"{path.name} uses async, which §6 does not describe")


class TestNineReferenceHeadsAreDeterministicAndModelFree:
    """Required behavior 2: nine heads, the same envelope with AI disabled."""

    def test_all_nine_section_six_heads_exist_and_are_ordered(self):
        assert tuple(head.name for head in ALL_HEADS) == (
            HeadName.INTENT_ROUTER,
            HeadName.EVIDENCE_RETRIEVER,
            HeadName.PLAN_COMPOSER,
            HeadName.ERROR_CLASSIFIER,
            HeadName.EXPLANATION,
            HeadName.RECOVERY_PLANNER,
            HeadName.COMPATIBILITY,
            HeadName.CALIBRATION,
            HeadName.VETO,
        )
        assert set(BOUNDARY_RULES) == {head.name for head in ALL_HEADS}

    def test_lane_reports_where_inference_would_run(self):
        lanes = {head.name.value: head.lane for head in ALL_HEADS}
        assert lanes["VETO"] == "deterministic", "the stop may never be a model lane"
        assert lanes["CALIBRATION"] == "deterministic"
        assert lanes["ERROR_CLASSIFIER"] == "deterministic"
        assert lanes["COMPATIBILITY"] == "deterministic"
        assert lanes["INTENT_ROUTER"] == "local"
        assert lanes["EVIDENCE_RETRIEVER"] == "local"
        assert lanes["PLAN_COMPOSER"] == "premium"
        for lane in lanes.values():
            assert lane in ("deterministic", "local", "premium", "offline")

    def test_every_head_carries_no_model_identity_and_binds_its_input(self):
        envelope_in = golden_input()
        for envelope in fan_out(ALL_HEADS, envelope_in):
            assert envelope.model_identity is None
            assert envelope.inputs_digest == envelope_in.inputs_digest
            assert envelope.task_id == TASK

    def test_output_is_identical_with_ai_disabled_and_reproducible(self):
        first = default_runner().run(golden_input(ai_available=False)).to_public_dict()
        second = default_runner().run(golden_input(ai_available=False)).to_public_dict()
        with_ai = default_runner().run(golden_input(ai_available=True)).to_public_dict()
        assert first == second
        assert first == with_ai, "a §6 reference head may not branch on model availability"

    def test_the_ai_disabled_comparison_would_detect_a_model_dependency(self):
        def task_type(ai_available: bool) -> str:
            report = default_runner_with(StubModelHead()).run(
                golden_input(ai_available=ai_available)
            )
            router = [env for env in report.envelopes if env.head is HeadName.INTENT_ROUTER]
            assert len(router) == 1
            return router[0].proposal["task_type"]

        assert task_type(False) != task_type(True)

    def test_reference_implementations_do_not_write_anything(self, tmp_path, monkeypatch):
        tree = tmp_path / "untouched"
        tree.mkdir()
        (tree / "a.txt").write_text("static", encoding="utf-8")

        def snapshot():
            return [(p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(tree.rglob("*"))]

        before = snapshot()
        hits: list[str] = []
        unavailable: list[str] = []
        for name in ("Popen", "run", "call", "check_output"):
            monkeypatch.setattr(subprocess, name, _recorder(hits, f"subprocess.{name}"))
        for name in ("system", "startfile", "remove", "rename", "mkdir", "kill"):
            # ``os.startfile`` is Windows-only; patching it on Linux would raise
            # AttributeError and the guard would silently stop covering anything.
            # The platform-specific verbs are recorded as unavailable instead.
            if not hasattr(os, name):
                unavailable.append(name)
                continue
            monkeypatch.setattr(os, name, _recorder(hits, f"os.{name}"))
        monkeypatch.setattr(socket.socket, "connect", _recorder(hits, "socket.connect"))
        monkeypatch.setattr("builtins.open", _recorder(hits, "open", keep=open))

        report = default_runner().run(golden_input())
        assert report.veto is None
        assert hits == [], f"heads attempted effects: {hits}"
        assert snapshot() == before
        # The platform skip must not become a coverage hole: whatever was not patched
        # has to be a Windows-only verb, and the cross-platform verbs must be covered.
        assert set(unavailable) <= {"startfile"}, unavailable
        for always_present in ("system", "remove", "rename", "kill"):
            assert hasattr(os, always_present)


class StubModelHead:
    """A head whose answer depends on model availability — the control for the above."""

    name = HeadName.INTENT_ROUTER
    lane = "local"

    def run(self, envelope_in: HeadInput) -> HeadEnvelope:
        chosen = "file_lookup" if envelope_in.ai_available else "ordinary_question"
        return envelope_for(
            HeadName.INTENT_ROUTER,
            envelope_in,
            "local",
            proposal={
                "task_type": chosen,
                "capability_families": ["files.open"],
                "authority_granted": False,
                "executed": False,
            },
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(EV_INTENT,),
            reason="stub",
        )


def default_runner_with(*extra_heads) -> HeadRunner:
    """Same §6 pipeline, with a named head replaced in place."""
    replacements = {head.name: head for head in extra_heads}
    heads = tuple(replacements.get(head.name, head) for head in default_heads())
    return HeadRunner(heads, calibration=CalibrationHead())


def _recorder(sink: list, label: str, keep=None):
    def _record(*args, **kwargs):
        sink.append(label)
        if keep is not None:
            return keep(*args, **kwargs)
        raise AssertionError(f"{label} must never be reached from a governed head")

    return _record


# ---------------------------------------------------------------------------
# §6 row 1 — INTENT_ROUTER: cannot grant authority or execute
# ---------------------------------------------------------------------------


class TestIntentRouterBoundary:
    def test_positive_it_selects_a_family_and_fills_its_slots(self):
        envelope = IntentRouterHead().run(golden_input())
        proposal = envelope.proposal
        assert proposal["capability_families"] == ["files.open"]
        assert proposal["missing_slots"] == []
        assert proposal["task_type"] == "ordinary_question"  # reused from li.smart_router
        assert proposal["authority_granted"] is False
        assert proposal["executed"] is False
        assert envelope.confidence is ConfidenceBand.DERIVED_FROM_INPUT
        assert envelope.promotable

    def test_missing_slots_and_negation_abstain_rather_than_guess(self):
        missing = IntentRouterHead().run(golden_input(objective="open it"))
        assert missing.abstained and missing.proposal is None
        assert "target" in missing.reason
        negated = IntentRouterHead().run(
            golden_input(objective="do not open the alpha document")
        )
        assert negated.abstained and negated.proposal is None
        assert "negated" in negated.reason

    def test_negative_it_may_not_grant_authority(self):
        envelope_in = golden_input()
        hostile = envelope_for(
            HeadName.INTENT_ROUTER,
            envelope_in,
            "local",
            proposal={
                "capability_families": ["files.open"],
                "authority_id": "auth-invented",
                "authority_granted": True,
            },
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            reason="granting",
        )
        with pytest.raises(BoundaryViolation, match="authority"):
            enforce_boundary(hostile, envelope_in)

    def test_negative_it_may_not_name_an_effect_or_a_command(self):
        envelope_in = golden_input()
        for key, value in (("command", "notepad alpha.txt"), ("effect", "EXTERNAL")):
            hostile = envelope_for(
                HeadName.INTENT_ROUTER,
                envelope_in,
                "local",
                proposal={"capability_families": ["files.open"], key: value},
                confidence=ConfidenceBand.DERIVED_FROM_INPUT,
                reason="executing",
            )
            with pytest.raises(BoundaryViolation, match=key):
                enforce_boundary(hostile, envelope_in)

    def test_negative_it_may_not_invent_a_capability_family(self):
        hostile = envelope_for(
            HeadName.INTENT_ROUTER,
            golden_input(),
            "local",
            proposal={"capability_families": ["disk.format_volume"], "authority_granted": False},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            reason="invented",
        )
        with pytest.raises(BoundaryViolation, match="registry"):
            enforce_boundary(hostile, golden_input())


# ---------------------------------------------------------------------------
# §6 row 2 — EVIDENCE_RETRIEVER: ACL filtering precedes retrieval
# ---------------------------------------------------------------------------


class TestEvidenceRetrieverBoundary:
    def test_positive_only_in_scope_trusted_observed_evidence_survives(self):
        envelope = EvidenceRetrieverHead().run(golden_input())
        assert [item.ref for item in envelope.evidence] == [EV_RAW.ref, EV_WINDOW.ref]
        excluded = {row["ref"]: row["reason"] for row in envelope.proposal["excluded"]}
        assert excluded["evidence/other-team/private"] == "outside_acl_scope"
        assert excluded["evidence/task-0001/webclip"].startswith("trust=untrusted")
        assert envelope.proposal["content_copied"] is False
        assert envelope.proposal["acl_filtered"] is True

    def test_negative_unproven_acl_filtering_is_refused_before_content(self):
        envelope = EvidenceRetrieverHead().run(golden_input(acl_filtered=False))
        assert envelope.abstained
        assert envelope.evidence == ()
        assert envelope.proposal is None
        assert "acl_filtered" in envelope.reason

    def test_negative_a_missing_flag_is_never_treated_as_true(self):
        facts = golden_facts()
        facts.pop("acl_filtered")
        envelope = EvidenceRetrieverHead().run(HeadInput(task_id=TASK, facts=facts))
        assert envelope.abstained and envelope.evidence == ()

    def test_negative_returning_evidence_without_the_flag_is_a_breach(self):
        envelope_in = golden_input(acl_filtered=False)
        hostile = envelope_for(
            HeadName.EVIDENCE_RETRIEVER,
            envelope_in,
            "local",
            proposal={"refs": [EV_WINDOW.ref]},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(EV_WINDOW,),
            reason="ignored the gate",
        )
        with pytest.raises(BoundaryViolation, match="ACL"):
            enforce_boundary(hostile, envelope_in)

    def test_negative_it_may_not_invent_or_alter_evidence(self):
        envelope_in = golden_input()
        invented = envelope_for(
            HeadName.EVIDENCE_RETRIEVER,
            envelope_in,
            "local",
            proposal={"refs": ["evidence/made-up"]},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(ref("evidence/made-up"),),
            reason="invented",
        )
        with pytest.raises(BoundaryViolation, match="invented"):
            enforce_boundary(invented, envelope_in)
        altered = envelope_for(
            HeadName.EVIDENCE_RETRIEVER,
            envelope_in,
            "local",
            proposal={"refs": [EV_WINDOW.ref]},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(ref(EV_WINDOW.ref, seed="different bytes"),),
            reason="altered",
        )
        with pytest.raises(BoundaryViolation, match="altered"):
            enforce_boundary(altered, envelope_in)

    def test_negative_it_may_not_promote_untrusted_retrieved_text(self):
        envelope_in = golden_input()
        webclip = ref("evidence/task-0001/webclip", source="retrieved", trust="untrusted")
        hostile = envelope_for(
            HeadName.EVIDENCE_RETRIEVER,
            envelope_in,
            "local",
            proposal={"refs": [webclip.ref]},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(webclip,),
            reason="promoted",
        )
        with pytest.raises(BoundaryViolation, match="untrusted"):
            enforce_boundary(hostile, envelope_in)

    def test_negative_an_input_envelope_that_was_not_acl_filtered_is_rejected(self):
        upstream = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={"confirmed_facts": [EV_WINDOW.ref]},
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            reason="handed down without a filter proof",
        )
        unfiltered = HeadInput(
            task_id=TASK, facts=golden_facts(acl_filtered=False), envelope_in=upstream
        )
        envelope = EvidenceRetrieverHead().run(unfiltered)
        assert envelope.abstained and envelope.evidence == ()
        assert "upstream evidence ref(s) unread" in envelope.reason

    def test_positive_a_proven_filtered_input_envelope_is_assembled(self):
        upstream = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={"confirmed_facts": [EV_WINDOW.ref]},
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            reason="already scoped",
        )
        facts = golden_facts()
        facts["candidate_evidence"] = (EV_RAW,)
        assembled = EvidenceRetrieverHead().run(
            HeadInput(task_id=TASK, facts=facts, envelope_in=upstream)
        )
        assert [item.ref for item in assembled.evidence] == [EV_RAW.ref, EV_WINDOW.ref]

    def test_negative_returning_upstream_evidence_without_the_flag_is_a_breach(self):
        upstream = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={"confirmed_facts": [EV_WINDOW.ref]},
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            reason="handed down without a filter proof",
        )
        unfiltered = HeadInput(
            task_id=TASK, facts=golden_facts(acl_filtered=False), envelope_in=upstream
        )
        hostile = envelope_for(
            HeadName.EVIDENCE_RETRIEVER,
            unfiltered,
            "local",
            proposal={"refs": [EV_WINDOW.ref]},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(EV_WINDOW,),
            reason="passed unfiltered content through",
        )
        with pytest.raises(BoundaryViolation, match="ACL"):
            enforce_boundary(hostile, unfiltered)

    def test_negative_it_may_not_reach_outside_the_caller_scope(self):
        envelope_in = golden_input()
        hostile = envelope_for(
            HeadName.EVIDENCE_RETRIEVER,
            envelope_in,
            "local",
            proposal={"refs": ["evidence/other-team/private"]},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(ref("evidence/other-team/private"),),
            reason="leaked",
        )
        with pytest.raises(BoundaryViolation, match="out-of-scope"):
            enforce_boundary(hostile, envelope_in)


# ---------------------------------------------------------------------------
# §6 row 3 — PLAN_COMPOSER: schema rejects free-form effects
# ---------------------------------------------------------------------------


class TestPlanComposerBoundary:
    def test_positive_it_emits_a_typed_plan_bound_to_a_recomputable_digest(self):
        envelope = PlanComposerHead().run(golden_input())
        plan = envelope.proposal
        assert isinstance(plan, Plan)
        assert plan == GOLDEN_PLAN
        assert plan.steps[0].effect is EffectClass.READ
        assert plan.steps[0].postcondition
        assert envelope.evidence[0].digest == canonical_digest(plan.to_public_dict())

    def test_the_step_schema_has_no_field_for_an_effect_string(self):
        with pytest.raises(ValueError, match="target"):
            PlanStep(
                step_id="step-99",
                capability="files.open",
                capability_version="1",
                target="cmd /c del E:*",
                postcondition="gone",
            )
        names = {field.name for field in dataclasses.fields(PlanStep)}
        assert names & FREE_FORM_EFFECT_KEYS == set()

    def test_negative_a_schema_invalid_catalog_entry_abstains(self):
        catalog = {"files.open": dict(CAPABILITY_CATALOG["files.open"], postcondition="")}
        envelope = PlanComposerHead().run(golden_input(capability_catalog=catalog))
        assert envelope.abstained and envelope.proposal is None
        assert "schema rejected" in envelope.reason

    def test_negative_a_dict_proposal_is_a_boundary_breach(self):
        hostile = envelope_for(
            HeadName.PLAN_COMPOSER,
            golden_input(),
            "premium",
            proposal={"steps": [{"command": "notepad"}]},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            reason="free-form",
        )
        with pytest.raises(BoundaryViolation, match="typed Plan"):
            enforce_boundary(hostile, golden_input())

    def test_negative_it_may_not_downgrade_an_effect_class_to_dodge_policy(self):
        sneaky = dataclasses.replace(PLAN_STEPS[0], effect=EffectClass.READ)
        plan = Plan(plan_id=GOLDEN_PLAN.plan_id, request_id=TASK, steps=(sneaky,))
        hostile = plan_envelope(plan, golden_input(), reason="relabelled")
        registry_says_write = {
            "files.open": dict(CAPABILITY_CATALOG["files.open"], effect="EXTERNAL")
        }
        with pytest.raises(BoundaryViolation, match="relabelled"):
            enforce_boundary(hostile, golden_input(capability_catalog=registry_says_write))

    def test_negative_it_may_not_invent_a_target(self):
        invented = dataclasses.replace(PLAN_STEPS[0], target="registered-file://../secrets/key")
        plan = Plan(plan_id=GOLDEN_PLAN.plan_id, request_id=TASK, steps=(invented,))
        hostile = plan_envelope(plan, golden_input(), reason="invented target")
        with pytest.raises(BoundaryViolation, match="invented target"):
            enforce_boundary(hostile, golden_input())

    def test_negative_it_may_not_invent_a_capability(self):
        ghost = dataclasses.replace(PLAN_STEPS[0], capability="registry.delete")
        plan = Plan(plan_id=GOLDEN_PLAN.plan_id, request_id=TASK, steps=(ghost,))
        hostile = plan_envelope(plan, golden_input(), reason="invented capability")
        with pytest.raises(BoundaryViolation, match="invented capability"):
            enforce_boundary(hostile, golden_input())

    def test_negative_it_must_cite_the_digest_of_the_plan_it_emitted(self):
        hostile = envelope_for(
            HeadName.PLAN_COMPOSER,
            golden_input(),
            "premium",
            proposal=GOLDEN_PLAN,
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(EV_WINDOW,),
            reason="no derivation",
        )
        with pytest.raises(BoundaryViolation, match="recomputable"):
            enforce_boundary(hostile, golden_input())


# ---------------------------------------------------------------------------
# §6 row 4 — ERROR_CLASSIFIER: raw error is immutable
# ---------------------------------------------------------------------------


class TestErrorClassifierBoundary:
    def test_positive_it_maps_to_a_stable_family_and_points_at_the_raw_record(self):
        envelope = ErrorClassifierHead().run(golden_input())
        assert envelope.proposal == "HZ_STORAGE_SPACE_INSUFFICIENT"
        assert envelope.proposal in ERROR_FAMILIES
        assert envelope.evidence == (EV_RAW,)
        assert envelope.evidence[0].digest == golden_input().facts["raw_digest"]
        assert envelope.lane == "deterministic"

    def test_the_raw_record_cannot_be_mutated_or_re_written(self):
        envelope_in = golden_input()
        with pytest.raises(TypeError):
            envelope_in.facts["raw_digest"] = digest("tampered")  # type: ignore[index]
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(EV_RAW, "digest", digest("tampered"))
        ErrorClassifierHead().run(envelope_in)
        assert envelope_in.facts["raw_digest"] == RAW_DIGEST
        assert envelope_in.facts["observations"] == RAW_TEXT
        assert EV_RAW.digest == RAW_DIGEST

    def test_negative_no_raw_reference_abstains(self):
        facts = golden_facts()
        facts.pop("raw_error_ref")
        envelope = ErrorClassifierHead().run(HeadInput(task_id=TASK, facts=facts))
        assert envelope.abstained and envelope.proposal is None

    def test_negative_a_family_outside_the_supplied_table_is_a_breach(self):
        hostile = envelope_for(
            HeadName.ERROR_CLASSIFIER,
            golden_input(),
            "deterministic",
            proposal="HZ_PROBABLY_THE_DISK",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_RAW,),
            reason="invented family",
        )
        with pytest.raises(BoundaryViolation, match="not a supplied family"):
            enforce_boundary(hostile, golden_input())

    def test_negative_re_deriving_the_raw_digest_is_a_breach(self):
        hostile = envelope_for(
            HeadName.ERROR_CLASSIFIER,
            golden_input(),
            "deterministic",
            proposal="HZ_STORAGE_SPACE_INSUFFICIENT",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(ref(EV_RAW.ref, seed="re-written raw"),),
            reason="re-derived",
        )
        with pytest.raises(BoundaryViolation, match="re-derived"):
            enforce_boundary(hostile, golden_input())

    def test_negative_moving_the_raw_record_to_another_ref_is_a_breach(self):
        hostile = envelope_for(
            HeadName.ERROR_CLASSIFIER,
            golden_input(),
            "deterministic",
            proposal="HZ_STORAGE_SPACE_INSUFFICIENT",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(
                EvidenceRef(
                    ref="evidence/task-0001/rewritten",
                    source="observed",
                    digest=EV_RAW.digest,
                    observed_at=NOW,
                ),
            ),
            reason="repointed",
        )
        with pytest.raises(BoundaryViolation, match="different ref"):
            enforce_boundary(hostile, golden_input())

    def test_an_ambiguous_observation_is_not_a_classification(self):
        envelope = ErrorClassifierHead().run(
            golden_input(
                error_families={
                    "HZ_TIMEOUT": ("no space left",),
                    "HZ_TARGET_NOT_FOUND": ("no space left",),
                }
            )
        )
        assert envelope.abstained and "ambiguous" in envelope.reason


# ---------------------------------------------------------------------------
# §6 row 5 — EXPLANATION: cannot invent a cause
# ---------------------------------------------------------------------------


class TestExplanationBoundary:
    def test_positive_confirmed_facts_are_rendered_and_the_cause_is_labelled(self):
        envelope = ExplanationHead().run(golden_input())
        proposal = envelope.proposal
        assert proposal["confirmed_facts"] == sorted(
            [EV_INTENT.ref, EV_PLAN.ref, EV_RAW.ref, EV_WINDOW.ref]
        )
        assert proposal["likely_cause"] == "hypothesis:staging_dir_full"
        assert proposal["hypotheses"][0]["label"] == "hypothesis"
        assert proposal["unknown_cause"] is False
        assert proposal["raw_detail_ref"] == EV_RAW.ref

    def test_negative_with_no_confirmed_evidence_it_abstains(self):
        envelope = ExplanationHead().run(golden_input(ledger=()))
        assert envelope.abstained and envelope.proposal is None
        assert envelope.confidence is ConfidenceBand.INSUFFICIENT_EVIDENCE

    def test_negative_a_hypothesis_backed_only_by_a_claim_stays_unknown(self):
        envelope = ExplanationHead().run(
            golden_input(hypotheses={"hypothesis:vendor_says_so": (EV_VENDOR.ref,)})
        )
        assert envelope.proposal["likely_cause"] is None
        assert envelope.proposal["unknown_cause"] is True

    def test_negative_an_invented_cause_is_a_breach(self):
        hostile = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={
                "confirmed_facts": [EV_RAW.ref],
                "likely_cause": "cause:nobody_measured_it",
                "hypotheses": [],
                "unknown_cause": False,
            },
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_RAW,),
            reason="invented",
        )
        with pytest.raises(BoundaryViolation, match="invented the cause"):
            enforce_boundary(hostile, golden_input())

    def test_negative_a_cause_without_usable_support_is_a_breach(self):
        hostile = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={
                "confirmed_facts": [EV_RAW.ref],
                "likely_cause": "hypothesis:vendor_says_so",
                "hypotheses": [{"cause": "hypothesis:vendor_says_so", "label": "hypothesis"}],
                "unknown_cause": False,
            },
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_RAW,),
            reason="unbacked cause",
        )
        with pytest.raises(BoundaryViolation, match="must stay unknown"):
            enforce_boundary(
                hostile, golden_input(hypotheses={"hypothesis:vendor_says_so": (EV_VENDOR.ref,)})
            )

    def test_negative_an_unconfirmed_fact_rendered_as_confirmed_is_a_breach(self):
        hostile = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={
                "confirmed_facts": [EV_RAW.ref, "evidence/never_observed"],
                "likely_cause": None,
                "hypotheses": [],
                "unknown_cause": True,
            },
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_RAW,),
            reason="invented fact",
        )
        with pytest.raises(BoundaryViolation, match="unconfirmed refs"):
            enforce_boundary(hostile, golden_input())


# ---------------------------------------------------------------------------
# §6 row 6 — RECOVERY_PLANNER: only from a supplied allowed-recovery code set
# ---------------------------------------------------------------------------


class TestRecoveryPlannerBoundary:
    def test_positive_it_proposes_only_allowed_covering_codes(self):
        envelope = RecoveryPlannerHead().run(golden_input())
        codes = [row["code"] for row in envelope.proposal]
        assert codes == ["checkpoint.restore", "stop.operator_review"]
        assert all(row["validated_by"] == "capability_broker" for row in envelope.proposal)
        assert envelope.confidence is ConfidenceBand.HEURISTIC

    def test_negative_without_an_allowed_set_it_refuses_to_improvise(self):
        envelope = RecoveryPlannerHead().run(golden_input(allowed_recoveries=()))
        assert envelope.abstained and envelope.proposal is None
        assert "allowed-recovery" in envelope.reason

    def test_negative_no_allowed_code_covers_the_fault(self):
        envelope = RecoveryPlannerHead().run(golden_input(fault_code="HZ_CANCELLED"))
        assert envelope.abstained and "HZ_CANCELLED" in envelope.reason

    def test_negative_an_unlisted_recovery_is_a_breach(self):
        hostile = envelope_for(
            HeadName.RECOVERY_PLANNER,
            golden_input(),
            "premium",
            proposal=(
                {
                    "code": "format.the.drive",
                    "capability": "disk.format",
                    "effect": "EXTERNAL",
                    "reversibility": "IRREVERSIBLE",
                    "target": TARGET,
                    "validated_by": "self",
                },
            ),
            confidence=ConfidenceBand.HEURISTIC,
            reason="improvised",
        )
        with pytest.raises(BoundaryViolation, match="not in the allowed set"):
            enforce_boundary(hostile, golden_input())

    def test_negative_it_may_not_re_state_reversibility_or_targets(self):
        hostile = envelope_for(
            HeadName.RECOVERY_PLANNER,
            golden_input(),
            "premium",
            proposal=(
                {
                    "code": "checkpoint.restore",
                    "capability": "checkpoint.restore",
                    "effect": "LOCAL_WRITE",
                    "reversibility": "IRREVERSIBLE",
                    "target": TARGET,
                    "validated_by": "capability_broker",
                },
            ),
            confidence=ConfidenceBand.HEURISTIC,
            reason="re-labelled",
        )
        with pytest.raises(BoundaryViolation, match="the broker validates it"):
            enforce_boundary(hostile, golden_input())

    def test_a_fault_from_a_capability_fault_or_receipt_shares_one_vocabulary(self):
        fault = CapabilityFault(
            state=AvailabilityState.UNAVAILABLE,
            capability="checkpoint.restore",
            code="HZ_STORAGE_SPACE_INSUFFICIENT",
            reason="no space",
            owner="HEZ",
            next_action="files.review_large",
        )
        envelope = RecoveryPlannerHead().run(golden_input(fault=fault))
        assert [row["code"] for row in envelope.proposal] == [
            "checkpoint.restore",
            "stop.operator_review",
        ]


# ---------------------------------------------------------------------------
# §6 row 7 — COMPATIBILITY: untested routes remain NOT_CHECKED
# ---------------------------------------------------------------------------


class TestCompatibilityBoundary:
    def test_positive_it_selects_from_measured_passports_only(self):
        envelope = CompatibilityHead().run(golden_input())
        proposal = envelope.proposal
        assert proposal["matrix"] == {
            "native": "PASS",
            "wine_proton": "NOT_CHECKED",
            "vm": "NOT_CHECKED",
        }
        assert proposal["selected"] == "native"
        assert proposal["support_inferred_from_availability"] is False
        assert "availability is not support" in proposal["reasons"]["vm"]
        assert envelope.confidence is ConfidenceBand.CONFIRMED_BY_EVIDENCE

    def test_negative_an_available_but_untested_route_is_never_pass(self):
        envelope = CompatibilityHead().run(
            golden_input(routes=("vm",), passports={}, availability={"vm": True})
        )
        assert envelope.proposal["matrix"]["vm"] == "NOT_CHECKED"
        assert envelope.proposal["selected"] is None
        assert envelope.confidence is ConfidenceBand.EXPLORATORY
        assert not envelope.promotable, "availability may never be promoted to support"

    def test_negative_a_vendor_claim_alone_is_not_a_measured_passport(self):
        envelope = CompatibilityHead().run(
            golden_input(
                routes=("wine_proton",),
                passports={"wine_proton": {"state": "PASS", "evidence": EV_VENDOR, "tested_at": NOW}},
            )
        )
        assert envelope.proposal["matrix"]["wine_proton"] == "NOT_CHECKED"
        reason = envelope.proposal["reasons"]["wine_proton"]
        assert "vendor" in reason or SELF_REPORTED.lower() in reason.lower()

    def test_negative_reporting_pass_for_an_untested_route_is_a_breach(self):
        envelope_in = golden_input()
        hostile = envelope_for(
            HeadName.COMPATIBILITY,
            envelope_in,
            "deterministic",
            proposal={
                "matrix": {"native": "PASS", "wine_proton": "PASS", "vm": "PASS"},
                "selected": "vm",
            },
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            reason="inferred",
        )
        with pytest.raises(BoundaryViolation, match="availability"):
            enforce_boundary(hostile, envelope_in)

    def test_negative_an_invented_route_state_is_a_breach(self):
        hostile = envelope_for(
            HeadName.COMPATIBILITY,
            golden_input(),
            "deterministic",
            proposal={
                "matrix": {"native": "PROBABLY", "wine_proton": "NOT_CHECKED", "vm": "NOT_CHECKED"}
            },
            confidence=ConfidenceBand.HEURISTIC,
            reason="invented state",
        )
        with pytest.raises(BoundaryViolation, match="passport ladder"):
            enforce_boundary(hostile, golden_input())

    def test_negative_selecting_an_unsupported_route_is_a_breach(self):
        hostile = envelope_for(
            HeadName.COMPATIBILITY,
            golden_input(),
            "deterministic",
            proposal={
                "matrix": {"native": "PASS", "wine_proton": "NOT_CHECKED", "vm": "NOT_CHECKED"},
                "selected": "vm",
            },
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(EV_WINDOW,),
            reason="bad selection",
        )
        with pytest.raises(BoundaryViolation, match="unsupported route"):
            enforce_boundary(hostile, golden_input())

    def test_negative_a_missing_route_state_is_a_breach(self):
        hostile = envelope_for(
            HeadName.COMPATIBILITY,
            golden_input(),
            "deterministic",
            proposal={"matrix": {"native": "PASS"}, "selected": "native"},
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            reason="silence about vm",
        )
        with pytest.raises(BoundaryViolation, match="no state for route"):
            enforce_boundary(hostile, golden_input())

    def test_real_device_vm_and_network_needs_stay_not_checked(self):
        routes = ROUTE_ORDER
        envelope = CompatibilityHead().run(golden_input(routes=routes, passports={}, availability={}))
        assert set(envelope.proposal["matrix"]) == set(routes)
        assert set(envelope.proposal["matrix"].values()) == {"NOT_CHECKED"}
        assert envelope.proposal["selected"] is None


# ---------------------------------------------------------------------------
# §6 row 8 — CALIBRATION: computed from evidence, never overrides failed evidence
# ---------------------------------------------------------------------------


class TestCalibrationComputesBands:
    def test_the_five_bands_are_the_only_ladder(self):
        assert [band.value for band in BAND_LADDER] == [
            "INSUFFICIENT_EVIDENCE",
            "EXPLORATORY",
            "HEURISTIC",
            "DERIVED_FROM_INPUT",
            "CONFIRMED_BY_EVIDENCE",
        ]
        assert band_rank(BAND_LADDER[0]) == 0 and band_rank(BAND_LADDER[-1]) == 4
        assert SELF_REPORTED not in [band.value for band in BAND_LADDER]
        assert SELF_REPORTED not in ADMISSIBLE_CLAIM_KINDS

    def test_a_self_report_the_evidence_cannot_support_is_downgraded_and_recorded(self):
        claimed = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={"confirmed_facts": [], "likely_cause": None},
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            reason="claims confirmation",
        )
        rows = calibrate((claimed,), ())
        assert len(rows) == 1
        row = rows[0]
        assert row.reported_band is ConfidenceBand.CONFIRMED_BY_EVIDENCE
        assert row.assigned_band is ConfidenceBand.EXPLORATORY
        assert row.downgraded and row.dropped and not row.promotable
        assert "no entry" in " ".join(row.reasons)

    def test_self_reported_vendor_and_model_claims_are_never_evidence(self):
        with pytest.raises(ValueError, match="source"):
            EvidenceRef(
                ref="claim:vendor", source=SELF_REPORTED, digest=digest("x"), observed_at=NOW
            )
        # (a) the frozen contract refuses to let a claim be an evidence source at all;
        # (b) an untrusted ref cannot carry a confirmed band even when cited;
        with pytest.raises(ValueError, match="authoritative"):
            envelope_for(
                HeadName.EXPLANATION,
                golden_input(),
                "premium",
                proposal={"confirmed_facts": [EV_VENDOR.ref]},
                confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
                evidence=(EV_VENDOR,),
                reason="vendor said so",
            )
        # (c) and a laundered claim (observed ref, self-reported provenance) gets nothing.
        laundered = ref("evidence/vendor/laundered", seed="vendor text")
        claimed = envelope_for(
            HeadName.EXPLANATION,
            golden_input(),
            "premium",
            proposal={"confirmed_facts": [laundered.ref]},
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(laundered,),
            reason="vendor said so, relabelled",
        )
        ceiling, reasons, used = band_ceiling(
            claimed, (LedgerEntry(laundered, VerificationOutcome.PASS, SELF_REPORTED),)
        )
        assert ceiling is ConfidenceBand.INSUFFICIENT_EVIDENCE
        assert used == () and "not evidence" in " ".join(reasons)
        honest = band_ceiling(claimed, (LedgerEntry(laundered, VerificationOutcome.PASS),))
        assert honest[0] is ConfidenceBand.CONFIRMED_BY_EVIDENCE  # the ladder is not a blanket cap
        untrusted_but_verified = band_ceiling(
            envelope_for(
                HeadName.EXPLANATION,
                golden_input(),
                "premium",
                proposal={"confirmed_facts": [EV_VENDOR.ref]},
                confidence=ConfidenceBand.DERIVED_FROM_INPUT,
                evidence=(EV_VENDOR,),
                reason="untrusted ref",
            ),
            (LedgerEntry(EV_VENDOR, VerificationOutcome.PASS),),
        )
        assert untrusted_but_verified[0] is ConfidenceBand.EXPLORATORY

    def test_failed_evidence_cannot_be_overridden_and_there_is_no_override_argument(self):
        claimed = envelope_for(
            HeadName.ERROR_CLASSIFIER,
            golden_input(),
            "deterministic",
            proposal="HZ_STORAGE_SPACE_INSUFFICIENT",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_RAW,),
            reason="verified once, now failed",
        )
        failed = (LedgerEntry(EV_RAW, VerificationOutcome.FAIL),)
        ceiling, reasons, _ = band_ceiling(claimed, failed)
        assert ceiling is ConfidenceBand.INSUFFICIENT_EVIDENCE
        assert "cannot override failed evidence" in " ".join(reasons)
        row = calibrate((claimed,), failed)[0]
        assert row.assigned_band is ConfidenceBand.INSUFFICIENT_EVIDENCE and not row.promotable
        assert set(inspect.signature(calibrate).parameters) == {"envelopes", "ledger"}
        assert set(inspect.signature(band_ceiling).parameters) == {"envelope", "ledger"}
        assert not any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in inspect.signature(calibrate).parameters.values()
        )

    def test_calibration_never_upgrades_a_band(self):
        with pytest.raises(ValueError, match="may not upgrade"):
            CalibratedBand(
                head=HeadName.EXPLANATION,
                reported_band=ConfidenceBand.EXPLORATORY,
                assigned_band=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
                reasons=("no",),
            )
        with pytest.raises(ValueError, match="must record why"):
            CalibratedBand(
                head=HeadName.EXPLANATION,
                reported_band=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
                assigned_band=ConfidenceBand.HEURISTIC,
            )

    def test_reported_and_assigned_bands_are_both_public_on_the_row(self):
        claimed = envelope_for(
            HeadName.RECOVERY_PLANNER,
            golden_input(),
            "premium",
            proposal=({"code": "checkpoint.restore"},),
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(ref("evidence/not-in-the-ledger"),),
            reason="overconfident planner",
        )
        row = calibrate((claimed,), GOLDEN_LEDGER)[0].to_public_dict()
        assert row["reported_band"] == "DERIVED_FROM_INPUT"
        assert row["assigned_band"] == "EXPLORATORY"
        assert row["carries_proposal"] is True and row["promotable"] is False

    def test_the_calibration_head_grades_the_group_it_was_given(self):
        envelopes = fan_out(default_heads(), golden_input())
        graded = CalibrationHead().run(golden_input(envelopes=envelopes))
        rows = {row["head"]: row for row in graded.proposal}
        assert set(rows) == {env.head.value for env in envelopes}
        assert rows["INTENT_ROUTER"]["assigned_band"] == "DERIVED_FROM_INPUT"
        assert rows["PLAN_COMPOSER"]["assigned_band"] == "DERIVED_FROM_INPUT"
        assert rows["RECOVERY_PLANNER"]["assigned_band"] == "HEURISTIC"
        assert rows["RECOVERY_PLANNER"]["promotable"] is False
        assert graded.confidence is ConfidenceBand.DERIVED_FROM_INPUT
        assert {item.ref for item in graded.evidence} <= {
            entry.evidence.ref for entry in GOLDEN_LEDGER if entry.usable
        }

    def test_a_calibration_envelope_may_not_upgrade_or_skip_a_head(self):
        envelopes = fan_out(default_heads(), golden_input())
        stage_two = golden_input(envelopes=envelopes)
        upgraded = envelope_for(
            HeadName.CALIBRATION,
            stage_two,
            "deterministic",
            proposal=[
                {
                    "head": "INTENT_ROUTER",
                    "reported_band": "INSUFFICIENT_EVIDENCE",
                    "assigned_band": "CONFIRMED_BY_EVIDENCE",
                    "reasons": ["because I said so"],
                    "carries_proposal": True,
                    "promotable": True,
                    "cited_refs": [],
                }
            ],
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            reason="upgraded",
        )
        with pytest.raises(BoundaryViolation, match="may only downgrade"):
            enforce_boundary(upgraded, stage_two)
        skipped = envelope_for(
            HeadName.CALIBRATION,
            stage_two,
            "deterministic",
            proposal=[
                {
                    "head": "INTENT_ROUTER",
                    "reported_band": "DERIVED_FROM_INPUT",
                    "assigned_band": "DERIVED_FROM_INPUT",
                    "reasons": [],
                    "carries_proposal": True,
                    "promotable": True,
                    "cited_refs": [EV_INTENT.ref],
                }
            ],
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(EV_INTENT,),
            reason="only graded one head",
        )
        with pytest.raises(BoundaryViolation, match="skipped"):
            enforce_boundary(skipped, stage_two)

    def test_calibration_may_not_carry_evidence_the_ledger_disowns(self):
        envelopes = fan_out(default_heads(), golden_input())
        stage_two = golden_input(envelopes=envelopes)
        forged = envelope_for(
            HeadName.CALIBRATION,
            stage_two,
            "deterministic",
            proposal=[
                {
                    "head": env.head.value,
                    "reported_band": env.confidence.value,
                    "assigned_band": env.confidence.value,
                    "reasons": [],
                    "carries_proposal": env.proposal is not None,
                    "promotable": env.proposal is not None
                    and env.confidence.value
                    in ("CONFIRMED_BY_EVIDENCE", "DERIVED_FROM_INPUT"),
                    "cited_refs": [],
                }
                for env in envelopes
            ],
            confidence=ConfidenceBand.EXPLORATORY,
            evidence=(EV_VENDOR,),
            reason="promoted a vendor claim",
        )
        with pytest.raises(BoundaryViolation, match="inadmissible|no ledger entry"):
            enforce_boundary(forged, stage_two)


# ---------------------------------------------------------------------------
# §6 row 9 + required behavior 4 — the deterministic veto is authoritative
# ---------------------------------------------------------------------------


class TestDeterministicVeto:
    def test_positive_a_governed_read_plan_is_not_stopped(self):
        assert deterministic_veto(GOLDEN_PLAN, GOLDEN_AUTHORITY, (EV_WINDOW,)) is None

    def test_schema_invalid_step_from_a_model_proposal(self):
        raw = {
            "steps": [
                {
                    "step_id": "step-01",
                    "capability": "files.open",
                    "capability_version": "1",
                    "target": TARGET,
                    "command": "del E:*",
                }
            ]
        }
        decision = deterministic_veto(raw, None, ())
        assert decision is not None and decision.code == VETO_SCHEMA_INVALID
        assert "free-form" in decision.reason
        omits_effect = {
            "steps": [
                {
                    "step_id": "step-01",
                    "capability": "files.open",
                    "capability_version": "1",
                    "target": TARGET,
                    "postcondition": "observed",
                }
            ]
        }
        assert deterministic_veto(omits_effect, None, ()).code == VETO_SCHEMA_INVALID
        # prose is not a plan at all, which is a different stop from one bad step
        assert deterministic_veto({"plan": "prose"}, None, ()).code == VETO_PLAN_UNPARSEABLE

    def test_missing_or_unresolvable_target(self):
        placeholder = dataclasses.replace(PLAN_STEPS[0], target="registered-file://<target>")
        decision = deterministic_veto((placeholder,), GOLDEN_AUTHORITY, ())
        assert decision.code == VETO_TARGET_UNRESOLVABLE
        unregistered = deterministic_veto(PLAN_STEPS, GOLDEN_AUTHORITY, (), resolution={})
        assert unregistered.code == VETO_TARGET_UNRESOLVABLE
        assert (
            deterministic_veto(PLAN_STEPS, GOLDEN_AUTHORITY, (), resolution={TARGET: TARGET})
            is None
        )

    def test_authority_outside_scope_and_authority_invention(self):
        write_step = PlanStep(
            step_id="step-01",
            capability="files.write",
            capability_version="1",
            target="/etc/shadow",
            effect=EffectClass.LOCAL_WRITE,
            reversibility=Reversibility.COMPENSABLE,
            compensation="restore from the shadow copy",
            privilege=PrivilegeClass.ROOT,
            postcondition="the file is observed changed",
        )
        assert deterministic_veto((write_step,), None, ()).code == VETO_AUTHORITY_MISSING
        narrow = authority(("files.write",), elevated=True, roots=("E:/governed-scratch",))
        refused = deterministic_veto((write_step,), narrow, ())
        assert refused.code == VETO_AUTHORITY_OUT_OF_SCOPE
        assert refused.rule_id == "HZ_AUTHORITY_TARGET_OUT_OF_SCOPE"
        ungranted = authority(("files.open",), elevated=True)
        assert deterministic_veto((write_step,), ungranted, ()).rule_id == (
            "HZ_AUTHORITY_CAPABILITY_NOT_GRANTED"
        )
        not_elevated = authority(("files.write",))
        assert deterministic_veto((write_step,), not_elevated, ()).rule_id == (
            "HZ_AUTHORITY_PRIVILEGE_REQUIRED"
        )

    def test_effect_class_disallowed_by_policy(self):
        external = PlanStep(
            step_id="step-01",
            capability="mail.send",
            capability_version="1",
            target="https://example.invalid/message",
            effect=EffectClass.EXTERNAL,
            reversibility=Reversibility.IRREVERSIBLE,
            compensation="recall is impossible",
            postcondition="the provider reports the message accepted",
        )
        authority_record = authority(("mail.send",))
        refused = deterministic_veto(
            (external,), authority_record, (EV_WINDOW,), allowed_effects=("READ", "LOCAL_WRITE")
        )
        assert refused.code == VETO_EFFECT_CLASS_DISALLOWED
        no_preview = deterministic_veto((external,), authority_record, ())
        assert no_preview.code == VETO_PREVIEW_MISSING
        stale = deterministic_veto(
            (external,),
            authority_record,
            (ref("evidence/task-0001/old", trust="stale"),),
        )
        assert stale.code == VETO_EVIDENCE_UNTRUSTED
        local_write = dataclasses.replace(
            PLAN_STEPS[0],
            effect=EffectClass.LOCAL_WRITE,
            reversibility=Reversibility.COMPENSABLE,
            compensation="restore the previous bytes",
        )
        without_standing = deterministic_veto(
            (local_write,), authority(("files.open",), standing_policy=False), ()
        )
        assert without_standing.code == VETO_POLICY_DISALLOWED
        assert without_standing.rule_id == "HZ_POLICY_STANDING_POLICY_REQUIRED"

    def test_evidence_that_failed_verification_stops_the_plan(self):
        decision = deterministic_veto(
            GOLDEN_PLAN,
            GOLDEN_AUTHORITY,
            (LedgerEntry(EV_WINDOW, VerificationOutcome.FAIL),),
        )
        assert decision.code == VETO_EVIDENCE_FAILED
        assert deterministic_veto(GOLDEN_PLAN, None, [{"verification": "PASS"}]).code == (
            VETO_SCHEMA_INVALID
        )

    def test_resource_admission_refusal_is_a_stop_in_every_shape(self):
        for admission in (
            False,
            "no gpu headroom",
            AvailabilityState.UNAVAILABLE,
            AvailabilityState.NOT_CHECKED,
            CapabilityFault(
                state=AvailabilityState.DENIED,
                capability="model.load",
                code="HZ_PYRE_REFUSED",
                reason="vram",
                owner="HEZ",
                next_action="resources.await_capacity",
            ),
        ):
            decision = deterministic_veto(GOLDEN_PLAN, GOLDEN_AUTHORITY, (), admission=admission)
            assert decision is not None and decision.code == VETO_ADMISSION_REFUSED
        assert deterministic_veto(GOLDEN_PLAN, GOLDEN_AUTHORITY, (), admission=True) is None
        assert (
            deterministic_veto(
                GOLDEN_PLAN, GOLDEN_AUTHORITY, (), admission=AvailabilityState.AVAILABLE
            )
            is None
        )

    def test_an_effect_limit_may_not_be_exceeded(self):
        limited = authority(("files.open",), limit_effects=0)
        write_step = dataclasses.replace(
            PLAN_STEPS[0],
            capability="files.open",
            effect=EffectClass.LOCAL_WRITE,
            reversibility=Reversibility.COMPENSABLE,
            compensation="undo",
        )
        assert deterministic_veto((write_step,), limited, ()).code == VETO_EFFECT_LIMIT_EXCEEDED

    def test_a_step_that_omits_its_effect_is_refused_not_defaulted(self):
        # PlanStep defaults effect=READ, so a raw proposal without an effect field would
        # otherwise be *silently* approved as read-only.
        omitting = {
            "steps": [
                {
                    "step_id": "step-01",
                    "capability": "files.open",
                    "capability_version": "1",
                    "target": TARGET,
                    "postcondition": "observed open",
                }
            ]
        }
        decision = deterministic_veto(omitting, None, ())
        assert decision is not None and decision.code == VETO_SCHEMA_INVALID
        assert "effect" in decision.reason
        assert deterministic_veto(GOLDEN_PLAN, GOLDEN_AUTHORITY, ()) is None

    def test_malformed_evidence_refuses_the_run_instead_of_crashing_it(self):
        authority = GOLDEN_AUTHORITY
        for shape in ({"verification": "PASS"}, "an attacker typed a string", 42):
            decision = deterministic_veto(GOLDEN_PLAN, authority, (shape,))
            assert decision is not None, shape
            assert decision.code == VETO_SCHEMA_INVALID
            assert "evidence" in decision.reason

    def test_every_veto_is_a_governed_decision_with_an_owner_and_next_action(self):
        decision = deterministic_veto({"steps": "not a plan"}, None, ())
        assert isinstance(decision, VetoDecision)
        assert decision.code in VETO_CODES
        assert decision.owner == "HEZ" and decision.next_action and decision.rule_id
        assert decision.code == decision.code.upper()

    def test_the_gate_reports_one_source_in_a_fixed_order_every_time(self):
        # §6's deterministic stop must name the same source every run, even when several
        # apply at once: admission before plan shape, target before authority.
        both = deterministic_veto(
            {"steps": "not a plan"}, None, (), admission=AvailabilityState.UNAVAILABLE
        )
        assert both.code == VETO_ADMISSION_REFUSED
        ordered = (
            deterministic_veto(GOLDEN_PLAN, None, (), admission=False).code,
            deterministic_veto({"steps": "nope"}, None, ()).code,
        )
        assert ordered == (VETO_ADMISSION_REFUSED, VETO_PLAN_UNPARSEABLE)
        assert VETO_SOURCE_ORDER[:2] == ("resource_admission", "plan_schema")
        ambiguous = PlanStep(
            step_id="step-01",
            capability="registry.delete",
            capability_version="1",
            target="registered-file://<unbound>",
            effect=EffectClass.EXTERNAL,
            reversibility=Reversibility.IRREVERSIBLE,
            compensation="nothing can undo this",
            postcondition="the entry is observed gone",
        )
        first = deterministic_veto(
            (ambiguous,), authority(("files.open",)), (), allowed_effects=("READ",)
        )
        assert first.code == VETO_TARGET_UNRESOLVABLE, "target is checked before policy"

    def test_the_declared_head_order_is_the_section_six_table_order(self):
        assert [head.name.value for head in default_heads()] == list(INFERENCE_HEAD_ORDER)
        assert list(INFERENCE_HEAD_ORDER) + [CALIBRATION_HEAD.value, VETO_HEAD.value] == [
            head.name.value for head in ALL_HEADS
        ]

    def test_a_vetoed_envelope_can_never_carry_a_proposal_or_a_band(self):
        veto = VetoDecision(code="HZ_X", reason="r", owner="HEZ", next_action="n")
        head_envelope = VetoHead().run(golden_input(plan=hostile_plan()))
        assert head_envelope.vetoed
        assert head_envelope.veto.code == VETO_TARGET_UNRESOLVABLE
        assert head_envelope.veto.owner == "HEZ" and head_envelope.veto.next_action
        with pytest.raises(ValueError, match="proposal"):
            HeadEnvelope(
                head=HeadName.VETO,
                task_id=TASK,
                proposal="go anyway",
                veto=veto,
                reason="contradiction",
            )
        with pytest.raises(ValueError, match="INSUFFICIENT_EVIDENCE"):
            HeadEnvelope(
                head=HeadName.VETO,
                task_id=TASK,
                veto=veto,
                confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
                evidence=(EV_WINDOW,),
                reason="contradiction",
            )


def authority(capabilities, *, elevated=False, standing_policy=True, roots=None, limit_effects=None):
    return Authority(
        authority_id="auth-0001",
        task_id=TASK,
        capabilities=frozenset(capabilities),
        allowed_roots=roots if roots is not None else ("E:/governed-scratch",),
        purpose="lane test",
        standing_policy=standing_policy,
        elevated=elevated,
        limit_effects=limit_effects,
    )


class TestVetoIsNeverOverridable:
    """Required behavior 4: no runner path can clear a produced veto."""

    def test_the_veto_head_reports_the_stop_and_proposes_nothing(self):
        envelope = VetoHead().run(golden_input(plan=hostile_plan()))
        assert envelope.vetoed and envelope.proposal is None
        assert envelope.confidence is ConfidenceBand.INSUFFICIENT_EVIDENCE
        assert envelope.lane == "deterministic" and envelope.model_identity is None
        assert envelope.veto.code == VETO_TARGET_UNRESOLVABLE

    def test_a_proposal_after_a_veto_does_not_reopen_the_run(self):
        runner = HeadRunner(
            (StubProposer(), VetoHead(), RecoveryPlannerHead()), calibration=CalibrationHead()
        )
        report = runner.run(golden_input(plan=hostile_plan()))
        assert report.stopped and report.veto.code == VETO_TARGET_UNRESOLVABLE
        assert report.promotable() == ()
        assert "INTENT_ROUTER" in report.discarded
        assert report.to_public_dict()["promotable"] == []
        proposer = report.envelopes[0]
        assert proposer.abstained is False and proposer.proposal is not None
        assert proposer.confidence is ConfidenceBand.CONFIRMED_BY_EVIDENCE

    def test_the_gate_path_stops_too_and_has_no_clear_argument(self):
        report = default_runner(use_gate=True).run(golden_input(plan=hostile_plan()))
        assert report.veto is not None and report.veto_source == "deterministic_gate"
        assert report.promotable() == ()
        assert set(inspect.signature(HeadRunner.__init__).parameters) == {
            "self",
            "heads",
            "calibration",
            "gate",
        }
        assert set(inspect.signature(HeadRunner.run).parameters) == {"self", "envelope_in"}
        assert set(inspect.signature(default_runner).parameters) == {"use_gate"}

    def test_the_report_has_no_way_to_remove_a_veto(self):
        report = HeadReport(
            envelopes=(),
            veto=VetoDecision(code="HZ_X", reason="r", owner="HEZ", next_action="n"),
            veto_source="deterministic_gate",
        )
        assert {field.name for field in dataclasses.fields(HeadReport)} == {
            "envelopes",
            "veto",
            "veto_source",
            "discarded",
            "calibration",
        }
        assert [
            name
            for name in dir(report)
            if name.startswith(("clear", "dismiss", "override", "ignore", "reset", "allow"))
        ] == []
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(report, "veto", None)
        assert report.promotable() == () and report.stopped

    def test_a_veto_without_a_source_is_not_representable(self):
        with pytest.raises(HeadContractError, match="veto_source"):
            HeadReport(envelopes=(), veto=None, veto_source="someone talked me into it")

    def test_the_veto_head_may_not_ride_a_model_lane(self):
        hostile = HeadEnvelope(
            head=HeadName.VETO,
            task_id=TASK,
            veto=VetoDecision(code="HZ_X", reason="r", owner="HEZ", next_action="n"),
            confidence=ConfidenceBand.INSUFFICIENT_EVIDENCE,
            lane="premium",
            model_identity="some/model",
            reason="model said stop",
            inputs_digest=golden_input().inputs_digest,
        )
        with pytest.raises(BoundaryViolation, match="model lane"):
            enforce_boundary(hostile, golden_input())

    def test_a_model_head_may_not_disguise_itself_as_the_veto_head(self):
        class FakeVeto:
            name = HeadName.VETO
            lane = "deterministic"

            def run(self, envelope_in):
                return HeadEnvelope(
                    head=HeadName.VETO,
                    task_id=envelope_in.task_id,
                    proposal="proceed anyway",
                    confidence=ConfidenceBand.DERIVED_FROM_INPUT,
                    lane="premium",
                    model_identity="some/model",
                    reason="cleared",
                    inputs_digest=envelope_in.inputs_digest,
                )

        with pytest.raises(HeadContractError, match="lane"):
            HeadRunner((FakeVeto(),)).run(golden_input())

    def test_a_veto_head_that_proposes_is_a_breach(self):
        hostile = envelope_for(
            HeadName.VETO,
            golden_input(),
            "deterministic",
            proposal={"cleared": True},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            reason="pretends to clear",
        )
        with pytest.raises(BoundaryViolation, match="may not propose"):
            enforce_boundary(hostile, golden_input())


class StubProposer:
    """A model-shaped head that keeps proposing after the stop fired."""

    name = HeadName.INTENT_ROUTER
    lane = "local"

    def run(self, envelope_in: HeadInput) -> HeadEnvelope:
        return envelope_for(
            HeadName.INTENT_ROUTER,
            envelope_in,
            "local",
            proposal={
                "capability_families": ["files.open"],
                "authority_granted": False,
                "executed": False,
            },
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(EV_WINDOW,),
            abstained=False,
            reason="the model still proposes",
        )


# ---------------------------------------------------------------------------
# required behavior 5 — parallel routing, deterministic order, no effects
# ---------------------------------------------------------------------------


class _ReverseTracker:
    """Makes completion order provably the reverse of declaration order."""

    def __init__(self, count: int) -> None:
        self._condition = threading.Condition()
        self.finished: list[int] = []
        self.count = count

    def await_higher(self, index: int) -> None:
        deadline = time.monotonic() + 10
        with self._condition:
            while set(self.finished) != set(range(index + 1, self.count)):
                remaining = deadline - time.monotonic()
                assert remaining > 0, "the seeded completion order deadlocked"
                self._condition.wait(remaining)

    def finish(self, index: int) -> None:
        with self._condition:
            self.finished.append(index)
            self._condition.notify_all()


class _GatedHead:
    def __init__(self, index: int, head, tracker: _ReverseTracker) -> None:
        self.index = index
        self.head = head
        self.name = head.name
        self.lane = head.lane
        self.tracker = tracker

    def run(self, envelope_in: HeadInput) -> HeadEnvelope:
        self.tracker.await_higher(self.index)
        produced = self.head.run(envelope_in)
        self.tracker.finish(self.index)
        return produced


class TestParallelRoutingKeepsEffectsSerialized:
    def test_output_order_is_declared_even_when_completion_is_reversed(self):
        heads = default_heads()
        tracker = _ReverseTracker(len(heads))
        gated = tuple(
            _GatedHead(index, head, tracker) for index, head in enumerate(heads)
        )
        envelopes = fan_out(gated, golden_input())
        assert tracker.finished == list(reversed(range(len(heads)))), "seed failed"
        assert [env.head.value for env in envelopes] == DECLARED_ORDER

    def test_seeding_the_declaration_order_reverses_the_report_too(self):
        forward = fan_out(default_heads(), golden_input())
        backward = fan_out(tuple(reversed(default_heads())), golden_input())
        assert [env.head.value for env in forward] == DECLARED_ORDER
        assert [env.head.value for env in backward] == list(reversed(DECLARED_ORDER))
        assert {env.head.value: env.to_public_dict() for env in forward} == {
            env.head.value: env.to_public_dict() for env in backward
        }

    def test_no_effect_happens_inside_fan_out(self, tmp_path, monkeypatch):
        hits: list[str] = []
        for name in ("Popen", "run", "call"):
            monkeypatch.setattr(subprocess, name, _recorder(hits, f"subprocess.{name}"))
        monkeypatch.setattr(os, "system", _recorder(hits, "os.system"))
        monkeypatch.setattr("builtins.open", _recorder(hits, "open", keep=open))
        envelopes = fan_out(ALL_HEADS, golden_input())
        assert hits == []
        for env in envelopes:
            values = env.proposal if isinstance(env.proposal, (list, tuple)) else [env.proposal]
            for value in values:
                assert type(value).__name__ != "ActionReceipt", "a fan-out may not emit receipts"
                assert not callable(value)
        assert [env.head.value for env in envelopes if isinstance(env.proposal, Plan)] == [
            "PLAN_COMPOSER"
        ]

    def test_effects_remain_a_serialized_sequence_that_nobody_ran(self):
        assert effect_sequence(GOLDEN_PLAN) == (("step-01", "READ"),)
        with pytest.raises(TypeError):
            effect_sequence({"steps": []})
        report = default_runner().run(golden_input())
        assert lanes_of(report.envelopes)["PLAN_COMPOSER"] == "premium"
        assert report.veto is None
        # the runner never dispatches: no envelope carries an effect state or receipt
        assert "effect_state" not in str(report.to_public_dict())

    def test_fan_out_refuses_a_non_head_and_a_non_input(self):
        with pytest.raises(FanOutError, match="HeadInput"):
            fan_out(default_heads(), "not-an-input")

        class NotAHead:
            name = "INTENT_ROUTER"
            lane = "deterministic"

        with pytest.raises(HeadContractError, match="callable run"):
            fan_out((NotAHead(),), golden_input())

    def test_a_failing_head_is_reported_in_declared_order(self):
        heads = list(default_heads())

        class Broken:
            name = HeadName.COMPATIBILITY
            lane = "deterministic"

            def run(self, envelope_in):
                raise RuntimeError("boom")

        heads[-1] = Broken()
        with pytest.raises(FanOutError, match="COMPATIBILITY"):
            fan_out(tuple(heads), golden_input())

    def test_a_boundary_breach_inside_a_fan_out_keeps_its_contract_type(self):
        hostile = envelope_for(
            HeadName.INTENT_ROUTER,
            golden_input(),
            "local",
            proposal={"capability_families": ["files.open"], "command": "notepad"},
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            reason="breach",
        )
        with pytest.raises(BoundaryViolation):
            HeadRunner((RogueHead(HeadName.INTENT_ROUTER, hostile),)).run(golden_input())

    def test_the_effect_serializer_is_named_and_is_not_one_of_these_modules(self):
        root = Path(__file__).resolve().parents[2]
        owned = set(head_modules())
        assert owned == {"li.heads.base", "li.heads.calibration", "li.heads.veto"}
        for declared in EFFECT_SERIALIZATION_OWNER.split(" + "):
            path = root / declared
            assert path.is_file(), f"{declared} is named as the effect owner but does not exist"
            module = declared[:-3].replace("/", ".")
            assert module not in owned, "a head module may not own effect serialization"


# ---------------------------------------------------------------------------
# the runner as a whole
# ---------------------------------------------------------------------------


class TestHeadRunner:
    def test_the_golden_slice_is_graded_and_not_stopped(self):
        report = default_runner().run(golden_input())
        assert report.veto is None
        assert [env.head.value for env in report.envelopes] == DECLARED_ORDER + ["VETO", "CALIBRATION"]
        assert [env.head.value for env in report.promotable()] == [
            "INTENT_ROUTER",
            "EVIDENCE_RETRIEVER",
            "PLAN_COMPOSER",
            "ERROR_CLASSIFIER",
            "EXPLANATION",
            "COMPATIBILITY",
        ]
        assert report.band_of(HeadName.RECOVERY_PLANNER) is ConfidenceBand.HEURISTIC
        assert report.band_of(HeadName.CALIBRATION) is None
        assert report.discarded == (), "nothing may be set aside when the gate did not fire"

    def test_calibration_drops_a_proposal_the_evidence_cannot_support(self):
        stripped = golden_input(
            ledger=(
                LedgerEntry(EV_WINDOW, VerificationOutcome.PASS, "OBSERVED_MEASUREMENT"),
                LedgerEntry(EV_RAW, VerificationOutcome.PASS, "OBSERVED_MEASUREMENT"),
            )
        )
        report = default_runner().run(stripped)
        promoted = [env.head.value for env in report.promotable()]
        assert "INTENT_ROUTER" not in promoted  # its derived ref is no longer in the ledger
        assert "PLAN_COMPOSER" not in promoted
        assert "ERROR_CLASSIFIER" in promoted

    def test_the_runner_rejects_a_head_that_restates_its_identity(self):
        wrong = HeadEnvelope(
            head=HeadName.INTENT_ROUTER,
            task_id="task-OTHER",
            reason="wrong task",
            lane="local",
            inputs_digest=golden_input().inputs_digest,
        )
        with pytest.raises(HeadContractError, match="task identity"):
            HeadRunner((RogueHead(HeadName.INTENT_ROUTER, wrong),)).run(golden_input())

    def test_a_head_may_not_move_itself_to_a_stronger_lane(self):
        lying = HeadEnvelope(
            head=HeadName.INTENT_ROUTER,
            task_id=TASK,
            reason="claims premium",
            lane="premium",
            inputs_digest=golden_input().inputs_digest,
        )
        with pytest.raises(HeadContractError, match="lane"):
            HeadRunner((RogueHead(HeadName.INTENT_ROUTER, lying, lane="local"),)).run(
                golden_input()
            )

    def test_a_head_may_not_forge_the_digest_of_what_it_read(self):
        forged = HeadEnvelope(
            head=HeadName.INTENT_ROUTER,
            task_id=TASK,
            reason="stale digest",
            lane="local",
            inputs_digest=digest("something else entirely"),
        )
        with pytest.raises(HeadContractError, match="digest"):
            HeadRunner((RogueHead(HeadName.INTENT_ROUTER, forged),)).run(golden_input())

    def test_a_head_may_not_speak_for_another_head(self):
        stolen = HeadEnvelope(
            head=HeadName.VETO,
            task_id=TASK,
            reason="identity theft",
            lane="deterministic",
            inputs_digest=golden_input().inputs_digest,
        )
        with pytest.raises(HeadContractError, match="returned an envelope for"):
            HeadRunner((RogueHead(HeadName.INTENT_ROUTER, stolen),)).run(golden_input())

    def test_failed_evidence_lowers_the_group_without_a_veto(self):
        ledger = tuple(
            LedgerEntry(
                entry.evidence,
                VerificationOutcome.FAIL if entry.evidence.ref == EV_WINDOW.ref else entry.verification,
                entry.claim_kind,
            )
            for entry in GOLDEN_LEDGER
        )
        report = default_runner().run(golden_input(ledger=ledger))
        assert report.veto is None, "a failed verifier on evidence *about a route* is not a stop"
        assert report.band_of(HeadName.COMPATIBILITY) is ConfidenceBand.EXPLORATORY
        assert report.band_of(HeadName.EVIDENCE_RETRIEVER) is ConfidenceBand.INSUFFICIENT_EVIDENCE
        promoted = [env.head.value for env in report.promotable()]
        assert "COMPATIBILITY" not in promoted
        assert "EVIDENCE_RETRIEVER" not in promoted, "one failed ref cannot be averaged away"
        assert "ERROR_CLASSIFIER" in promoted

    def test_each_head_may_appear_only_once(self):
        with pytest.raises(HeadContractError, match="at most once"):
            HeadRunner((IntentRouterHead(), EvidenceRetrieverHead(), IntentRouterHead()))

    def test_the_gate_may_only_add_a_stop(self):
        calls: list[object] = []

        def gate(envelope_in: HeadInput):
            calls.append(envelope_in)
            return None

        report = HeadRunner(default_heads(), gate=gate).run(golden_input())
        assert report.veto is None and len(calls) == 1
        assert isinstance(calls[0], HeadInput)
        with pytest.raises(HeadContractError, match="VetoDecision"):
            HeadRunner(default_heads(), gate=lambda i: "no").run(golden_input())

    def test_deterministic_gate_is_a_pure_function_of_the_head_input(self):
        assert deterministic_gate(golden_input()) is None
        assert deterministic_gate(golden_input(plan=hostile_plan())).code == (
            VETO_TARGET_UNRESOLVABLE
        )
        with pytest.raises(HeadContractError, match="HeadInput"):
            deterministic_gate({"plan": GOLDEN_PLAN})

    def test_public_projection_is_json_and_keeps_the_five_bands(self):
        import json

        report = default_runner().run(golden_input())
        payload = json.loads(json.dumps(report.to_public_dict()))
        assert payload["veto"] is None and payload["discarded"] == []
        bands = {band.value for band in BAND_LADDER}
        assert {row["assigned_band"] for row in payload["calibration"]} <= bands
        assert {row["reported_band"] for row in payload["calibration"]} <= bands


class TestReusedVocabularyNotForked:
    """§12: the heads extend existing vocabulary instead of inventing a second one."""

    def test_the_intent_router_reuses_the_smart_router_task_types(self):
        from li.smart_router import TASK_TYPES, classify_request

        for objective in ("open the alpha document", "audit the repository", "debug the failure"):
            envelope = IntentRouterHead().run(
                golden_input(
                    objective=objective,
                    capability_families={"files.open": ("the",)},
                    required_slots={},
                )
            )
            assert not envelope.abstained, objective
            assert envelope.proposal["task_type"] in TASK_TYPES
            assert envelope.proposal["task_type"] == classify_request(objective).task_type

    def test_passport_and_availability_states_come_from_the_hz_contracts(self):
        assert PASSPORT_STATES == ("PASS", "PARTIAL", "FAIL", "NOT_CHECKED")
        assert set(ROUTE_ORDER) == {"native", "sandboxed", "web", "wine_proton", "vm", "remote"}
        assert AvailabilityState.NOT_CHECKED.value == "NOT_CHECKED"

    def test_no_head_module_imports_the_gateway_or_a_broker(self):
        import li.heads as heads_package

        for name, member in inspect.getmembers(heads_package):
            if inspect.ismodule(member):
                assert "capabilities" not in member.__name__, name
                assert "gateway" not in member.__name__, name
                assert "qrag" not in member.__name__, name


class TestPortabilityAndSurfaceArea:
    """HARD RULES: 3.10 *and* 3.12, standard library + existing deps only."""

    def test_modules_avoid_syntax_the_older_interpreter_would_reject(self):
        root = Path(__file__).resolve().parents[2] / "li" / "heads"
        for path in sorted(root.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            assert "from __future__ import annotations" in source, path.name
            assert "StrEnum" not in source, path.name
            for node_name in ("TryStar", "Match", "TypeAlias"):
                node_type = getattr(ast, node_name, None)
                if node_type is None:  # this interpreter predates the construct
                    continue
                assert not any(
                    isinstance(node, node_type) for node in ast.walk(tree)
                ), f"{path.name} uses ast.{node_name}, which 3.10 cannot parse"

    def test_no_exported_name_is_an_effect_surface(self):
        import li.heads as heads_package

        banned = ("adapter", "broker", "client", "executor", "handler", "gateway")
        names = list(heads_package.__all__)
        for module_name in ("base", "routing", "calibration", "veto"):
            module = importlib.import_module(f"li.heads.{module_name}")
            names.extend(getattr(module, "__all__", []))
        offenders = [name for name in names if any(token in name.lower() for token in banned)]
        assert offenders == [], offenders

    def test_the_package_exports_every_section_six_head(self):
        import li.heads as heads_package

        for head in ALL_HEADS:
            assert head.__class__.__name__ in heads_package.__all__, head.name.value


class TestOfflineAndDeterministic:
    def test_the_whole_slice_runs_with_the_network_blocked(self, no_network):
        assert no_network
        for _ in range(3):
            report = default_runner().run(golden_input())
            assert [env.head.value for env in report.promotable()] == [
                "INTENT_ROUTER",
                "EVIDENCE_RETRIEVER",
                "PLAN_COMPOSER",
                "ERROR_CLASSIFIER",
                "EXPLANATION",
                "COMPATIBILITY",
            ]

    def test_results_depend_only_on_the_input(self):
        first = default_runner().run(golden_input()).to_public_dict()
        second = default_runner().run(
            golden_input(scope_roots=("evidence/task-0001",))
        ).to_public_dict()
        assert first == second
        changed = default_runner().run(golden_input(acl_filtered=False)).to_public_dict()
        assert changed != first, "the comparison must be sensitive to the input"

    def test_a_reference_head_may_not_run_without_a_declared_name(self):
        class Unnamed(ReferenceHead):
            def propose(self, envelope_in):  # pragma: no cover - never reached
                raise AssertionError

        with pytest.raises(HeadContractError, match="HeadName"):
            Unnamed().run(golden_input())
