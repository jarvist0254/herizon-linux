"""Governed heads — shared plumbing for ARCHITECTURE.md §6 (HZ-064).

Nine heads, one typed envelope.  This module owns what the heads *share*:

* :class:`Head` — the protocol.  ``.run(envelope_in) -> HeadEnvelope`` and nothing
  else; :func:`assert_effect_free_signature` makes that arity an enforced gate.
* :class:`HeadInput` — the only object a head may receive.  Its payload is validated
  against an allowlist, so a head is *structurally* unable to be handed an adapter, a
  broker, a client, a handler or any other callable: there is no parameter through
  which an effect could travel.  A head also gets no clock — timestamps arrive as
  facts — so it cannot drift either.
* :class:`ReferenceHead` plus the deterministic, model-free reference
  implementations of the seven derivation heads (calibration and veto own their
  modules).  Each reports the ``lane`` that *would* carry model inference
  (``local``/``premium``/``deterministic``) and sets ``model_identity=None``, so the
  whole set runs with AI disabled and produces the same envelope.
* :data:`BOUNDARY_RULES` — §6's Boundary column compiled to code.  It is applied by
  :meth:`ReferenceHead.run` *and* re-checked by :class:`HeadRunner`, so a rogue or
  future model-backed head cannot walk past it.
* :class:`HeadRunner` — fans out, collects envelopes, applies calibration and the
  deterministic veto gate.  A produced veto is never overridable: see
  :meth:`HeadReport.promotable`.

Reused instead of forked (§12): the task-family vocabulary and the model-free
classifier come from :mod:`li.smart_router` (whose own docstring says it "never loads
a model" and classifies "without side effects"); passport states follow
``docs/portfolio/LINUX_SPEC.md`` / ARCHITECTURE §"Plain-English Error Intelligence"
(PASS/PARTIAL/FAIL/NOT_CHECKED, unknown causes stay unknown); the availability ladder
comes from :mod:`li.hz.availability`.  Nothing here imports a gateway, a model, a
broker or an adapter, and nothing here performs I/O.
"""
from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field, fields, is_dataclass
from enum import Enum
from types import MappingProxyType
from typing import Callable, Mapping, Protocol, Sequence, runtime_checkable

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.envelope import (
    CONFIDENCE_BANDS,
    ConfidenceBand,
    EvidenceRef,
    HeadEnvelope,
    HeadName,
    VetoDecision,
)
from li.hz.plan import EffectClass, IntentRequest, Plan, PlanStep, PrivilegeClass, Reversibility
from li.hz.policy import Authority
from li.hz.receipt import ActionReceipt, VerificationOutcome
from li.hz.values import canonical_digest, stable_id
from li.smart_router import classify_request

__all__ = [
    "ADMISSIBLE_CLAIM_KINDS",
    "BOUNDARY_RULES",
    "BAND_LADDER",
    "CALIBRATION_HEAD",
    "CLAIM_KINDS",
    "CONFIDENCE_BANDS",
    "ERROR_FAMILIES",
    "Head",
    "HeadContractError",
    "HeadInput",
    "HeadReport",
    "HeadRunner",
    "INFERENCE_HEAD_ORDER",
    "LANES",
    "PASSPORT_STATES",
    "PROMOTABLE_BANDS",
    "RECOVERY_ORDER",
    "ROUTE_ORDER",
    "ReferenceHead",
    "SELF_REPORTED",
    "VALUE_ALLOWLIST",
    "VETO_HEAD",
    "BoundaryViolation",
    "CompatibilityHead",
    "EffectDeniedError",
    "ErrorClassifierHead",
    "EvidenceRetrieverHead",
    "ExplanationHead",
    "IntentRouterHead",
    "LedgerEntry",
    "PlanComposerHead",
    "RecoveryPlannerHead",
    "assert_effect_free_signature",
    "band_rank",
    "default_heads",
    "enforce_boundary",
    "route_passport_state",
    "validate_envelope",
]

#: The four lanes ``HeadEnvelope`` accepts; ``deterministic`` never loads a model.
LANES: tuple[str, ...] = ("deterministic", "local", "premium", "offline")

#: A vendor or a model asserting its own reliability.  Never evidence (§6 calibration
#: row, §4.1 trust rule): the band ladder is computed without it.
SELF_REPORTED = "SELF_REPORTED"

#: The §2.1 ladder, weakest first, so calibration can only ever move down it.
BAND_LADDER: tuple[ConfidenceBand, ...] = (
    ConfidenceBand.INSUFFICIENT_EVIDENCE,
    ConfidenceBand.EXPLORATORY,
    ConfidenceBand.HEURISTIC,
    ConfidenceBand.DERIVED_FROM_INPUT,
    ConfidenceBand.CONFIRMED_BY_EVIDENCE,
)
assert sorted(band.value for band in BAND_LADDER) == sorted(CONFIDENCE_BANDS), (
    "§2.1 band ladder drift"
)


def band_rank(band: object) -> int:
    if not isinstance(band, ConfidenceBand):
        raise HeadContractError("confidence band must be a ConfidenceBand")
    return BAND_LADDER.index(band)


def _band(value: object) -> ConfidenceBand:
    try:
        band = value if isinstance(value, ConfidenceBand) else ConfidenceBand(str(value))
    except ValueError as exc:
        raise BoundaryViolation(f"{value!r} is not one of the five §2.1 bands") from exc
    return band


#: §6 promotion gate: only observation- or input-backed confidence may drive an effect.
PROMOTABLE_BANDS: tuple[ConfidenceBand, ...] = (
    ConfidenceBand.CONFIRMED_BY_EVIDENCE,
    ConfidenceBand.DERIVED_FROM_INPUT,
)
_PROMOTABLE_BAND_VALUES = frozenset(band.value for band in PROMOTABLE_BANDS)

#: §"Plain-English Error Intelligence": automation consumes the code, never prose.
ERROR_FAMILIES: tuple[str, ...] = (
    "HZ_STORAGE_SPACE_INSUFFICIENT",
    "HZ_TARGET_NOT_FOUND",
    "HZ_PERMISSION_DENIED",
    "HZ_NETWORK_UNREACHABLE",
    "HZ_DEPENDENCY_MISSING",
    "HZ_TIMEOUT",
    "HZ_CANCELLED",
    "HZ_UNSUPPORTED_ROUTE",
    "HZ_VERIFICATION_FAILED",
    "HZ_UNKNOWN",
)

#: ``docs/portfolio/LINUX_SPEC.md``: a passport is measured, never inferred.
PASSPORT_STATES: tuple[str, ...] = ("PASS", "PARTIAL", "FAIL", "NOT_CHECKED")

#: Compatibility route families from ARCHITECTURE §6's Compatibility row.  Selection
#: is only ever made in this order, and only from measured passports.
ROUTE_ORDER: tuple[str, ...] = (
    "native",
    "sandboxed",
    "web",
    "wine_proton",
    "vm",
    "remote",
)

#: Recovery codes stay proposals until the broker validates target and reversibility.
RECOVERY_ORDER: tuple[str, ...] = (
    "undo.last",
    "checkpoint.restore",
    "retry.safe",
    "fallback.deterministic",
    "select.target",
    "stop.operator_review",
)


class HeadContractError(RuntimeError):
    """A head or the runner broke the §6 envelope contract."""


class BoundaryViolation(HeadContractError):
    """A head crossed the Boundary column of its own §6 row."""


