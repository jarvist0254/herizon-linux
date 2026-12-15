"""Action receipt contract — ARCHITECTURE.md §3.2.

``li/capabilities/action_contracts.py`` owns the pre-HZ *request* shape
(``ActionRequest``) and ``li/capabilities/file_transaction_contracts.py`` owns the
file-transaction shape.  Neither emits the §3.2 receipt with an independent verifier
outcome, so this module adds exactly that and binds it to the existing request digest
via :attr:`ActionReceipt.request_digest`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from li.hz.availability import CapabilityFault
from li.hz.values import canonical_digest, parse_iso8601_utc

RECEIPT_SCHEMA_VERSION = 1

#: §3.2 ``verification`` plus the two states an interrupted action can legally end in.
VERIFICATION_OUTCOMES: tuple[str, ...] = (
    "PASS",
    "FAIL",
    "PARTIAL",
    "UNCERTAIN",
    "UNVERIFIED",
)

#: ``effect_state`` values.  ``none`` is what a refusal must carry.
EFFECT_STATES: tuple[str, ...] = (
    "none",
    "admitted",
    "dispatched",
    "observed",
    "reconciled",
    "undone",
    "uncertain",
)

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class VerificationOutcome(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    PARTIAL = "PARTIAL"
    UNCERTAIN = "UNCERTAIN"
    UNVERIFIED = "UNVERIFIED"


@dataclass(frozen=True)
class ActionReceipt:
    """Post-effect evidence.  ``verification`` is the *verifier's*, never the writer's.

    Invariants that make a fake receipt hard to write by accident:
      * an ``observed`` effect needs at least one observation reference;
      * a non-``none`` effect may not report ``PASS`` without an observation;
      * a refusal (``effect_state='none'``) may not claim ``PASS``;
      * ``request_digest`` must be the digest of the request that was executed.
    """

    schema_version: int
    task_id: str
    action_id: str
    capability: str
    request_digest: str
    effect_state: str
    target_ref: str
    started_at: str
    finished_at: str
    observation_refs: tuple[str, ...] = ()
    external_object_id: str | None = None
    undo_ref: str | None = None
    reconciliation_ref: str | None = None
    error: CapabilityFault | None = None
    verification: VerificationOutcome = VerificationOutcome.UNVERIFIED
    verifier: str = "independent"
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != RECEIPT_SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {RECEIPT_SCHEMA_VERSION}")
        for name in ("task_id", "action_id", "capability", "target_ref"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if not isinstance(self.request_digest, str) or not _DIGEST_RE.match(
            self.request_digest
        ):
            raise ValueError("request_digest must be sha256:<64 hex>")
        if self.effect_state not in EFFECT_STATES:
            raise ValueError(f"effect_state must be one of {EFFECT_STATES}")
        if not isinstance(self.verification, VerificationOutcome):
            raise ValueError("verification must be a VerificationOutcome")
        if not isinstance(self.observation_refs, tuple) or not isinstance(
            self.evidence_refs, tuple
        ):
            raise ValueError("observation_refs/evidence_refs must be tuples")
        started = parse_iso8601_utc(self.started_at)
        finished = parse_iso8601_utc(self.finished_at)
        if finished < started:
            raise ValueError("finished_at precedes started_at")
        if self.effect_state == "none":
            if self.verification is VerificationOutcome.PASS:
                raise ValueError("a receipt with no effect cannot report PASS")
            if self.verification is VerificationOutcome.PARTIAL:
                raise ValueError("a receipt with no effect cannot report PARTIAL")
        if self.verification is VerificationOutcome.PASS and not self.observation_refs:
            raise ValueError("PASS requires at least one observation reference")
        if self.verification is VerificationOutcome.PARTIAL and not self.observation_refs:
            raise ValueError("PARTIAL requires at least one observation reference")
        if self.error is not None:
            if not isinstance(self.error, CapabilityFault):
                raise ValueError("error must be a CapabilityFault")
            if self.error.allowed:
                raise ValueError("an available state cannot be recorded as an error")
        if self.verification is VerificationOutcome.PASS and self.error is not None:
            raise ValueError("PASS and an error are mutually exclusive")
        if self.verifier == "writer":
            raise ValueError("the writer may not be the verifier (§13)")
        object.__setattr__(self, "task_id", self.task_id.strip())
        object.__setattr__(self, "action_id", self.action_id.strip())

    @property
    def receipt_digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "task_id": self.task_id,
            "action_id": self.action_id,
            "capability": self.capability,
            "request_digest": self.request_digest,
            "effect_state": self.effect_state,
            "target_ref": self.target_ref,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "observation_refs": list(self.observation_refs),
            "external_object_id": self.external_object_id,
            "undo_ref": self.undo_ref,
            "reconciliation_ref": self.reconciliation_ref,
            "error": None if self.error is None else self.error.to_public_dict(),
            "verification": self.verification.value,
            "verifier": self.verifier,
            "evidence_refs": list(self.evidence_refs),
        }

    def render(self) -> str:
        """Human copy for an operator panel.  Automation must use the dict."""
        verdict = self.verification.value
        detail = "" if self.error is None else f" ({self.error.code})"
        return (
            f"{self.capability} on {self.target_ref}: effect={self.effect_state}, "
            f"verified={verdict}{detail}"
        )
