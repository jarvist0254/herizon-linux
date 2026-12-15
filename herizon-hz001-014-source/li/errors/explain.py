"""Plain-English explanation builder -- HZ-063, ARCHITECTURE.md section 9 + section 13 #15.

The public shape is section 9's twelve fields verbatim, plus the two that section 13 #15
adds:

    schema_version, occurrence_id, error_code, title, what_happened, impact,
    confirmed_evidence, likely_cause, confidence, next_actions, repairability,
    raw_detail_ref, provenance, allowed_recovery_codes

``confidence`` is the :class:`~li.hz.envelope.ConfidenceBand` ladder this lane already
owns (``CONFIRMED_BY_EVIDENCE`` ... ``INSUFFICIENT_EVIDENCE``).  Section 9's illustrative
JSON shows the bare word ``"confirmed"``; the band is the same claim in the vocabulary the
repository already enforces, and section 12 forbids a parallel one, so the band name is
what this contract carries.

``provenance`` and ``confidence`` are **separate axes** and both are required:
``provenance`` says what kind of claim the copy is (``confirmed`` / ``inferred`` /
``hypothesis``) while ``confidence`` says which band graded it.  A copy can therefore
state a confirmed fact whose *cause* is unknown -- exactly section 9's own example --
without letting the word "confirmed" leak onto an inference.

The head table's boundary for the *Explanation* head ("Cannot invent a cause") is
enforced by construction: ``title``, ``what_happened``, ``impact`` and ``repairability``
are ``init=False`` fields read out of the closed registry named by ``error_code``, so a
caller cannot put a sentence into them at all.  ``likely_cause`` is the one caller-supplied
prose field, and it is held to the same path-free, URL-free, placeholder-free,
sentence-shaped rules as the derived ones.

Every hard invariant runs in :meth:`Explanation.__post_init__` via :meth:`validate`, so an
invalid copy cannot be constructed; :meth:`validate` is also public so a caller can
*inspect* which check would fail instead of only catching an exception.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from li.hz.envelope import ConfidenceBand, EvidenceRef

from li.errors.codes import (
    CODE_VALUES,
    ERROR_CODES,
    HZ_UNCLASSIFIED,
    PROVENANCE_VOCABULARY,
    RECOVERY_CODES,
    EvidenceItem,
    classify,
    normalize_band,
    safe_template_token,
)
from li.errors.redaction import REDACTION_PLACEHOLDER

#: The public contract version.  Bumping it is a wire change, not a refactor.
ERROR_SCHEMA_VERSION = 1

#: Section 9's twelve fields plus section 13 #15's two.  The public dict has exactly
#: these keys, in this order.
PUBLIC_FIELDS: tuple[str, ...] = (
    "schema_version",
    "occurrence_id",
    "error_code",
    "title",
    "what_happened",
    "impact",
    "confirmed_evidence",
    "likely_cause",
    "confidence",
    "next_actions",
    "repairability",
    "raw_detail_ref",
    "provenance",
    "allowed_recovery_codes",
)

#: The section 13 #15 machine view.  Automation reads these and nothing else.
MACHINE_FIELDS: tuple[str, ...] = (
    "error_code",
    "provenance",
    "confidence",
    "evidence",
    "next_actions",
)

#: Prose copy is allowed letters, digits and sentence punctuation -- and nothing else.
#: ``/``, ``\\``, ``@``, ``<`` and ``>`` are outside the class, which is what makes "no
#: field may contain a path, a URL or a redaction placeholder" true by character set
#: rather than by a list of patterns to remember.
_PROSE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .,;:'\"()&+_%\-]{0,319}$")
_PATHISH_RE = re.compile(r"[\\/]|[A-Za-z]:[\\/]|://|\.[a-z]{2,6}/|@")
_OCCURRENCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-/]{0,127}$")

#: Which confidence bands each provenance may ride on.  A pair outside this table is a
#: copy that reads one way and means another.
_PROVENANCE_BANDS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "confirmed": frozenset({ConfidenceBand.CONFIRMED_BY_EVIDENCE.value}),
        "inferred": frozenset(
            {
                ConfidenceBand.DERIVED_FROM_INPUT.value,
                ConfidenceBand.HEURISTIC.value,
                ConfidenceBand.EXPLORATORY.value,
            }
        ),
        "hypothesis": frozenset(
            {
                ConfidenceBand.HEURISTIC.value,
                ConfidenceBand.EXPLORATORY.value,
                ConfidenceBand.INSUFFICIENT_EVIDENCE.value,
            }
        ),
    }
)

CAUSE_MAX_CHARS = 240

#: The machine-readable names :meth:`Explanation.validate` can emit.
VIOLATION_CODES: tuple[str, ...] = (
    "schema_version",
    "occurrence_id",
    "error_code_unknown",
    "copy_field_invalid",
    "copy_exceeds_bound",
    "prose_contains_path_or_url",
    "prose_contains_placeholder",
    "cause_without_evidence",
    "cause_band_insufficient",
    "cause_not_a_sentence",
    "provenance_unknown",
    "provenance_band_mismatch",
    "confirmed_without_authoritative_evidence",
    "abstention_carries_a_cause",
    "abstention_carries_evidence",
    "classified_without_evidence",
    "unclassified_confidence_mismatch",
    "next_action_outside_allowed",
    "allowed_recovery_codes_unknown",
    "recovery_codes_not_a_superset",
    "raw_detail_ref_invalid",
    "evidence_item_invalid",
    "evidence_statement_unsafe",
)


class ExplanationInvariantError(ValueError):
    """Raised when a copy would misrepresent what is confirmed.

    ``violations`` names the machine-readable checks that failed.
    """

    def __init__(self, message: str, violations: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.violations: tuple[str, ...] = tuple(dict.fromkeys(violations))


def _check_prose(value: object, out: list[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        out.append("copy_field_invalid")
        return
    if len(value) > 320:
        out.append("copy_exceeds_bound")
    if REDACTION_PLACEHOLDER in value:
        out.append("prose_contains_placeholder")
    if _PATHISH_RE.search(value):
        out.append("prose_contains_path_or_url")
    if not _PROSE_RE.match(value):
        out.append("copy_field_invalid")


@dataclass(frozen=True)
class Explanation:
    """One bounded, redacted, plain-English account of a single occurrence.

    Four of the fourteen fields are not accepted as input at all -- they are read out of
    the closed registry that ``error_code`` names -- which is the mechanism behind "no
    field may contain prose parsed from raw error text".
    """

    occurrence_id: str
    error_code: str
    provenance: str
    confidence: ConfidenceBand = ConfidenceBand.INSUFFICIENT_EVIDENCE
    confirmed_evidence: tuple[EvidenceItem, ...] = ()
    next_actions: tuple[str, ...] = ()
    likely_cause: str | None = None
    raw_detail_ref: str = "evidence/error/raw"
    allowed_recovery_codes: frozenset[str] = frozenset()
    facts: Mapping[str, object] = field(default_factory=dict)
    schema_version: int = ERROR_SCHEMA_VERSION
    # Derived from the registry; never supplied.
    title: str = field(init=False, default="")
    what_happened: str = field(init=False, default="")
    impact: str = field(init=False, default="")
    repairability: str = field(init=False, default="")
    # Filled by the filtering step below, so a caller cannot pre-load a benign-looking
    # suppression list.
    suppressed_actions: tuple[str, ...] = field(init=False, default=())

    def __post_init__(self) -> None:
        if self.error_code not in CODE_VALUES:
            raise ExplanationInvariantError(
                f"error_code must come from the closed registry: {self.error_code!r}",
                ("error_code_unknown",),
            )
        definition = ERROR_CODES[self.error_code]

        object.__setattr__(self, "confidence", normalize_band(self.confidence))

        occurrence_id = self.occurrence_id if isinstance(self.occurrence_id, str) else ""
        occurrence_id = occurrence_id.strip()
        if not _OCCURRENCE_ID_RE.match(occurrence_id):
            raise ExplanationInvariantError(
                "occurrence_id must be a short opaque identifier", ("occurrence_id",)
            )
        object.__setattr__(self, "occurrence_id", occurrence_id)

        raw_detail_ref = (
            self.raw_detail_ref if isinstance(self.raw_detail_ref, str) else ""
        ).strip()
        if (
            not _REF_RE.match(raw_detail_ref)
            or "\\" in raw_detail_ref
            or bool(re.match(r"^[A-Za-z]:", raw_detail_ref))
            or "@" in raw_detail_ref
            or "://" in raw_detail_ref
        ):
            # An opaque evidence pointer, never a URL and never a filesystem path.  This
            # is stricter than the collector's own storage refs on purpose: this field is
            # published to a UI and to automation.
            raise ExplanationInvariantError(
                "raw_detail_ref must be an opaque reference, never a path or identity",
                ("raw_detail_ref_invalid",),
            )
        object.__setattr__(self, "raw_detail_ref", raw_detail_ref)

        # The four derived fields: this is the whole mechanism for "raw text goes only to
        # raw_detail_ref".
        object.__setattr__(self, "title", definition.title)
        object.__setattr__(self, "what_happened", definition.render_what_happened(self.facts))
        object.__setattr__(self, "impact", definition.render_impact())
        object.__setattr__(self, "repairability", definition.repairability)
        object.__setattr__(self, "facts", MappingProxyType(dict(self.facts or {})))

        evidence = tuple(self.confirmed_evidence)
        if any(not isinstance(item, EvidenceItem) for item in evidence):
            raise ExplanationInvariantError(
                "confirmed_evidence entries must be EvidenceItem", ("evidence_item_invalid",)
            )
        object.__setattr__(self, "confirmed_evidence", evidence)

        allowed_input = self.allowed_recovery_codes
        if isinstance(allowed_input, (str, bytes)) or not isinstance(
            allowed_input, (frozenset, set, list, tuple)
        ):
            raise ExplanationInvariantError(
                "allowed_recovery_codes must be a collection of recovery codes",
                ("allowed_recovery_codes_unknown",),
            )
        allowed = frozenset(str(code).strip() for code in allowed_input if str(code).strip())
        unknown_allowed = sorted(allowed - RECOVERY_CODES)
        if unknown_allowed:
            # An invented capability is refused loudly.  Silently dropping it would make
            # ``allowed_recovery_codes`` disagree with what the caller asked for in a way
            # downstream automation could not see.
            raise ExplanationInvariantError(
                f"allowed_recovery_codes outside the closed set: {unknown_allowed}",
                ("allowed_recovery_codes_unknown",),
            )
        object.__setattr__(self, "allowed_recovery_codes", allowed)

        requested = tuple(self.next_actions)
        if any(not isinstance(code, str) for code in requested):
            raise ExplanationInvariantError(
                "next_actions entries must be recovery-code strings",
                ("next_action_outside_allowed",),
            )
        kept: list[str] = []
        dropped: list[str] = []
        for code in requested:
            token = code.strip()
            if not token:
                continue
            if token in kept:
                continue  # a repeat is a duplicate, not a suppression
            if token in allowed:
                kept.append(token)
            else:
                dropped.append(token)
        object.__setattr__(self, "next_actions", tuple(kept))
        object.__setattr__(self, "suppressed_actions", tuple(dict.fromkeys(dropped)))

        if self.provenance not in PROVENANCE_VOCABULARY:
            raise ExplanationInvariantError(
                f"provenance must be one of {sorted(PROVENANCE_VOCABULARY)}",
                ("provenance_unknown",),
            )

        violations = self.validate()
        if violations:
            raise ExplanationInvariantError(
                "explanation violates " + ", ".join(violations), violations
            )

    # --- invariants -----------------------------------------------------------
    def validate(self) -> tuple[str, ...]:
        """Every hard invariant, as machine-readable violation codes.

        Called from ``__post_init__``, so a constructed explanation is always valid.  The
        list form exists so a caller can inspect a failure, and so a test can perturb one
        field and name the one check that must fire.
        """
        out: list[str] = []
        definition = ERROR_CODES[self.error_code]

        if self.schema_version != ERROR_SCHEMA_VERSION:
            out.append("schema_version")

        for name in ("title", "what_happened", "impact", "repairability"):
            _check_prose(getattr(self, name), out)
        if self.likely_cause is not None:
            _check_prose(self.likely_cause, out)
            if not isinstance(self.likely_cause, str) or len(self.likely_cause) > CAUSE_MAX_CHARS:
                out.append("copy_exceeds_bound")
            elif not self.likely_cause.endswith("."):
                # A cause is a sentence this system wrote, not a fragment pasted out of a
                # log line.  This is the mechanical half of "never prose parsed from raw
                # error text".
                out.append("cause_not_a_sentence")

        for item in self.confirmed_evidence:
            statement = item.statement
            if REDACTION_PLACEHOLDER in statement:
                out.append("prose_contains_placeholder")
            if _PATHISH_RE.search(statement):
                out.append("prose_contains_path_or_url")
            if not statement or statement != statement.strip():
                out.append("evidence_statement_unsafe")
            elif not _PROSE_RE.match(statement):
                out.append("evidence_statement_unsafe")

        band = self.confidence.value
        has_evidence_ref = any(item.has_ref for item in self.confirmed_evidence)
        authoritative = any(item.authoritative for item in self.confirmed_evidence)

        if self.likely_cause is not None:
            if band == ConfidenceBand.INSUFFICIENT_EVIDENCE.value:
                out.append("cause_band_insufficient")
            if not has_evidence_ref:
                out.append("cause_without_evidence")

        if self.provenance not in _PROVENANCE_BANDS:
            out.append("provenance_unknown")
        elif band not in _PROVENANCE_BANDS[self.provenance]:
            out.append("provenance_band_mismatch")
        if self.provenance == "confirmed" and not authoritative:
            out.append("confirmed_without_authoritative_evidence")

        if definition.abstention:
            # The classifier abstained, so nothing may be asserted about a cause and no
            # evidence may be displayed as if it supported a family.  Section 13 #5.
            if self.likely_cause is not None:
                out.append("abstention_carries_a_cause")
            if self.confirmed_evidence:
                out.append("abstention_carries_evidence")
            if band != ConfidenceBand.INSUFFICIENT_EVIDENCE.value:
                out.append("unclassified_confidence_mismatch")
        else:
            if band == ConfidenceBand.INSUFFICIENT_EVIDENCE.value:
                out.append("unclassified_confidence_mismatch")
            if not self.confirmed_evidence:
                out.append("classified_without_evidence")

        if not set(self.next_actions) <= self.allowed_recovery_codes:
            out.append("recovery_codes_not_a_superset")
        return tuple(dict.fromkeys(out))

    def assert_valid(self) -> None:
        violations = self.validate()
        if violations:
            raise ExplanationInvariantError(
                "explanation violates " + ", ".join(violations), violations
            )

    # --- views ----------------------------------------------------------------
    def evidence_statements(self) -> tuple[str, ...]:
        return tuple(item.statement for item in self.confirmed_evidence)

    def to_public_dict(self) -> dict[str, object]:
        """The section 9 shape plus section 13 #15's two fields.  Exactly 14 keys."""
        return {
            "schema_version": self.schema_version,
            "occurrence_id": self.occurrence_id,
            "error_code": self.error_code,
            "title": self.title,
            "what_happened": self.what_happened,
            "impact": self.impact,
            "confirmed_evidence": list(self.evidence_statements()),
            "likely_cause": self.likely_cause,
            "confidence": self.confidence.value,
            "next_actions": list(self.next_actions),
            "repairability": self.repairability,
            "raw_detail_ref": self.raw_detail_ref,
            "provenance": self.provenance,
            "allowed_recovery_codes": sorted(self.allowed_recovery_codes),
        }

    def to_machine_dict(self) -> dict[str, object]:
        """Section 13 #15: what automation consumes.  Never the prose.

        Only ``error_code``, ``provenance``, ``confidence``, typed evidence and the
        recovery codes appear.  ``title``, ``what_happened`` and ``impact`` are absent by
        design so a caller cannot reach for them by accident, and the whole public copy is
        available separately when a human is the consumer.
        """
        return {
            "error_code": self.error_code,
            "provenance": self.provenance,
            "confidence": self.confidence.value,
            "evidence": [item.to_machine_dict() for item in self.confirmed_evidence],
            "next_actions": list(self.next_actions),
        }

    def diagnostics(self) -> dict[str, object]:
        """Where a suggestion was dropped -- kept out of the public copy on purpose."""
        return {
            "suppressed_actions": list(self.suppressed_actions),
            "registry_effect": definition_effect(self.error_code),
            "availability": ERROR_CODES[self.error_code].availability.value,
            "owner": ERROR_CODES[self.error_code].owner,
        }

    def render(self) -> str:
        """Operator-facing text.  Automation must use the dicts instead."""
        cause = (
            "cause unknown"
            if self.likely_cause is None
            else f"likely cause ({self.provenance}): {self.likely_cause}"
        )
        actions = ", ".join(self.next_actions) or "no permitted recovery offered"
        return (
            f"{self.title} [{self.error_code} / {self.provenance} / "
            f"{self.confidence.value}] {self.what_happened} {self.impact} {cause}. "
            f"Options: {actions}."
        )