class EffectDeniedError(HeadContractError):
    """Something tried to hand a head a surface that could cause an effect."""


# ---------------------------------------------------------------------------
# what a head may be given
# ---------------------------------------------------------------------------

#: Frozen ``li/hz`` records plus JSON scalars/collections.  Anything else — and every
#: callable, therefore every adapter, broker, client, handler or executor — is
#: rejected at construction, so a head physically cannot be handed an effect surface.
VALUE_ALLOWLIST: tuple[type, ...] = (
    IntentRequest,
    PlanStep,
    Plan,
    Authority,
    CapabilityFault,
    ActionReceipt,
    EvidenceRef,
    VetoDecision,
    HeadEnvelope,
)
_STATE_TYPES: tuple[type, ...] = (
    EffectClass,
    PrivilegeClass,
    Reversibility,
    AvailabilityState,
    VerificationOutcome,
    HeadName,
    ConfidenceBand,
)
_MAX_DEPTH = 6
_MAX_NODES = 2000
_MAX_SEQUENCE = 256


def _reject(value: object, path: str, why: str) -> None:
    raise EffectDeniedError(f"head input {path}: {why} (got {type(value).__name__})")


def _validate(value: object, path: str, budget: list[int], depth: int = 0) -> None:
    if depth > _MAX_DEPTH:
        _reject(value, path, "nesting exceeds the bounded depth")
    budget[0] -= 1
    if budget[0] < 0:
        raise HeadContractError(f"head input {path}: node budget exceeded")
    if value is None or type(value) is bool or type(value) is int:
        return
    if type(value) is float:
        if value != value or value in (float("inf"), float("-inf")):
            _reject(value, path, "non-finite float is not a governed value")
        return
    if type(value) is str:
        if len(value) > 8000:
            _reject(value, path, "string exceeds the bounded copy size")
        return
    if isinstance(value, Enum):
        if not isinstance(value, _STATE_TYPES):
            _reject(value, path, "enum is not a li/hz state value")
        return
    if isinstance(value, (MappingProxyType, dict)):
        if type(value) not in (MappingProxyType, dict):
            _reject(value, path, "mapping must be a plain dict or a read-only view")
        for key, item in value.items():  # type: ignore[union-attr]
            if type(key) is not str:
                _reject(key, f"{path}.<key>", "mapping keys must be str")
            _validate(item, f"{path}.{key}", budget, depth + 1)
        return
    if type(value) in (tuple, list):
        if len(value) > _MAX_SEQUENCE:
            _reject(value, path, "sequence exceeds the bounded length")
        for index, item in enumerate(value):
            _validate(item, f"{path}[{index}]", budget, depth + 1)
        return
    if callable(value):
        _reject(
            value,
            path,
            "a callable is an effect surface; heads receive no adapter, broker or handler",
        )
    if is_dataclass(value) and not isinstance(value, type):
        known = isinstance(value, VALUE_ALLOWLIST) or isinstance(value, _STATE_TYPES)
        if not known:
            _reject(
                value,
                path,
                "dataclass is not a frozen li/hz governed record (adapters are not accepted)",
            )
        if not value.__dataclass_params__.frozen:
            _reject(value, path, "mutable dataclass may not enter a head input")
        return
    _reject(value, path, "type is not a governed value")


@dataclass(frozen=True)
class HeadInput:
    """Everything a head is allowed to see.  Effects are not among it.

    ``ai_available`` is deliberately excluded from :attr:`inputs_digest`: the §6
    reference implementations ignore it entirely, and a test proves that by comparing
    the envelopes produced with the flag set both ways.
    """

    task_id: str
    envelope_in: HeadEnvelope | None = None
    facts: Mapping[str, object] = field(default_factory=dict)
    ai_available: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise HeadContractError("task_id is required")
        if self.envelope_in is not None and not isinstance(self.envelope_in, HeadEnvelope):
            raise HeadContractError("envelope_in must be a HeadEnvelope or None")
        if type(self.ai_available) is not bool:
            raise HeadContractError("ai_available must be bool")
        budget = [_MAX_NODES]
        _validate(self.facts, "facts", budget)
        object.__setattr__(self, "task_id", self.task_id.strip())
        if type(self.facts) is not MappingProxyType:
            object.__setattr__(self, "facts", MappingProxyType(dict(self.facts)))

    # -- read-only accessors -------------------------------------------------
    def get(self, name: str, default: object = None) -> object:
        value = self.facts.get(name, default)
        return default if value is None else value

    def require(self, name: str) -> object:
        if name not in self.facts:
            raise HeadContractError(f"required fact {name!r} was not supplied")
        return self.facts[name]

    @property
    def now(self) -> str:
        """The clock is a caller-supplied fact: a head may not read one."""
        value = self.facts.get("now")
        if not isinstance(value, str) or not value.strip():
            raise HeadContractError("fact 'now' (ISO-8601 UTC) must be supplied by the caller")
        return value

    @property
    def inputs_digest(self) -> str:
        return canonical_digest(
            {
                "task_id": self.task_id,
                "facts": _jsonable(self.facts),
                "envelope_in": None
                if self.envelope_in is None
                else self.envelope_in.to_public_dict(),
            }
        )

    def with_facts(self, **extra: object) -> "HeadInput":
        """Extend the input (the runner uses this to feed calibration the group)."""
        merged = dict(self.facts)
        merged.update(extra)
        return HeadInput(
            task_id=self.task_id,
            envelope_in=self.envelope_in,
            facts=merged,
            ai_available=self.ai_available,
        )


