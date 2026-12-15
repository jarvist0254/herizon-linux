"""Plain-English Error Intelligence -- HZ-063.

ARCHITECTURE.md section 9 ("Plain-English Error Intelligence") requires the two halves to
stay separate, and this package keeps them in four modules with one dependency direction:

    li/errors/explain.py  ->  li/errors/codes.py  ->  li/errors/redaction.py
    li/errors/collector.py -> li/errors/codes.py, li/errors/redaction.py
    everything here       -> li/hz/*  (the frozen contract vocabulary; never redefined)

* :mod:`li.errors.codes` -- the closed registry of stable ``HZ_*`` codes and the *total*
  classifier.  Anything it cannot place becomes ``HZ_UNCLASSIFIED`` at
  ``INSUFFICIENT_EVIDENCE``; it never guesses and never raises.
* :mod:`li.errors.collector` -- the append-only occurrence log.  Immutable raw records,
  bounded strings, a replayed ``occurrence_id`` raises.
* :mod:`li.errors.redaction` -- deterministic, shape-based secret removal that runs
  *before* any copy exists, bounded in length.
* :mod:`li.errors.explain` -- the public contract: section 9's twelve fields plus
  ``provenance`` and ``allowed_recovery_codes``, with the confirmed / inferred / hypothesis
  split enforced at construction.  The builder is :func:`li.errors.explain.explain`,
  re-exported here as :func:`explain_error` so the module name stays reachable.

The pipeline the brief names -- "immutable raw errors -> stable codes -> redacted bounded
copy -> explanation" -- is :func:`report`, below.  Automation consumes
:meth:`Explanation.to_machine_dict`; a human consumes
:meth:`Explanation.to_public_dict`.  Nothing here parses prose, and nothing here decides
whether an action is allowed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from li.errors.codes import (
    ABSTENTION_REASONS,
    ABSTENTION_RULE_ID,
    BASELINE_RECOVERY_CODES,
    CODE_PREFIX,
    CODE_TO_AVAILABILITY,
    CODE_VALUES,
    CLASSIFIER_RULE_IDS,
    EFFECT_CLAIMS,
    EFFECT_STATEMENTS,
    ERROR_CODES,
    HZ_UNCLASSIFIED,
    PROVENANCE_VOCABULARY,
    RECOVERY_CODES,
    REPAIRABILITY_VOCABULARY,
    SHAPE_RULE_ID,
    Classification,
    CodeDefinition,
    EvidenceItem,
    Rule,
    SignalKind,
    classify,
    make_evidence,
    normalize_band,
    registry_integrity_report,
    safe_template_token,
)
from li.errors.collector import (
    COLLECTOR_SCHEMA_VERSION,
    RECORD_TYPE_FIELD,
    RECORD_TYPE_OBSERVATION,
    RECORD_TYPE_OCCURRENCE,
    CorrelationRecord,
    CollectorError,
    DuplicateOccurrenceError,
    ErrorOccurrenceLog,
    LogAudit,
    OccurrenceDraft,
    OccurrenceRecord,
    new_occurrence_id,
    raw_ref_for,
)
from li.errors.explain import (
    ERROR_SCHEMA_VERSION,
    MACHINE_FIELDS,
    PUBLIC_FIELDS,
    VIOLATION_CODES,
    Explanation,
    ExplanationInvariantError,
    # ``explain_error`` rather than ``explain``: binding the function to that name here
    # would shadow the ``li.errors.explain`` submodule attribute and hand a caller a
    # callable where the module lives.
    explain as explain_error,
    public_shape_report,
)
from li.errors.redaction import (
    DEFAULT_MAX_CHARS,
    REDACTION_PLACEHOLDER,
    REDACTION_RULES,
    RULE_NAMES,
    RedactionError,
    RedactedText,
    RedactionPolicy,
    redact_text,
    redact_value,
)

__all__ = [
    # codes
    "ABSTENTION_REASONS",
    "ABSTENTION_RULE_ID",
    "BASELINE_RECOVERY_CODES",
    "CODE_PREFIX",
    "CODE_TO_AVAILABILITY",
    "CODE_VALUES",
    "CLASSIFIER_RULE_IDS",
    "Classification",
    "CodeDefinition",
    "EFFECT_CLAIMS",
    "EFFECT_STATEMENTS",
    "ERROR_CODES",
    "EvidenceItem",
    "HZ_UNCLASSIFIED",
    "PROVENANCE_VOCABULARY",
    "RECOVERY_CODES",
    "REPAIRABILITY_VOCABULARY",
    "Rule",
    "SHAPE_RULE_ID",
    "SignalKind",
    "classify",
    "make_evidence",
    "normalize_band",
    "registry_integrity_report",
    "safe_template_token",
    # collector
    "COLLECTOR_SCHEMA_VERSION",
    "CorrelationRecord",
    "CollectorError",
    "DuplicateOccurrenceError",
    "ErrorOccurrenceLog",
    "LogAudit",
    "OccurrenceDraft",
    "OccurrenceRecord",
    "RECORD_TYPE_FIELD",
    "RECORD_TYPE_OBSERVATION",
    "RECORD_TYPE_OCCURRENCE",
    "new_occurrence_id",
    "raw_ref_for",
    # redaction
    "DEFAULT_MAX_CHARS",
    "REDACTION_PLACEHOLDER",
    "REDACTION_RULES",
    "RULE_NAMES",
    "RedactedText",
    "RedactionError",
    "RedactionPolicy",
    "redact_text",
    "redact_value",
    # explanation
    "ERROR_SCHEMA_VERSION",
    "Explanation",
    "ExplanationInvariantError",
    "MACHINE_FIELDS",
    "PUBLIC_FIELDS",
    "VIOLATION_CODES",
    "explain_error",
    "public_shape_report",
    # the pipeline
    "ErrorReport",
    "report",
]


@dataclass(frozen=True)
class ErrorReport:
    """One occurrence, stored and explained: the whole HZ-063 pipeline in one object.

    The three views are deliberately different shapes for different readers, and the raw
    text is in none of them -- only its digest and its reference.
    """

    record: OccurrenceRecord
    classification: Classification
    explanation: Explanation

    def to_public_dict(self) -> dict[str, object]:
        return {
            "occurrence": self.record.to_public_dict(),
            "error": self.explanation.to_public_dict(),
        }

    def to_machine_dict(self) -> dict[str, object]:
        return self.explanation.to_machine_dict()


def report(
    log: ErrorOccurrenceLog,
    *,
    component: str,
    operation: str,
    target_ref: str,
    raw_detail: str = "",
    allowed_recovery_codes: Iterable[str] | None = None,
    status_code: str | None = None,
    exit_code: int | None = None,
    error_code: str | None = None,
    observation_refs: tuple[str, ...] = (),
    task_id: str | None = None,
    signals: Mapping[str, object] | None = None,
    occurrence_id: str = "",
    recorded_at: str = "",
    likely_cause: str | None = None,
) -> ErrorReport:
    """Record, then classify, then explain -- in that order, with no step skipped.

    The redaction stage is not a step here: :class:`~li.errors.collector.OccurrenceDraft`
    runs it while projecting the raw input, so by the time an explanation exists the copy
    it could have drawn from is already redacted and bounded.
    """
    record = log.record(
        component=component,
        operation=operation,
        target_ref=target_ref,
        raw_detail=raw_detail,
        status_code=status_code,
        exit_code=exit_code,
        error_code=error_code,
        observation_refs=tuple(observation_refs),
        task_id=task_id,
        signals=dict(signals or {}),
        occurrence_id=occurrence_id,
        recorded_at=recorded_at,
    )
    explanation = explain_error(
        record,
        allowed_recovery_codes=allowed_recovery_codes,
        likely_cause=likely_cause,
    )
    return ErrorReport(
        record=record, classification=classify(record), explanation=explanation
    )