def definition_effect(code: str) -> str:
    """The registry's effect claim for a code (``nothing_changed``, ``unknown``, ...)."""
    definition = ERROR_CODES.get(code)
    return "" if definition is None else definition.effect


def explain(
    observation: Any,
    *,
    allowed_recovery_codes: Iterable[str] | None = None,
    extra_evidence: Iterable[EvidenceItem] = (),
    likely_cause: str | None = None,
    occurrence_id: str = "",
    raw_detail_ref: str = "",
    facts: Mapping[str, object] | None = None,
    confidence: ConfidenceBand | str | None = None,
) -> Explanation:
    """Classify an observation and build its plain-English copy.

    Total on the *classification* axis, like :func:`li.errors.codes.classify`: an
    observation that cannot be place produces an ``HZ_UNCLASSIFIED`` copy with
    ``INSUFFICIENT_EVIDENCE``, no cause and provenance ``hypothesis`` -- never a guess.
    The two identity arguments are a caller contract, not a guess surface: an invalid or
    missing ``occurrence_id`` / ``raw_detail_ref`` raises, because minting a
    plausible-looking one would break the binding between a copy and the log line behind
    it.

    ``allowed_recovery_codes`` defaults to ``None``, which is treated as the empty set.
    That is fail-closed: a caller that has not decided what recovery is permitted gets no
    suggestions, and the registry's suggestions are recorded as
    :attr:`Explanation.suppressed_actions` rather than being quietly kept.
    """
    classification = classify(observation)

    resolved_id = _clean(occurrence_id) or _attribute(observation, "occurrence_id")
    if not _OCCURRENCE_ID_RE.match(resolved_id or ""):
        raise ExplanationInvariantError(
            "an explanation must name a well-formed occurrence_id", ("occurrence_id",)
        )
    resolved_ref = _clean(raw_detail_ref) or _attribute(observation, "raw_ref")
    if not resolved_ref:
        raise ExplanationInvariantError(
            "an explanation must point at the raw detail reference",
            ("raw_detail_ref_invalid",),
        )

    merged_facts: dict[str, object] = dict(classification.facts)
    for key, value in dict(facts or {}).items():
        if safe_template_token(value) is not None:
            merged_facts[str(key)] = value

    evidence: list[EvidenceItem] = list(classification.evidence)
    if not classification.abstained:
        evidence.extend(item for item in extra_evidence if isinstance(item, EvidenceItem))

    band = classification.confidence if confidence is None else normalize_band(confidence)
    provenance = classification.provenance
    if classification.abstained:
        # An abstention is fixed to its own pair: nothing may put a confirmed label on
        # "unknown".  The cause is *not* nulled out here -- a head that supplies one
        # anyway must meet the invariant (``abstention_carries_a_cause``) rather than
        # have its input silently rewritten into something safe.
        band = ConfidenceBand.INSUFFICIENT_EVIDENCE
        provenance = "hypothesis"
    # A caller-supplied ``confidence`` is taken at face value, so a pair the classifier
    # did not earn reaches :meth:`Explanation.validate` and raises.  Nothing here
    # rewrites a claim in either direction.

    allowed = (
        frozenset(_clean(code) for code in allowed_recovery_codes if _clean(code))
        if allowed_recovery_codes is not None
        else frozenset()
    )

    return Explanation(
        occurrence_id=resolved_id,
        error_code=classification.code,
        provenance=provenance,
        confidence=band,
        confirmed_evidence=tuple(evidence),
        # The registry proposes; the caller's allowed set decides.  Passing the full
        # proposal in is what makes ``suppressed_actions`` observable.
        next_actions=tuple(sorted(classification.default_recovery_codes)),
        likely_cause=likely_cause,
        raw_detail_ref=resolved_ref,
        allowed_recovery_codes=allowed,
        facts=merged_facts,
    )


