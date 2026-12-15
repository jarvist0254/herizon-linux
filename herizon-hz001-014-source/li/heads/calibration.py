"""Confidence calibration — ARCHITECTURE.md §6 row 8 (HZ-064).

*"Calibration — Estimate confidence and choose abstention — Cannot override failed
evidence."*

Two rules drive everything here:

1. A band is **computed from evidence**, never accepted from the head that proposed.
   The head's own :class:`~li.hz.envelope.ConfidenceBand` is used only as a *ceiling
   cap*: :func:`calibrate` assigns ``min(reported, evidence_ceiling)``, so calibration
   can only ever move a claim **down** the §2.1 ladder.  Every move is recorded as
   ``reported_band`` / ``assigned_band`` plus the reason.
2. ``SELF_REPORTED`` — a vendor page, a model's own statement of confidence — is never
   evidence.  :class:`~li.heads.base.LedgerEntry.claim_kind` is the anti-laundering
   field: relabelling a vendor claim as an ``observed``
   :class:`~li.hz.envelope.EvidenceRef` still contributes nothing, because the ceiling
   is computed from :data:`~li.heads.base.ADMISSIBLE_CLAIM_KINDS` only.

Failed verification is terminal: an envelope citing evidence whose verification came
back ``FAIL`` is pinned to ``INSUFFICIENT_EVIDENCE`` and is not promotable.  There is no
parameter on :func:`calibrate` that would let a caller argue with that.

Deterministic and model-free: no clock, no I/O, no import outside ``li.hz`` /
``li.heads.base``.
"""
from __future__ import annotations

from dataclasses import dataclass

from li.hz.envelope import ConfidenceBand, HeadEnvelope, HeadName
from li.heads.base import (
    PROMOTABLE_BANDS,
    HeadContractError,
    HeadInput,
    LedgerEntry,
    ReferenceHead,
    band_rank,
    _facts_seq,
)

__all__ = [
    "PROMOTABLE_BANDS",
    "CalibratedBand",
    "CalibrationHead",
    "band_ceiling",
    "calibrate",
]


@dataclass(frozen=True)
class CalibratedBand:
    """The audit row: what the head claimed, what the evidence supports, and why."""

    head: HeadName
    reported_band: ConfidenceBand
    assigned_band: ConfidenceBand
    reasons: tuple[str, ...] = ()
    carries_proposal: bool = False
    promotable: bool = False
    cited_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.head, HeadName):
            raise ValueError("head must be a HeadName")
        for name in ("reported_band", "assigned_band"):
            value = getattr(self, name)
            if not isinstance(value, ConfidenceBand):
                raise ValueError(f"{name} must be a ConfidenceBand from the fixed ladder")
        if band_rank(self.assigned_band) > band_rank(self.reported_band):
            raise ValueError("calibration may not upgrade a self-reported band")
        if self.assigned_band is not self.reported_band and not self.reasons:
            raise ValueError("a downgrade must record why")
        if self.promotable and (
            self.assigned_band not in PROMOTABLE_BANDS
            or not self.carries_proposal
        ):
            raise ValueError("only a proposal at CONFIRMED/DERIVED may be promotable")

    @property
    def downgraded(self) -> bool:
        return self.assigned_band is not self.reported_band

    @property
    def dropped(self) -> bool:
        """Calibration's abstention choice for this head's output."""
        return self.carries_proposal and not self.promotable

    def to_public_dict(self) -> dict[str, object]:
        return {
            "head": self.head.value,
            "reported_band": self.reported_band.value,
            "assigned_band": self.assigned_band.value,
            "reasons": list(self.reasons),
            "carries_proposal": self.carries_proposal,
            "promotable": self.promotable,
            "cited_refs": list(self.cited_refs),
        }