def _jsonable(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        if hasattr(value, "to_public_dict"):
            return {"__type__": type(value).__name__, **_jsonable(value.to_public_dict())}
        # No public projection (Authority, for example): bind every field, so a record
        # the head silently did not read still moves the digest.
        return {
            "__type__": type(value).__name__,
            **_jsonable({f.name: getattr(value, f.name) for f in fields(value)}),
        }
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (frozenset, set)):
        return sorted(str(item) for item in value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


# ---------------------------------------------------------------------------
# evidence ledger (shared vocabulary: calibration, explanation, compatibility)
# ---------------------------------------------------------------------------

#: Claim kinds that may support a confidence band.  Everything else — a vendor page,
#: a model's own statement, ``SELF_REPORTED`` — is recorded and never evidence.
ADMISSIBLE_CLAIM_KINDS: tuple[str, ...] = ("OBSERVED_MEASUREMENT", "DERIVED_COMPUTATION")
CLAIM_KINDS: tuple[str, ...] = ADMISSIBLE_CLAIM_KINDS + ("VENDOR_CLAIM", "MODEL_CLAIM", SELF_REPORTED)


@dataclass(frozen=True)
class LedgerEntry:
    """Evidence plus *who* established it and how it verified.

    ``claim_kind`` is the anti-laundering field: relabelling a vendor claim as an
    ``observed`` :class:`~li.hz.envelope.EvidenceRef` still yields no band, because
    the ceiling is computed from admissible kinds only.
    """

    evidence: EvidenceRef
    verification: VerificationOutcome = VerificationOutcome.UNVERIFIED
    claim_kind: str = "OBSERVED_MEASUREMENT"
    verifier: str = "independent"

    def __post_init__(self) -> None:
        if not isinstance(self.evidence, EvidenceRef):
            raise HeadContractError("a ledger entry needs an EvidenceRef")
        if self.claim_kind not in CLAIM_KINDS:
            raise HeadContractError(f"claim_kind must be one of {CLAIM_KINDS}")
        if not isinstance(self.verification, VerificationOutcome):
            raise HeadContractError("verification must be a VerificationOutcome")
        if self.verifier == "writer":
            raise HeadContractError("the writer may not be the verifier (§13)")

    @property
    def admissible(self) -> bool:
        return self.claim_kind in ADMISSIBLE_CLAIM_KINDS

    @property
    def failed(self) -> bool:
        return self.verification is VerificationOutcome.FAIL

    @property
    def usable(self) -> bool:
        return (
            self.admissible
            and not self.failed
            and self.evidence.authoritative
            and self.verification in (VerificationOutcome.PASS, VerificationOutcome.PARTIAL)
        )

    #: Strongest band this single entry could support on its own.
    @property
    def ceiling(self) -> ConfidenceBand:
        if not self.admissible or self.failed or not self.evidence.authoritative:
            return ConfidenceBand.INSUFFICIENT_EVIDENCE
        if self.verification is VerificationOutcome.PASS:
            return (
                ConfidenceBand.CONFIRMED_BY_EVIDENCE
                if self.claim_kind == "OBSERVED_MEASUREMENT"
                else ConfidenceBand.DERIVED_FROM_INPUT
            )
        if self.verification is VerificationOutcome.PARTIAL:
            return ConfidenceBand.HEURISTIC
        return ConfidenceBand.EXPLORATORY

    def to_public_dict(self) -> dict[str, object]:
        return {
            "ref": self.evidence.ref,
            "source": self.evidence.source,
            "trust": self.evidence.trust,
            "digest": self.evidence.digest,
            "verification": self.verification.value,
            "claim_kind": self.claim_kind,
            "verifier": self.verifier,
        }


#: The ledger is a head-lane record, so it joins the payload allowlist here — after its
#: own definition.  ``_validate`` reads this global at call time.
VALUE_ALLOWLIST = VALUE_ALLOWLIST + (LedgerEntry,)


# ---------------------------------------------------------------------------
# the protocol and the reference base class
# ---------------------------------------------------------------------------


@runtime_checkable
class Head(Protocol):
    """``.run(envelope_in) -> HeadEnvelope``.

    Written as an explicit protocol so the *arity* of ``run`` can be enforced: a head
    that grew a second parameter would have grown an effect surface.
    """

    name: HeadName
    lane: str

    def run(self, envelope_in: HeadInput) -> HeadEnvelope: ...  # pragma: no cover


def assert_effect_free_signature(head: object) -> None:
    """The one structural gate: a head's entry point takes the input and nothing else."""
    run = getattr(head, "run", None)
    if run is None or not callable(run):
        raise HeadContractError("a head must expose a callable run(envelope_in)")
    if not isinstance(getattr(head, "name", None), HeadName):
        raise HeadContractError("a head must declare a HeadName")
    if getattr(head, "lane", None) not in LANES:
        raise HeadContractError(f"a head must declare a lane from {LANES}")
    signature = inspect.signature(run)
    for parameter in signature.parameters.values():
        if parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            raise HeadContractError("run() may not take *args (an effect surface)")
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            raise HeadContractError("run() may not take **kwargs (an effect surface)")
    if list(signature.parameters) != ["envelope_in"]:
        raise HeadContractError(
            "run() must take exactly (self, envelope_in); a head may not receive an adapter"
        )


class ReferenceHead:
    """Base for the §6 reference implementations; satisfies :class:`Head` structurally.

    ``propose`` is the head; ``run`` is the gate — identity, task binding, digest
    binding and the Boundary column are checked on every call, including direct calls
    that bypass :class:`HeadRunner`.
    """

    name: HeadName
    lane: str = "deterministic"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:  # pragma: no cover - abstract
        raise NotImplementedError

    def run(self, envelope_in: HeadInput) -> HeadEnvelope:
        if not isinstance(envelope_in, HeadInput):
            raise HeadContractError(f"{self.name.value} expects a HeadInput")
        assert_effect_free_signature(self)
        envelope = self.propose(envelope_in)
        return validate_envelope(self, envelope, envelope_in)

    # -- envelope helpers ----------------------------------------------------
    def envelope(self, envelope_in: HeadInput, **kw: object) -> HeadEnvelope:
        kw.setdefault("confidence", ConfidenceBand.INSUFFICIENT_EVIDENCE)
        kw.setdefault("evidence", ())
        kw.setdefault("abstained", False)
        kw.setdefault("proposal", None)
        return HeadEnvelope(
            head=self.name,
            task_id=envelope_in.task_id,
            lane=self.lane,
            model_identity=None,
            inputs_digest=envelope_in.inputs_digest,
            **kw,  # type: ignore[arg-type]
        )

    def abstain(self, envelope_in: HeadInput, reason: str) -> HeadEnvelope:
        return self.envelope(
            envelope_in,
            proposal=None,
            confidence=ConfidenceBand.INSUFFICIENT_EVIDENCE,
            abstained=True,
            evidence=(),
            reason=reason,
        )


def validate_envelope(
    head: object, envelope: HeadEnvelope, envelope_in: HeadInput
) -> HeadEnvelope:
    """Re-check a head's output against its declaration and against its input."""
    if not isinstance(envelope, HeadEnvelope):
        raise HeadContractError("a head must return a HeadEnvelope")
    name = getattr(head, "name", None)
    if envelope.head is not name:
        raise HeadContractError(
            f"head {getattr(name, 'value', name)} returned an envelope for {envelope.head.value}"
        )
    if envelope.task_id != envelope_in.task_id:
        raise HeadContractError("a head may not restate the task identity")
    if envelope.lane != getattr(head, "lane", envelope.lane):
        raise HeadContractError("a head may not move itself to another lane")
    if envelope.inputs_digest != envelope_in.inputs_digest:
        raise HeadContractError("a head must report the digest of the input it actually read")
    enforce_boundary(envelope, envelope_in)
    return envelope


# ---------------------------------------------------------------------------
# §6 Boundary column, compiled
# ---------------------------------------------------------------------------

_EFFECT_TOKENS = (
    "authority",
    "grant",
    "execute",
    "dispatch",
    "privilege",
    "elevat",
    "effect",
    "command",
    "script",
    "shell",
)


def _facts_seq(envelope_in: HeadInput, key: str) -> tuple:
    value = envelope_in.facts.get(key)
    if value is None:
        return ()
    if isinstance(value, (tuple, list)):
        return tuple(value)
    raise BoundaryViolation(f"fact {key} must be a sequence")


def _fact_map(envelope_in: HeadInput, key: str) -> Mapping[str, object]:
    value = envelope_in.facts.get(key)
    if value is None:
        return MappingProxyType({})
    if isinstance(value, Mapping):
        return value
    raise BoundaryViolation(f"fact {key} must be a mapping")


def _proposal_dict(envelope: HeadEnvelope | None) -> dict:
    if envelope is None or not isinstance(envelope.proposal, Mapping):
        return {}
    return dict(envelope.proposal)


def _in_scope(ref: str, roots: Sequence[str]) -> bool:
    text = str(ref).casefold()
    for root in roots:
        prefix = str(root).casefold().rstrip("/")
        if prefix and (text == prefix or text.startswith(prefix + "/")):
            return True
    return False


def _boundary_intent_router(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """INTENT_ROUTER: cannot grant authority or execute."""
    proposal = _proposal_dict(envelope)
    for key in proposal:
        lowered = str(key).casefold()
        if lowered in ("authority_granted", "executed"):
            if proposal[key] is not False:
                raise BoundaryViolation(
                    f"the intent router may not report {key} as anything but False"
                )
            continue
        if any(token in lowered for token in _EFFECT_TOKENS):
            raise BoundaryViolation(f"intent router proposal may not carry {key!r}")
    catalog = _fact_map(envelope_in, "capability_families")
    if catalog:
        selected = proposal.get("capability_families")
        if isinstance(selected, (list, tuple)):
            unknown = [str(s) for s in selected if s not in catalog]
            if unknown:
                raise BoundaryViolation(
                    f"intent router selected families outside the registry: {unknown}"
                )


def _boundary_evidence_retriever(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """EVIDENCE_RETRIEVER: ACL filtering precedes model retrieval."""
    candidates = {
        item.ref: item
        for item in _facts_seq(envelope_in, "candidate_evidence")
        if isinstance(item, EvidenceRef)
    }
    upstream = envelope_in.envelope_in
    if isinstance(upstream, HeadEnvelope):
        for item in upstream.evidence:
            candidates.setdefault(item.ref, item)
    roots = tuple(str(r) for r in _facts_seq(envelope_in, "scope_roots"))
    if envelope_in.facts.get("acl_filtered") is not True:
        if envelope.evidence:
            raise BoundaryViolation(
                "evidence returned without a proven ACL-filtered input (fact 'acl_filtered')"
            )
        if not envelope.abstained:
            raise BoundaryViolation("the retriever must abstain when ACL filtering is unproven")
        return
    for ref in envelope.evidence:
        if ref.ref not in candidates:
            raise BoundaryViolation(f"retriever invented evidence {ref.ref}; it may only assemble")
        if candidates[ref.ref] != ref:
            raise BoundaryViolation(f"retriever altered evidence {ref.ref}")
        if not _in_scope(ref.ref, roots):
            raise BoundaryViolation(f"retriever returned out-of-scope evidence {ref.ref}")
        if not ref.authoritative:
            raise BoundaryViolation(
                f"retriever promoted untrusted evidence {ref.ref}; retrieved text stays untrusted"
            )


def _boundary_plan_composer(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """PLAN_COMPOSER: schema rejects free-form effects."""
    catalog = _fact_map(envelope_in, "capability_catalog")
    proposal = envelope.proposal
    if proposal is None:
        if not envelope.abstained:
            raise BoundaryViolation("a plan composer with no plan must abstain")
        return
    if not isinstance(proposal, Plan):
        raise BoundaryViolation("the plan composer must emit a typed Plan, never a dict or prose")
    # The plan must cite the derivation that a caller can recompute, not a verdict.
    expected_digest = canonical_digest(proposal.to_public_dict())
    cited = {
        ref.ref: ref for ref in envelope.evidence if isinstance(ref, EvidenceRef)
    }
    derivation = cited.get(f"plan://{proposal.plan_id}")
    if derivation is None or derivation.digest != expected_digest or derivation.source != "derived":
        raise BoundaryViolation(
            "the plan composer must cite the recomputable digest of the plan it emitted"
        )
    targets = {str(t) for t in _facts_seq(envelope_in, "targets")}
    for step in proposal.steps:
        entry = catalog.get(step.capability)
        if entry is None:
            raise BoundaryViolation(f"plan composer invented capability {step.capability}")
        if not isinstance(entry, Mapping):
            raise BoundaryViolation(f"registry entry for {step.capability} is malformed")
        if step.effect.value != str(entry.get("effect", "")):
            raise BoundaryViolation(
                f"plan composer relabelled {step.capability} effect "
                f"{entry.get('effect')} as {step.effect.value}"
            )
        if str(entry.get("capability_version", "")) != step.capability_version:
            raise BoundaryViolation(f"plan composer altered the version of {step.capability}")
        if targets and step.target not in targets:
            raise BoundaryViolation(f"plan composer invented target {step.target}")


def _boundary_error_classifier(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """ERROR_CLASSIFIER: raw error is immutable."""
    raw_ref = envelope_in.facts.get("raw_error_ref")
    raw_digest = envelope_in.facts.get("raw_digest")
    families = _fact_map(envelope_in, "error_families")
    if envelope.proposal is not None and families and envelope.proposal not in families:
        raise BoundaryViolation(
            f"error classifier reported {envelope.proposal!r}, which is not a supplied family"
        )
    for ref in envelope.evidence:
        if isinstance(raw_ref, str) and ref.ref == raw_ref:
            if isinstance(raw_digest, str) and ref.digest != raw_digest:
                raise BoundaryViolation(
                    "error classifier re-derived the raw record "
                    "(its digest differs from the input raw_digest)"
                )
        elif isinstance(raw_digest, str) and ref.digest == raw_digest:
            raise BoundaryViolation("error classifier pointed the raw record at a different ref")


def _boundary_explanation(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """EXPLANATION: cannot invent a cause."""
    if envelope.abstained or envelope.proposal is None:
        return
    proposal = _proposal_dict(envelope)
    ledger = [item for item in _facts_seq(envelope_in, "ledger") if isinstance(item, LedgerEntry)]
    usable_refs = {item.evidence.ref for item in ledger if item.usable}
    hypotheses = _fact_map(envelope_in, "hypotheses")
    likely = proposal.get("likely_cause")
    if likely is not None:
        support = hypotheses.get(str(likely))
        if support is None:
            raise BoundaryViolation(f"explanation invented the cause {likely!r}")
        refs = tuple(str(s) for s in (support if isinstance(support, (tuple, list)) else (support,)))
        if not refs or not all(r in usable_refs for r in refs):
            raise BoundaryViolation(
                f"cause {likely!r} is not backed by usable evidence; it must stay unknown"
            )
    if ledger:
        invented = [
            c
            for c in tuple(proposal.get("confirmed_facts", ()))
            if isinstance(c, str) and c not in usable_refs
        ]
        if invented:
            raise BoundaryViolation(f"explanation reported unconfirmed refs as confirmed: {invented}")
    if ledger and not usable_refs and not envelope.abstained:
        raise BoundaryViolation("explanation must abstain when it has no confirmed evidence")


def _boundary_recovery_planner(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """RECOVERY_PLANNER: may only propose from a supplied allowed-recovery code set."""
    allowed = {str(a) for a in _facts_seq(envelope_in, "allowed_recoveries")}
    catalog = _fact_map(envelope_in, "recovery_catalog")
    proposals = envelope.proposal
    if proposals is None:
        if not envelope.abstained:
            raise BoundaryViolation("a recovery planner with no option must abstain")
        return
    if not isinstance(proposals, (tuple, list)):
        raise BoundaryViolation("recovery proposals must be a sequence of typed options")
    if not allowed:
        raise BoundaryViolation("the recovery planner proposed without an allowed-recovery set")
    for item in proposals:
        option = dict(item) if isinstance(item, Mapping) else {}
        code = str(option.get("code", ""))
        if code not in allowed:
            raise BoundaryViolation(f"recovery option {code!r} is not in the allowed set")
        entry = catalog.get(code)
        if not isinstance(entry, Mapping):
            raise BoundaryViolation(f"recovery option {code!r} has no registry entry")
        for field_name in ("capability", "reversibility", "target", "effect"):
            if option.get(field_name) != entry.get(field_name):
                raise BoundaryViolation(
                    f"recovery option {code!r} altered {field_name}; the broker validates it"
                )


def _boundary_compatibility(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """COMPATIBILITY: untested routes remain NOT_CHECKED, never support inferred."""
    routes = [str(r) for r in _facts_seq(envelope_in, "routes")]
    passports = _fact_map(envelope_in, "passports")
    ledger = [item for item in _facts_seq(envelope_in, "ledger") if isinstance(item, LedgerEntry)]
    proposal = _proposal_dict(envelope)
    raw_matrix = proposal.get("matrix")
    matrix = dict(raw_matrix) if isinstance(raw_matrix, Mapping) else {}
    if routes and not matrix:
        raise BoundaryViolation("compatibility reported no route matrix")
    for route in routes:
        if route not in matrix:
            raise BoundaryViolation(f"compatibility reported no state for route {route}")
    for route, state in matrix.items():
        if state not in PASSPORT_STATES:
            raise BoundaryViolation(f"route {route} reports {state!r}, outside the passport ladder")
        if state == "NOT_CHECKED":
            continue
        if not _passport_is_measured(passports.get(route), ledger):
            raise BoundaryViolation(
                f"route {route} reports {state} without a measured, admissible passport "
                "(support may never be inferred from the availability of a route)"
            )
    selected = proposal.get("selected")
    if selected is not None:
        if str(selected) not in matrix:
            raise BoundaryViolation(f"compatibility selected the unsupplied route {selected!r}")
        if matrix[str(selected)] not in ("PASS", "PARTIAL"):
            raise BoundaryViolation(f"compatibility selected the unsupported route {selected!r}")


def _passport_is_measured(entry: object, ledger: Sequence[LedgerEntry]) -> bool:
    """A passport counts only if it names admissible, verified, authoritative evidence."""
    if not isinstance(entry, Mapping):
        return False
    evidence = entry.get("evidence")
    if not isinstance(evidence, EvidenceRef) or not evidence.authoritative:
        return False
    if ledger and not any(item.evidence.ref == evidence.ref and item.usable for item in ledger):
        return False
    return bool(str(entry.get("tested_at", "")).strip())


def _boundary_calibration(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """CALIBRATION: cannot override failed evidence, cannot upgrade a proposing head."""
    rows: list[dict] = []
    if isinstance(envelope.proposal, (tuple, list)):
        rows = [dict(row) for row in envelope.proposal if isinstance(row, Mapping)]
    by_head = {str(row.get("head", "")): row for row in rows}
    for row in rows:
        if band_rank(_band(row.get("assigned_band"))) > band_rank(_band(row.get("reported_band"))):
            raise BoundaryViolation(
                f"calibration upgraded {row.get('head')}; it may only downgrade"
            )
        if row.get("reported_band") == row.get("assigned_band"):
            continue
        if not [r for r in tuple(row.get("reasons") or ()) if str(r).strip()]:
            raise BoundaryViolation("a downgraded band must record why")
    prior = {
        env.head.value: env
        for env in _facts_seq(envelope_in, "envelopes")
        if isinstance(env, HeadEnvelope)
    }
    for head_value, env in prior.items():
        row = by_head.get(head_value)
        if row is None:
            raise BoundaryViolation(f"calibration skipped the {head_value} envelope")
        if str(row.get("reported_band")) != env.confidence.value:
            raise BoundaryViolation(f"calibration restated the self-reported band of {head_value}")
    ledger = [item for item in _facts_seq(envelope_in, "ledger") if isinstance(item, LedgerEntry)]
    for ref in envelope.evidence:
        hits = [item for item in ledger if item.evidence.ref == ref.ref]
        if any(item.failed for item in hits):
            raise BoundaryViolation(f"calibration carried failed evidence {ref.ref} onward")
        if hits and not any(item.usable for item in hits):
            raise BoundaryViolation(f"calibration carried inadmissible evidence {ref.ref} onward")
        if not hits:
            raise BoundaryViolation(f"calibration carried {ref.ref} with no ledger entry")
    for row in rows:
        assigned = str(row.get("assigned_band"))
        expected = assigned in _PROMOTABLE_BAND_VALUES and bool(row.get("carries_proposal"))
        if bool(row.get("promotable")) is not expected:
            raise BoundaryViolation(
                f"calibration marked {row.get('head')} promotable={row.get('promotable')} "
                f"at band {assigned}; only CONFIRMED/DERIVED proposals may be promotable"
            )
        if assigned == ConfidenceBand.INSUFFICIENT_EVIDENCE.value and row.get("carries_proposal"):
            if bool(row.get("promotable")):
                raise BoundaryViolation(
                    f"{row.get('head')} kept a proposal at INSUFFICIENT_EVIDENCE; "
                    "calibration must choose abstention"
                )


def _boundary_veto(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """VETO: the deterministic stop.  It never proposes and never rides a model lane."""
    if envelope.lane != "deterministic":
        raise BoundaryViolation("a veto may not originate in a model lane")
    if envelope.model_identity is not None:
        raise BoundaryViolation("a veto may not carry a model identity")
    if envelope.proposal is not None:
        raise BoundaryViolation("the veto head may not propose")


BOUNDARY_RULES: dict[HeadName, Callable[[HeadEnvelope, HeadInput], None]] = {
    HeadName.INTENT_ROUTER: _boundary_intent_router,
    HeadName.EVIDENCE_RETRIEVER: _boundary_evidence_retriever,
    HeadName.PLAN_COMPOSER: _boundary_plan_composer,
    HeadName.ERROR_CLASSIFIER: _boundary_error_classifier,
    HeadName.EXPLANATION: _boundary_explanation,
    HeadName.RECOVERY_PLANNER: _boundary_recovery_planner,
    HeadName.COMPATIBILITY: _boundary_compatibility,
    HeadName.CALIBRATION: _boundary_calibration,
    HeadName.VETO: _boundary_veto,
}


def enforce_boundary(envelope: HeadEnvelope, envelope_in: HeadInput) -> None:
    """The §6 Boundary column as code, applied to every collected envelope."""
    rule = BOUNDARY_RULES.get(envelope.head)
    if rule is not None:
        rule(envelope, envelope_in)


# ---------------------------------------------------------------------------
# the seven reference derivation heads
# ---------------------------------------------------------------------------

_NEGATION_RE = re.compile(r"\b(?:do not|don't|never|no need|without|cancel|stop|abort)\b")


class IntentRouterHead(ReferenceHead):
    """Select capability families and identify missing slots.  §6 row 1.

    Reuses :func:`li.smart_router.classify_request` for the task family instead of
    forking a second taxonomy.  ``lane="local"`` records where inference *would* run.
    """

    name = HeadName.INTENT_ROUTER
    lane = "local"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        objective = envelope_in.facts.get("objective")
        if objective is None:
            request = envelope_in.facts.get("intent_request")
            objective = request.objective if isinstance(request, IntentRequest) else None
        if not isinstance(objective, str) or not objective.strip():
            return self.abstain(envelope_in, "no objective text was supplied")
        lowered = objective.casefold()
        catalog = _fact_map(envelope_in, "capability_families")
        slots = _fact_map(envelope_in, "required_slots")
        selected = tuple(
            sorted(
                str(family)
                for family, triggers in catalog.items()
                if any(str(t).casefold() in lowered for t in tuple(triggers or ()))
            )
        )
        missing = tuple(
            sorted(
                str(slot)
                for slot, fills in slots.items()
                if not any(str(t).casefold() in lowered for t in tuple(fills or ()))
            )
        )
        negated = _NEGATION_RE.search(lowered) is not None
        profile = classify_request(objective)
        proposal = {
            "task_type": profile.task_type,
            "objective_digest": canonical_digest(objective),
            "capability_families": list(selected),
            "missing_slots": list(missing),
            "negation_detected": negated,
            "authority_granted": False,
            "executed": False,
        }
        blocked: list[str] = []
        if negated:
            blocked.append("the objective is negated; family selection is refused")
        if not selected:
            blocked.append("no registered capability family matched the objective")
        if missing:
            blocked.append("required slots are missing: " + ", ".join(missing))
        if blocked:
            return self.abstain(envelope_in, "; ".join(blocked))
        digest = canonical_digest(objective)
        return self.envelope(
            envelope_in,
            proposal=proposal,
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(
                EvidenceRef(
                    ref=f"intent://{envelope_in.task_id}",
                    source="derived",
                    digest=digest,
                    observed_at=envelope_in.now,
                ),
            ),
            reason=f"selected {', '.join(selected)} from the objective digest",
        )


class EvidenceRetrieverHead(ReferenceHead):
    """Assemble current scoped evidence.  §6 row 2 — ACL filtering comes first.

    Both input paths are gated on the same proof: a candidate set handed over as facts
    *and* evidence that arrived inside an upstream envelope.  Without
    ``facts['acl_filtered'] is True`` the head never reads a ref at all — it abstains
    with an empty evidence tuple, so unfiltered content cannot pass through it.
    """

    name = HeadName.EVIDENCE_RETRIEVER
    lane = "local"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        if envelope_in.facts.get("acl_filtered") is not True:
            upstream = envelope_in.envelope_in
            refused = len(upstream.evidence) if isinstance(upstream, HeadEnvelope) else 0
            return self.abstain(
                envelope_in,
                "retrieval refused: ACL filtering was not proven for this input "
                f"(fact 'acl_filtered' is not True; {refused} upstream evidence ref(s) unread)",
            )
        candidates = _facts_seq(envelope_in, "candidate_evidence")
        upstream = envelope_in.envelope_in
        if isinstance(upstream, HeadEnvelope):
            candidates = candidates + tuple(upstream.evidence)
        roots = tuple(str(r) for r in _facts_seq(envelope_in, "scope_roots"))
        kept: list[EvidenceRef] = []
        excluded: list[dict] = []
        for item in candidates:
            if not isinstance(item, EvidenceRef):
                excluded.append({"ref": str(item)[:80], "reason": "not_an_evidence_ref"})
                continue
            if item.trust != "trusted":
                excluded.append({"ref": item.ref, "reason": f"trust={item.trust}"})
                continue
            if item.source not in ("observed", "derived"):
                excluded.append({"ref": item.ref, "reason": f"source={item.source}"})
                continue
            if not _in_scope(item.ref, roots):
                excluded.append({"ref": item.ref, "reason": "outside_acl_scope"})
                continue
            kept.append(item)
        ordered = tuple(sorted(kept, key=lambda ref: (ref.ref, ref.digest)))
        if not ordered:
            # Nothing survived the filter, so there is nothing to assemble: the head
            # abstains and carries no proposal at all (the contract forbids a
            # proposal alongside an abstention).
            return self.abstain(
                envelope_in,
                "retrieval produced no in-scope observed or derived evidence; "
                f"{len(excluded)} candidate(s) were excluded by trust, source or scope",
            )
        proposal = {
            "refs": [ref.ref for ref in ordered],
            "excluded": sorted(excluded, key=lambda row: (row["ref"], row["reason"])),
            "scope_roots": list(roots),
            "acl_filtered": True,
            "content_copied": False,
        }
        return self.envelope(
            envelope_in,
            proposal=proposal,
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=ordered,
            reason=f"assembled {len(ordered)} scoped evidence ref(s); no content was copied",
        )


class PlanComposerHead(ReferenceHead):
    """Produce typed actions and postconditions.  §6 row 3."""

    name = HeadName.PLAN_COMPOSER
    lane = "premium"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        catalog = _fact_map(envelope_in, "capability_catalog")
        if not catalog:
            return self.abstain(envelope_in, "no versioned capability catalog was supplied")
        selected = self._selected(envelope_in)
        if not selected:
            return self.abstain(envelope_in, "the router selected no capability family")
        targets = tuple(str(t) for t in _facts_seq(envelope_in, "targets"))
        if not targets:
            return self.abstain(envelope_in, "target slot is empty; a step may not invent a target")
        steps: list[PlanStep] = []
        for index, family in enumerate(sorted(selected), start=1):
            entry = catalog.get(family)
            if not isinstance(entry, Mapping):
                return self.abstain(envelope_in, f"{family} is not a registered capability family")
            try:
                steps.append(
                    PlanStep(
                        step_id=f"step-{index:02d}",
                        capability=str(family),
                        capability_version=str(entry.get("capability_version", "")),
                        target=targets[0],
                        arguments={},
                        privilege=PrivilegeClass(str(entry.get("privilege", "USER"))),
                        effect=EffectClass(str(entry.get("effect", "READ"))),
                        reversibility=Reversibility(str(entry.get("reversibility", "REVERSIBLE"))),
                        postcondition=str(entry.get("postcondition", "")),
                    )
                )
            except ValueError as exc:
                return self.abstain(envelope_in, f"the schema rejected the {family} step: {exc}")
        objective_digest = _proposal_dict(envelope_in.envelope_in).get("objective_digest", "")
        plan = Plan(
            plan_id=stable_id(
                "plan", envelope_in.task_id, tuple(s.step_id for s in steps), targets[0]
            ),
            request_id=str(envelope_in.get("request_id", envelope_in.task_id)),
            steps=tuple(steps),
            objective_digest=str(objective_digest),
        )
        plan_digest = canonical_digest(plan.to_public_dict())
        # The plan binds itself to the input it was derived from: a recomputation of
        # the same catalog + target reproduces this digest, so calibration can verify
        # the derivation instead of trusting the composer's word for it.
        derivation = EvidenceRef(
            ref=f"plan://{plan.plan_id}",
            source="derived",
            digest=plan_digest,
            observed_at=envelope_in.now,
        )
        return self.envelope(
            envelope_in,
            proposal=plan,
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=(derivation,),
            reason=f"composed {len(steps)} typed step(s); the schema has no free-form effect field",
        )

    @staticmethod
    def _selected(envelope_in: HeadInput) -> tuple[str, ...]:
        """Router output first, then an explicit selection, then the whole catalog."""
        upstream = envelope_in.envelope_in
        if isinstance(upstream, HeadEnvelope) and isinstance(upstream.proposal, Mapping):
            families = upstream.proposal.get("capability_families")
            if isinstance(families, (tuple, list)):
                return tuple(str(f) for f in families)
        explicit = envelope_in.facts.get("selected_capability_families")
        if isinstance(explicit, (tuple, list)):
            return tuple(str(f) for f in explicit)
        catalog = envelope_in.facts.get("capability_catalog")
        if isinstance(catalog, Mapping):
            return tuple(str(key) for key in catalog)
        return ()


class ErrorClassifierHead(ReferenceHead):
    """Map observations to stable families.  §6 row 4 — the raw record is immutable."""

    name = HeadName.ERROR_CLASSIFIER
    lane = "deterministic"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        raw_ref = envelope_in.facts.get("raw_error_ref")
        raw_digest = envelope_in.facts.get("raw_digest")
        families = _fact_map(envelope_in, "error_families")
        if not isinstance(raw_ref, str) or not isinstance(raw_digest, str):
            return self.abstain(envelope_in, "no immutable raw error reference was supplied")
        if not families:
            return self.abstain(envelope_in, "no error family table was supplied")
        observations = envelope_in.facts.get("observations")
        if not isinstance(observations, str) or not observations.strip():
            return self.abstain(envelope_in, "no observation text was supplied")
        text = observations.casefold()
        scored: list[tuple[int, str]] = []
        for code, needles in families.items():
            if str(code) not in ERROR_FAMILIES:
                return self.abstain(
                    envelope_in, f"family table names {code}, which is outside ERROR_FAMILIES"
                )
            hits = [len(str(n)) for n in tuple(needles or ()) if str(n).casefold() in text]
            if hits:
                scored.append((max(hits), str(code)))
        if not scored:
            return self.abstain(envelope_in, "no stable family matched the observation")
        scored.sort(key=lambda row: (-row[0], row[1]))
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            return self.abstain(
                envelope_in,
                "observation is ambiguous between "
                f"{scored[0][1]} and {scored[1][1]}; a tie is not a classification",
            )
        code = scored[0][1]
        return self.envelope(
            envelope_in,
            proposal=code,
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=(
                EvidenceRef(
                    ref=raw_ref,
                    source="observed",
                    digest=raw_digest,
                    observed_at=envelope_in.now,
                ),
            ),
            reason=f"matched {code} against the immutable raw record; the raw text was not altered",
        )


class ExplanationHead(ReferenceHead):
    """Render confirmed facts and labeled hypotheses plainly.  §6 row 5."""

    name = HeadName.EXPLANATION
    lane = "premium"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        ledger = [item for item in _facts_seq(envelope_in, "ledger") if isinstance(item, LedgerEntry)]
        usable = sorted((item for item in ledger if item.usable), key=lambda i: i.evidence.ref)
        if not usable:
            return self.abstain(envelope_in, "no confirmed evidence: nothing may be rendered as fact")
        refs = sorted({item.evidence.ref for item in usable})
        hypotheses = _fact_map(envelope_in, "hypotheses")
        backed = {
            str(cause): tuple(str(s) for s in tuple(support or ()))
            for cause, support in hypotheses.items()
            if tuple(str(s) for s in tuple(support or ()))
            and all(str(s) in refs for s in tuple(support or ()))
        }
        likely = min(backed) if backed else None
        proposal = {
            "confirmed_facts": refs,
            "likely_cause": likely,
            "hypotheses": [
                {"cause": cause, "label": "hypothesis", "support": list(backed[cause])}
                for cause in sorted(backed)
            ],
            "unknown_cause": likely is None,
            "raw_detail_ref": str(envelope_in.get("raw_error_ref", "")),
        }
        return self.envelope(
            envelope_in,
            proposal=proposal,
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=tuple(item.evidence for item in usable),
            reason="rendered %d confirmed fact(s); cause %s"
            % (len(refs), "stays unknown" if likely is None else f"labelled hypothesis {likely}"),
        )


class RecoveryPlannerHead(ReferenceHead):
    """Propose repair, rollback or safe alternatives.  §6 row 6."""

    name = HeadName.RECOVERY_PLANNER
    lane = "premium"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        allowed = tuple(str(a) for a in _facts_seq(envelope_in, "allowed_recoveries"))
        if not allowed:
            return self.abstain(
                envelope_in, "no allowed-recovery code set was supplied, so nothing may be proposed"
            )
        catalog = _fact_map(envelope_in, "recovery_catalog")
        fault = envelope_in.facts.get("fault")
        code = str(envelope_in.get("fault_code", ""))
        if isinstance(fault, CapabilityFault):
            code = fault.code
        elif isinstance(fault, ActionReceipt) and fault.error is not None:
            code = fault.error.code
        if not code:
            return self.abstain(envelope_in, "no observed failure code to recover from")
        options: list[dict] = []
        for option in sorted(allowed):
            entry = catalog.get(option)
            if not isinstance(entry, Mapping):
                continue
            if code not in {str(c) for c in tuple(entry.get("addresses", ()))}:
                continue
            options.append(
                {
                    "code": option,
                    "capability": entry.get("capability"),
                    "effect": entry.get("effect"),
                    "reversibility": entry.get("reversibility"),
                    "target": entry.get("target"),
                    "validated_by": "capability_broker",
                }
            )
        if not options:
            return self.abstain(
                envelope_in, f"no allowed recovery covers {code}; the operator must decide"
            )
        # Safer first, in the fixed §6 order: undo, then restore, then retry, then fall
        # back, then ask for a target, then stop.  Never an ordering a model chose.
        def rank(option: dict) -> tuple[int, str]:
            try:
                position = RECOVERY_ORDER.index(str(option.get("code")))
            except ValueError:  # a code outside the ladder goes last
                position = len(RECOVERY_ORDER)
            return (position, str(option.get("code")))

        options.sort(key=rank)
        return self.envelope(
            envelope_in,
            proposal=tuple(options),
            confidence=ConfidenceBand.HEURISTIC,
            reason=f"{len(options)} allowed recovery option(s) for {code}, pending broker validation",
        )


class CompatibilityHead(ReferenceHead):
    """Select native, sandboxed, web, Wine/Proton, VM or remote route.  §6 row 7."""

    name = HeadName.COMPATIBILITY
    lane = "deterministic"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        routes = tuple(str(r) for r in _facts_seq(envelope_in, "routes"))
        if not routes:
            return self.abstain(envelope_in, "no candidate route families were supplied")
        passports = _fact_map(envelope_in, "passports")
        availability = _fact_map(envelope_in, "availability")
        ledger = [item for item in _facts_seq(envelope_in, "ledger") if isinstance(item, LedgerEntry)]
        matrix: dict[str, str] = {}
        reasons: dict[str, str] = {}
        for route in routes:
            state, reason = route_passport_state(
                route, passports.get(route), ledger, availability
            )
            matrix[route] = state
            reasons[route] = reason
        ordered = [r for r in ROUTE_ORDER if r in matrix] + [r for r in routes if r not in ROUTE_ORDER]
        selected = next((r for r in ordered if matrix[r] == "PASS"), None)
        if selected is None:
            selected = next((r for r in ordered if matrix[r] == "PARTIAL"), None)
        proposal = {
            "matrix": matrix,
            "reasons": reasons,
            "selected": selected,
            "support_inferred_from_availability": False,
        }
        evidence = tuple(
            sorted(
                {
                    passports[r].get("evidence")
                    for r in routes
                    if isinstance(passports.get(r), Mapping)
                    and isinstance(passports[r].get("evidence"), EvidenceRef)
                    and matrix[r] != "NOT_CHECKED"
                },
                key=lambda ref: ref.ref,
            )
        )
        if selected is None:
            # The NOT_CHECKED matrix *is* the finding, so it is reported — but at a band
            # no caller may promote.  An abstention here would have to carry no
            # proposal, and the honest "we did not check" answer would be lost.
            return self.envelope(
                envelope_in,
                proposal=proposal,
                confidence=ConfidenceBand.EXPLORATORY,
                evidence=(),
                reason="no measured passport supports a route; every candidate stays NOT_CHECKED",
            )
        return self.envelope(
            envelope_in,
            proposal=proposal,
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            evidence=evidence,
            reason=f"selected {selected} from a measured passport",
        )


def route_passport_state(
    route: str,
    entry: object,
    ledger: Sequence[LedgerEntry],
    availability: Mapping[str, object],
) -> tuple[str, str]:
    """A passport state is reported only when it was measured with admissible evidence."""
    if not isinstance(entry, Mapping):
        if availability.get(route) not in (None, False):
            return "NOT_CHECKED", (
                f"{route} is available but untested: availability is not support "
                "(HZ_OS_UNTESTED_ROUTE)"
            )
        return "NOT_CHECKED", f"no passport recorded for {route}"
    state = str(entry.get("state", ""))
    if state not in PASSPORT_STATES or state == "NOT_CHECKED":
        return "NOT_CHECKED", f"passport for {route} is not a measured state"
    if not _passport_is_measured(entry, ledger):
        return "NOT_CHECKED", (
            f"{route} claims {state} without admissible measured evidence "
            "(a vendor or self-reported claim is not evidence)"
        )
    return state, f"{state} from a measured passport"


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

INFERENCE_HEAD_ORDER: tuple[str, ...] = (
    HeadName.INTENT_ROUTER.value,
    HeadName.EVIDENCE_RETRIEVER.value,
    HeadName.PLAN_COMPOSER.value,
    HeadName.ERROR_CLASSIFIER.value,
    HeadName.EXPLANATION.value,
    HeadName.RECOVERY_PLANNER.value,
    HeadName.COMPATIBILITY.value,
)
CALIBRATION_HEAD = HeadName.CALIBRATION
VETO_HEAD = HeadName.VETO


@dataclass(frozen=True)
class HeadReport:
    """What the fan-out produced.  Neither field nor method can remove a veto."""

    envelopes: tuple[HeadEnvelope, ...] = ()
    veto: VetoDecision | None = None
    veto_source: str = ""
    discarded: tuple[str, ...] = ()
    calibration: tuple[dict, ...] = ()

    def __post_init__(self) -> None:
        if self.veto is not None and not isinstance(self.veto, VetoDecision):
            raise HeadContractError("veto must be a VetoDecision")
        if self.veto is None and self.veto_source:
            raise HeadContractError("a veto_source without a veto is not representable")
        if not isinstance(self.envelopes, tuple):
            raise HeadContractError("envelopes must be a tuple")

    @property
    def stopped(self) -> bool:
        return self.veto is not None

    def promotable(self) -> tuple[HeadEnvelope, ...]:
        """The only consumer-facing gate.

        Two independent things must both hold, and a veto defeats the first of them
        permanently:

        * no veto was produced — a produced veto empties this set *regardless* of what
          any head returned afterwards, including ``abstained=False`` with a proposal;
        * calibration's assigned band (not the head's self-report) still permits
          promotion.  The calibration and veto heads report on the group, so they are
          never themselves promotable output.
        """
        if self.veto is not None:
            return ()
        graded = {
            str(row.get("head")): bool(row.get("promotable")) for row in self.calibration
        }
        allowed: list[HeadEnvelope] = []
        for env in self.envelopes:
            if env.head in (CALIBRATION_HEAD, VETO_HEAD):
                continue
            if not env.promotable:
                continue
            if graded.get(env.head.value, True) is False:
                continue
            allowed.append(env)
        return tuple(allowed)

    def band_of(self, head: HeadName) -> ConfidenceBand | None:
        for row in self.calibration:
            if row.get("head") == head.value:
                return _band(row.get("assigned_band"))
        return None

    def to_public_dict(self) -> dict[str, object]:
        return {
            "envelopes": [env.to_public_dict() for env in self.envelopes],
            "veto": None
            if self.veto is None
            else {
                "code": self.veto.code,
                "reason": self.veto.reason,
                "owner": self.veto.owner,
                "next_action": self.veto.next_action,
                "rule_id": self.veto.rule_id,
            },
            "veto_source": self.veto_source,
            "discarded": list(self.discarded),
            "calibration": [dict(row) for row in self.calibration],
            "promotable": [env.head.value for env in self.promotable()],
        }


class HeadRunner:
    """Fans heads out, collects envelopes, then applies calibration and the veto gate.

    ``gate`` is the deterministic :func:`li.heads.veto.deterministic_veto` binding.  It
    receives a :class:`HeadInput` — so it cannot be handed an effect surface either —
    and may only ever *add* a stop.  Calibration runs serially after the parallel
    stage because it grades the group's evidence.
    """

    def __init__(
        self,
        heads: Sequence[object] = (),
        *,
        calibration: object | None = None,
        gate: Callable[[HeadInput], VetoDecision | None] | None = None,
    ) -> None:
        collected = tuple(heads)
        names: list[str] = []
        for head in collected:
            assert_effect_free_signature(head)
            names.append(head.name.value)  # type: ignore[attr-defined]
        if calibration is not None:
            assert_effect_free_signature(calibration)
            names.append(calibration.name.value)  # type: ignore[attr-defined]
        if len(set(names)) != len(names):
            raise HeadContractError("each §6 head may appear at most once in a runner")
        self._heads = collected
        self._calibration = calibration
        self._gate = gate

    @property
    def heads(self) -> tuple[object, ...]:
        return self._heads

    @property
    def calibration(self) -> object | None:
        return self._calibration

    def run(self, envelope_in: HeadInput) -> HeadReport:
        if not isinstance(envelope_in, HeadInput):
            raise HeadContractError("HeadRunner.run takes a HeadInput")
        from li.heads.routing import fan_out  # local import: routing depends on this module

        envelopes = list(fan_out(self._heads, envelope_in))
        for head, envelope in zip(self._heads, envelopes):
            validate_envelope(head, envelope, envelope_in)
        calibration_envelope = None
        if self._calibration is not None:
            stage_two = envelope_in.with_facts(envelopes=tuple(envelopes))
            calibration_envelope = validate_envelope(
                self._calibration, self._calibration.run(stage_two), stage_two
            )
            envelopes.append(calibration_envelope)
        rows: tuple[dict, ...] = ()
        if calibration_envelope is not None and isinstance(
            calibration_envelope.proposal, (tuple, list)
        ):
            rows = tuple(dict(row) for row in calibration_envelope.proposal if isinstance(row, Mapping))
        veto, source = self._first_veto(envelopes, envelope_in)
        discarded: tuple[str, ...] = ()
        if veto is not None:
            discarded = tuple(
                env.head.value for env in envelopes if env.proposal is not None and not env.abstained
            )
        return HeadReport(
            envelopes=tuple(envelopes),
            veto=veto,
            veto_source=source,
            discarded=discarded,
            calibration=rows,
        )

    def _first_veto(
        self, envelopes: Sequence[HeadEnvelope], envelope_in: HeadInput
    ) -> tuple[VetoDecision | None, str]:
        for env in envelopes:
            if env.veto is not None:
                return env.veto, env.head.value
        if self._gate is not None:
            decision = self._gate(envelope_in)
            if decision is not None:
                if not isinstance(decision, VetoDecision):
                    raise HeadContractError("the veto gate must return a VetoDecision or None")
                return decision, "deterministic_gate"
        return None, ""


def default_heads() -> tuple[object, ...]:
    """The seven derivation heads, in §6 table order (calibration and veto are staged)."""
    return (
        IntentRouterHead(),
        EvidenceRetrieverHead(),
        PlanComposerHead(),
        ErrorClassifierHead(),
        ExplanationHead(),
        RecoveryPlannerHead(),
        CompatibilityHead(),
    )
