"""Governed-head typed envelope — ARCHITECTURE.md §6.

Every head (intent router, evidence retriever, plan composer, error classifier,
explanation, recovery planner, compatibility, calibration, veto) returns a
``HeadEnvelope``.  ``VetoDecision`` is the only object a deterministic policy or the
verifier produces, and a produced veto is never overridable by a model head.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from li.hz.plan import Plan
from li.hz.receipt import VerificationOutcome


class HeadName(str, Enum):
    INTENT_ROUTER = "INTENT_ROUTER"
    EVIDENCE_RETRIEVER = "EVIDENCE_RETRIEVER"
    PLAN_COMPOSER = "PLAN_COMPOSER"
    ERROR_CLASSIFIER = "ERROR_CLASSIFIER"
    EXPLANATION = "EXPLANATION"
    RECOVERY_PLANNER = "RECOVERY_PLANNER"
    COMPATIBILITY = "COMPATIBILITY"
    CALIBRATION = "CALIBRATION"
    VETO = "VETO"


#: The five §2.1 bands. ``self_reported`` never appears: a head may not grade itself
#: with a band it invented, and vendor/model claims are not evidence.
CONFIDENCE_BANDS: tuple[str, ...] = (
    "CONFIRMED_BY_EVIDENCE",
    "DERIVED_FROM_INPUT",
    "HEURISTIC",
    "EXPLORATORY",
    "INSUFFICIENT_EVIDENCE",
)


class ConfidenceBand(str, Enum):
    CONFIRMED_BY_EVIDENCE = "CONFIRMED_BY_EVIDENCE"
    DERIVED_FROM_INPUT = "DERIVED_FROM_INPUT"
    HEURISTIC = "HEURISTIC"
    EXPLORATORY = "EXPLORATORY"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


#: Evidence provenance classes.  ``retrieved`` content is untrusted: it may never
#: widen authority or become an instruction (§4.1 trust rule).
EvidenceSource = ("observed", "derived", "retrieved", "predicted")


@dataclass(frozen=True)
class EvidenceRef:
    """Pointer to evidence, never a copy of untrusted text.

    ``digest`` binds the reference to the exact bytes the head actually read;
    ``trust`` records whether a later stage may treat it as authoritative.
    """

    ref: str
    source: str
    digest: str
    observed_at: str
    trust: str = "trusted"

    _SOURCES = EvidenceSource
    _TRUST = ("trusted", "untrusted", "stale")

    def __post_init__(self) -> None:
        if not isinstance(self.ref, str) or not self.ref.strip():
            raise ValueError("ref is required")
        if self.source not in self._SOURCES:
            raise ValueError(f"source must be one of {self._SOURCES}")
        if self.trust not in self._TRUST:
            raise ValueError(f"trust must be one of {self._TRUST}")
        if not isinstance(self.digest, str) or len(self.digest) < 16:
            raise ValueError("digest must be a hex digest of at least 16 characters")
        if not self.digest.startswith("sha256:") and len(self.digest) not in (64, 71):
            raise ValueError("digest must be sha256-prefixed or 64 hex characters")
        if not isinstance(self.observed_at, str) or not self.observed_at.strip():
            raise ValueError("observed_at is required")
        object.__setattr__(self, "ref", self.ref.strip())

    @property
    def authoritative(self) -> bool:
        return self.trust == "trusted" and self.source in ("observed", "derived")


@dataclass(frozen=True)
class VetoDecision:
    """Deterministic stop.  A veto carries no proposal and no confidence."""

    code: str
    reason: str
    owner: str
    next_action: str
    rule_id: str = ""

    def __post_init__(self) -> None:
        for name in ("code", "reason", "owner", "next_action"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        object.__setattr__(self, "code", self.code.strip().upper())


@dataclass(frozen=True)
class HeadEnvelope:
    """Typed head output: proposal, confidence, evidence, abstention/veto, reason."""

    head: HeadName
    task_id: str
    proposal: object | None = None
    confidence: ConfidenceBand = ConfidenceBand.INSUFFICIENT_EVIDENCE
    evidence: tuple[EvidenceRef, ...] = ()
    abstained: bool = False
    veto: VetoDecision | None = None
    reason: str = ""
    lane: str = "deterministic"
    model_identity: str | None = None
    inputs_digest: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.head, HeadName):
            raise ValueError("head must be a HeadName")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id is required")
        if not isinstance(self.confidence, ConfidenceBand):
            raise ValueError("confidence must be a ConfidenceBand from the fixed ladder")
        if not isinstance(self.evidence, tuple):
            raise ValueError("evidence must be a tuple")
        for item in self.evidence:
            if not isinstance(item, EvidenceRef):
                raise ValueError("evidence entries must be EvidenceRef")
        if type(self.abstained) is not bool:
            raise ValueError("abstained must be bool")
        if self.veto is not None and not isinstance(self.veto, VetoDecision):
            raise ValueError("veto must be VetoDecision or None")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason is required")
        if self.veto is not None:
            if self.proposal is not None:
                raise ValueError("a vetoed envelope must not carry a proposal")
            if self.confidence is not ConfidenceBand.INSUFFICIENT_EVIDENCE:
                raise ValueError("a vetoed envelope reports INSUFFICIENT_EVIDENCE")
        if self.abstained and self.proposal is not None:
            raise ValueError("an abstaining envelope must not carry a proposal")
        if self.proposal is not None:
            allowed = (Plan, str, int, float, bool, dict, list, tuple, VerificationOutcome)
            if not isinstance(self.proposal, allowed):
                raise ValueError("proposal must be a Plan or a JSON scalar/collection")
        if self.confidence is ConfidenceBand.CONFIRMED_BY_EVIDENCE:
            if not any(e.authoritative for e in self.evidence):
                raise ValueError(
                    "CONFIRMED_BY_EVIDENCE requires at least one authoritative evidence ref"
                )
        if self.confidence is ConfidenceBand.INSUFFICIENT_EVIDENCE and not self.abstained:
            if self.proposal is not None:
                raise ValueError("INSUFFICIENT_EVIDENCE may not carry a proposal unless abstained")
        if self.lane not in ("deterministic", "local", "premium", "offline"):
            raise ValueError("lane must be deterministic|local|premium|offline")
        object.__setattr__(self, "task_id", self.task_id.strip())

    @property
    def vetoed(self) -> bool:
        return self.veto is not None

    @property
    def promotable(self) -> bool:
        """Only observation-backed output may drive an effect."""
        return (
            not self.vetoed
            and not self.abstained
            and self.proposal is not None
            and self.confidence
            in (ConfidenceBand.CONFIRMED_BY_EVIDENCE, ConfidenceBand.DERIVED_FROM_INPUT)
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "head": self.head.value,
            "task_id": self.task_id,
            "proposal": self.proposal if isinstance(self.proposal, (dict, list)) or self.proposal is None or isinstance(self.proposal, (str, int, float, bool)) else str(self.proposal),
            "confidence": self.confidence.value,
            "evidence": [
                {
                    "ref": e.ref,
                    "source": e.source,
                    "digest": e.digest,
                    "observed_at": e.observed_at,
                    "trust": e.trust,
                }
                for e in self.evidence
            ],
            "abstained": self.abstained,
            "veto": None
            if self.veto is None
            else {
                "code": self.veto.code,
                "reason": self.veto.reason,
                "owner": self.veto.owner,
                "next_action": self.veto.next_action,
                "rule_id": self.veto.rule_id,
            },
            "reason": self.reason,
            "lane": self.lane,
            "model_identity": self.model_identity,
            "inputs_digest": self.inputs_digest,
        }