def band_ceiling(
    envelope: HeadEnvelope, ledger: tuple[LedgerEntry, ...] | list[LedgerEntry]
) -> tuple[ConfidenceBand, tuple[str, ...], tuple[LedgerEntry, ...]]:
    """The strongest band the *ledger* grants this envelope, plus the entries used.

    The envelope's own ``confidence`` is never read here — that is the point.
    """
    refs = {item.ref for item in envelope.evidence}
    hits = [entry for entry in ledger if entry.evidence.ref in refs]
    if envelope.abstained:
        return ConfidenceBand.INSUFFICIENT_EVIDENCE, (
            "the head abstained; calibration records the abstention",
        ), ()
    if envelope.vetoed or envelope.proposal is None:
        return ConfidenceBand.INSUFFICIENT_EVIDENCE, (
            "the envelope carries no proposal to grade",
        ), ()
    failed = sorted(entry.evidence.ref for entry in hits if entry.failed)
    if failed:
        return (
            ConfidenceBand.INSUFFICIENT_EVIDENCE,
            (
                "evidence failed independent verification: "
                + ", ".join(failed)
                + " (calibration cannot override failed evidence)",
            ),
            (),
        )
    usable = sorted((entry for entry in hits if entry.usable), key=lambda e: e.evidence.ref)
    if usable:
        ceiling = max((entry.ceiling for entry in usable), key=band_rank)
        return (
            ceiling,
            (
                f"{len(usable)} admissible verified ledger ref(s) support this envelope "
                f"(ceiling {ceiling.value})",
            ),
            tuple(usable),
        )
    admissible = [entry for entry in hits if entry.admissible]
    if hits and not admissible:
        return (
            ConfidenceBand.INSUFFICIENT_EVIDENCE,
            (
                "only self-reported, vendor or model claims were offered for "
                + ", ".join(sorted(refs))
                + "; a claim is not evidence",
            ),
            (),
        )
    if admissible:
        return (
            ConfidenceBand.EXPLORATORY,
            (
                "admissible evidence is not verified ("
                + ", ".join(
                    f"{entry.evidence.ref}:{entry.verification.value}" for entry in admissible
                )
                + ")",
            ),
            (),
        )
    if envelope.evidence:
        return (
            ConfidenceBand.EXPLORATORY,
            (
                "the envelope cites refs the evidence ledger has no entry for: "
                + ", ".join(sorted(refs)),
            ),
            (),
        )
    return (
        ConfidenceBand.DERIVED_FROM_INPUT
        if envelope.lane == "deterministic"
        else ConfidenceBand.HEURISTIC,
        (
            "no evidence was cited: a deterministic rule may be recomputed from its "
            "inputs, a model claim may not",
        ),
        (),
    )


def calibrate(
    envelopes: tuple[HeadEnvelope, ...] | list[HeadEnvelope],
    ledger: tuple[LedgerEntry, ...] | list[LedgerEntry],
) -> tuple[CalibratedBand, ...]:
    """Grade every envelope from the ledger.  Order follows ``envelopes``.

    No argument here can raise a band, excuse a failed verification, or admit a
    self-reported claim: the ladder and the admissible kinds are fixed.
    """
    rows: list[CalibratedBand] = []
    seen: set[str] = set()
    for envelope in envelopes:
        if not isinstance(envelope, HeadEnvelope):
            raise TypeError("calibrate takes HeadEnvelope objects")
        if envelope.head is HeadName.CALIBRATION:
            raise ValueError("calibration grades the other heads, never itself")
        if envelope.head.value in seen:
            raise ValueError(f"duplicate {envelope.head.value} envelope in one calibration pass")
        seen.add(envelope.head.value)
        ceiling, reason, usable = band_ceiling(envelope, ledger)
        assigned = min((envelope.confidence, ceiling), key=band_rank)
        reasons = [f"self-reported {envelope.confidence.value}", f"evidence ceiling {ceiling.value}"]
        reasons.extend(reason)
        if assigned is not envelope.confidence:
            reasons.append(f"downgraded to {assigned.value}")
        promotable = (
            envelope.proposal is not None
            and not envelope.abstained
            and not envelope.vetoed
            and assigned in PROMOTABLE_BANDS
        )
        if not promotable and envelope.proposal is not None and not envelope.abstained:
            reasons.append("proposal is not promotable at this band")
        rows.append(
            CalibratedBand(
                head=envelope.head,
                reported_band=envelope.confidence,
                assigned_band=assigned,
                reasons=tuple(reasons),
                carries_proposal=envelope.proposal is not None,
                promotable=promotable,
                cited_refs=tuple(sorted(entry.evidence.ref for entry in usable)),
            )
        )
    return tuple(rows)


class CalibrationHead(ReferenceHead):
    """§6 row 8, as a head: reads the group plus the ledger, emits the grading table."""

    name = HeadName.CALIBRATION
    lane = "deterministic"

    def propose(self, envelope_in: HeadInput) -> HeadEnvelope:
        if not isinstance(envelope_in, HeadInput):
            raise HeadContractError("calibration expects a HeadInput")
        envelopes = tuple(
            item
            for item in _facts_seq(envelope_in, "envelopes")
            if isinstance(item, HeadEnvelope) and item.head is not HeadName.CALIBRATION
        )
        ledger = [
            item for item in _facts_seq(envelope_in, "ledger") if isinstance(item, LedgerEntry)
        ]
        if not envelopes:
            return self.abstain(envelope_in, "no head output was supplied to grade")
        rows = calibrate(envelopes, ledger)
        graded = {row.head.value for row in rows}
        missing = [env.head.value for env in envelopes if env.head.value not in graded]
        if missing:
            raise AssertionError(f"calibration skipped {missing}")  # pragma: no cover - guard
        proposal = [row.to_public_dict() for row in rows]
        evidence = tuple(
            sorted(
                {
                    entry.evidence
                    for row in rows
                    for entry in ledger
                    if entry.evidence.ref in row.cited_refs and entry.usable
                },
                key=lambda ref: (ref.ref, ref.digest),
            )
        )
        dropped = [row.head.value for row in rows if row.dropped]
        return self.envelope(
            envelope_in,
            proposal=proposal,
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            evidence=evidence,
            reason=(
                f"graded {len(rows)} envelope(s); {len(evidence)} ledger ref(s) admissible"
                + (f"; proposals dropped: {', '.join(dropped)}" if dropped else "")
            ),
        )