def _clean(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _attribute(obj: object, name: str) -> str:
    value = _clean(getattr(obj, name, None))
    if value:
        return value
    if isinstance(obj, Mapping):
        return _clean(obj.get(name))
    return ""


def public_shape_report() -> dict[str, object]:
    """The contract as data, so a reviewer can diff it against section 9."""
    sample = Explanation(
        occurrence_id="err-shape-probe",
        error_code="HZ_STORAGE_SPACE_INSUFFICIENT",
        provenance="confirmed",
        confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
        confirmed_evidence=(
            EvidenceItem(
                kind="bytes_free",
                value="2.1",
                unit="GB",
                suffix="free",
                ref=EvidenceRef(
                    ref="evidence/error/signal",
                    source="observed",
                    digest="0" * 64,
                    observed_at="2026-09-24T00:00:00+00:00",
                ),
            ),
        ),
        next_actions=("files.review_large",),
        raw_detail_ref="evidence/error/raw",
        allowed_recovery_codes=frozenset(
            {"files.review_large", "errors.expand_raw", "operator.review"}
        ),
    )
    return {
        "schema_version": ERROR_SCHEMA_VERSION,
        "public_fields": list(PUBLIC_FIELDS),
        "machine_fields": list(MACHINE_FIELDS),
        "public_keys": sorted(sample.to_public_dict()),
        "machine_keys": sorted(sample.to_machine_dict()),
        "violation_codes": list(VIOLATION_CODES),
        "provenance_vocabulary": sorted(PROVENANCE_VOCABULARY),
        "abstention_code": HZ_UNCLASSIFIED,
        "sample": sample.to_public_dict(),
    }
