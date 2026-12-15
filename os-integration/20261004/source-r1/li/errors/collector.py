"""Append-only occurrence log — HZ-063, ARCHITECTURE.md §9.

§9 separates the two halves of error intelligence: "Error collection and explanation
are separate.  The collector records immutable raw error/log references, timestamp,
component, operation, target identity, stable status or exit code and correlated
observations."  This module is the collector; :mod:`li.errors.explain` is the explainer
and cannot reach back into it.

Immutability is structural, not customary:

* :class:`OccurrenceRecord` is frozen and every stored string has an explicit bound;
* the full raw text is accepted only on :class:`OccurrenceDraft`, which *projects* it
  (digest over every byte, plus a redacted and bounded excerpt) and then builds the
  record.  No field of a stored record can hold an unredacted or unbounded string, and
  there is no path from a stored record back to the raw text except ``raw_ref``;
* the file is opened in append mode only, and :class:`ErrorOccurrenceLog` exposes
  exactly one mutator per line — ``append`` and ``correlate``.  There is no update,
  delete, rewrite, truncate or clear method, so "no API may rewrite a stored record"
  holds because there is nothing to call;
* a second append of a known ``occurrence_id`` raises :class:`DuplicateOccurrenceError`
  and writes nothing: a retried error becomes a new occurrence, never an edited one;
* ``record_digest`` is recomputed inside ``__post_init__`` and a caller-supplied value
  is discarded, so a forged digest cannot exist on a live record; on read,
  :meth:`OccurrenceRecord.from_payload` compares the stored digest with the recomputed
  one and raises :class:`LogIntegrityError` if a field was edited after the fact.

Storage is JSONL with a ``record_type`` discriminator, so correlation lines can share
the log without pretending to be occurrences.

Scope note: this log is not a second task ledger.  ``li/work_store.py`` remains the only
durable task store (see the HZ-004 map); an occurrence is error evidence, cross-linked
by ``task_id``, never a queue entry.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Iterable, Iterator, Mapping

from li.hz.values import canonical_digest, canonical_json, parse_iso8601_utc, stable_id

from li.errors.codes import Classification, classify
from li.errors.redaction import (
    DEFAULT_MAX_CHARS,
    RedactionPolicy,
    redact_text,
)

COLLECTOR_SCHEMA_VERSION = 1

RECORD_TYPE_OCCURRENCE = "hz.error.occurrence"
RECORD_TYPE_OBSERVATION = "hz.error.correlation"
RECORD_TYPE_FIELD = "record_type"

OCCURRENCE_ID_MAX_CHARS = 128
COMPONENT_MAX_CHARS = 64
OPERATION_MAX_CHARS = 64
STATUS_MAX_CHARS = 64
TARGET_MAX_CHARS = 256
REF_MAX_CHARS = 128
SIGNAL_KEY_MAX_CHARS = 32
SIGNAL_VALUE_MAX_CHARS = 256
#: The stored copy of the raw text is bounded here; the digest covers everything.
STORED_RAW_MAX_CHARS = DEFAULT_MAX_CHARS
#: How much raw text a draft may be handed at the boundary.
INTAKE_RAW_MAX_CHARS = STORED_RAW_MAX_CHARS * 8
OBSERVATION_NOTE_MAX_CHARS = 1200

MAX_SIGNAL_KEYS = 16
MAX_OBSERVATION_REFS = 16

LOG_FILE_NAME = "occurrences.jsonl"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-/]{0,127}$")
_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._\-]{0,63}$")
_STATUS_RE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9._\-]{0,63}|-?\d{1,7})$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class CollectorError(ValueError):
    """A record that cannot be stored safely."""


class DuplicateOccurrenceError(CollectorError):
    """The ``occurrence_id`` is already stored; a raw record cannot be rewritten."""


class LogIntegrityError(CollectorError):
    """A stored line no longer matches the digest it was written with."""


def new_occurrence_id(*parts: object) -> str:
    """Content-derived occurrence id: a replay is reproducible, yet still unique."""
    return stable_id("err", *parts)


def raw_ref_for(occurrence_id: object) -> str:
    """The opaque pointer under which the immutable raw bytes live."""
    token = str(occurrence_id).strip()
    if not _ID_RE.match(token):
        raise CollectorError("occurrence_id is not an identifier")
    return f"evidence/error/raw/{token}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _sha256_bytes(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _bounded_str(value: object, *, limit: int, name: str) -> str:
    if not isinstance(value, str):
        raise CollectorError(f"{name} must be str")
    token = value.strip()
    if not token:
        raise CollectorError(f"{name} is required")
    if len(token) > limit:
        raise CollectorError(f"{name} exceeds its {limit} character bound")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in token):
        raise CollectorError(f"{name} must not contain control characters")
    return token


def _bounded_ref(value: object, *, name: str) -> str:
    token = _bounded_str(value, limit=REF_MAX_CHARS, name=name)
    # An opaque pointer, never a filesystem path or an embedded identity.
    if "\\" in token or re.match(r"^[A-Za-z]:", token) or "@" in token:
        raise CollectorError(f"{name} must be an opaque reference, not a path or identity")
    if not _REF_RE.match(token):
        raise CollectorError(f"{name} must be an opaque reference")
    return token


def _normalize_signals(signals: object) -> Mapping[str, object]:
    if signals is None or signals == {}:
        return MappingProxyType({})
    if not isinstance(signals, Mapping):
        raise CollectorError("signals must be a mapping")
    if len(signals) > MAX_SIGNAL_KEYS:
        raise CollectorError(f"signals is capped at {MAX_SIGNAL_KEYS} keys")
    normalized: dict[str, object] = {}
    for key, value in signals.items():
        if not isinstance(key, str) or not key.strip() or len(key) > SIGNAL_KEY_MAX_CHARS:
            raise CollectorError("signal keys must be short non-empty strings")
        if isinstance(value, bool):
            scalar: object = int(value)
        elif isinstance(value, int):
            scalar = value
        elif isinstance(value, str):
            if len(value) > SIGNAL_VALUE_MAX_CHARS:
                raise CollectorError("signal values are bounded")
            scalar = redact_text(value).text
        else:
            raise CollectorError("signal values must be str, int or bool")
        normalized[_bounded_str(key, limit=SIGNAL_KEY_MAX_CHARS, name="signal key")] = scalar
    return MappingProxyType(normalized)


@dataclass(frozen=True)
class OccurrenceRecord:
    """One immutable error occurrence: §9's collector row.

    The raw failure is *bound* rather than copied — ``raw_digest`` covers every byte of
    the original input, while ``raw_excerpt`` is a redacted, bounded projection of it.
    That is how "raw error is immutable" and "a bounded redacted copy" hold at once.
    """

    schema_version: int = COLLECTOR_SCHEMA_VERSION
    occurrence_id: str = ""
    recorded_at: str = ""
    component: str = ""
    operation: str = ""
    target_ref: str = ""
    status_code: str | None = None
    exit_code: int | None = None
    error_code: str | None = None
    observation_refs: tuple[str, ...] = ()
    task_id: str | None = None
    signals: Mapping[str, object] = field(default_factory=dict)
    raw_ref: str = ""
    raw_digest: str = ""
    raw_excerpt: str = ""
    raw_truncated: bool = False
    redaction_count: int = 0
    record_digest: str = ""

    def __post_init__(self) -> None:
        if self.schema_version != COLLECTOR_SCHEMA_VERSION:
            raise CollectorError(f"schema_version must be {COLLECTOR_SCHEMA_VERSION}")

        occurrence_id = _bounded_ref(self.occurrence_id, name="occurrence_id")
        if not _ID_RE.match(occurrence_id):
            raise CollectorError("occurrence_id is not an identifier")
        object.__setattr__(self, "occurrence_id", occurrence_id)

        for name, limit in (("component", COMPONENT_MAX_CHARS), ("operation", OPERATION_MAX_CHARS)):
            token = _bounded_str(getattr(self, name), limit=limit, name=name)
            if not _IDENT_RE.match(token):
                raise CollectorError(f"{name} must be identifier-shaped")
            object.__setattr__(self, name, token)

        if not isinstance(self.recorded_at, str) or not self.recorded_at.strip():
            raise CollectorError("recorded_at is required")
        try:
            parse_iso8601_utc(self.recorded_at)
        except Exception as exc:  # noqa: BLE001 - an unparsable stamp is an unusable row
            raise CollectorError(f"recorded_at is not ISO-8601: {exc}") from exc

        if not isinstance(self.target_ref, str) or not self.target_ref.strip():
            raise CollectorError("target_ref is required")
        if len(self.target_ref) > TARGET_MAX_CHARS:
            raise CollectorError(f"target_ref exceeds its {TARGET_MAX_CHARS} character bound")
        # Target identity is stored redacted: a path under a user profile is exactly the
        # shape that must not sit in a copyable log line.
        object.__setattr__(
            self, "target_ref", redact_text(self.target_ref, max_chars=TARGET_MAX_CHARS).text
        )

        for name in ("status_code", "error_code"):
            value = getattr(self, name)
            if value is None:
                continue
            token = _bounded_str(value, limit=STATUS_MAX_CHARS, name=name)
            if not _STATUS_RE.match(token):
                raise CollectorError(f"{name} must be a stable status token or numeric status")
            object.__setattr__(self, name, token)
        if self.status_code is None and self.exit_code is None and self.error_code is None:
            raise CollectorError("an occurrence must carry a stable status or exit code (§9)")

        if self.exit_code is not None:
            if isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int):
                raise CollectorError("exit_code must be int or None")
            if not -1024 <= self.exit_code <= 1024:
                raise CollectorError("exit_code is outside the representable range")

        refs = tuple(self.observation_refs)
        if len(refs) > MAX_OBSERVATION_REFS:
            raise CollectorError(f"observation_refs is capped at {MAX_OBSERVATION_REFS}")
        object.__setattr__(
            self,
            "observation_refs",
            tuple(_bounded_ref(ref, name="observation_ref") for ref in refs),
        )
        if self.task_id is not None:
            object.__setattr__(self, "task_id", _bounded_ref(self.task_id, name="task_id"))

        object.__setattr__(self, "signals", _normalize_signals(self.signals))

        if not isinstance(self.raw_digest, str) or not _DIGEST_RE.match(self.raw_digest):
            raise CollectorError("raw_digest must be sha256:<64 hex>")
        excerpt = self.raw_excerpt if isinstance(self.raw_excerpt, str) else ""
        if len(excerpt) > STORED_RAW_MAX_CHARS:
            raise CollectorError("raw_excerpt exceeds its bound")
        # Stored copy must already be the redacted projection: re-running redaction and
        # getting a different answer means someone wrote a raw or edited value in.
        if excerpt != redact_text(excerpt, max_chars=STORED_RAW_MAX_CHARS).text:
            raise CollectorError("raw_excerpt must already be redacted and bounded")
        object.__setattr__(self, "raw_excerpt", excerpt)
        if type(self.raw_truncated) is not bool:
            raise CollectorError("raw_truncated must be bool")
        if isinstance(self.redaction_count, bool) or not isinstance(self.redaction_count, int):
            raise CollectorError("redaction_count must be int")
        if self.redaction_count < 0:
            raise CollectorError("redaction_count must not be negative")

        raw_ref = self.raw_ref
        if raw_ref in (None, ""):
            object.__setattr__(self, "raw_ref", raw_ref_for(occurrence_id))
        else:
            resolved = _bounded_ref(raw_ref, name="raw_ref")
            if resolved != raw_ref_for(occurrence_id):
                raise CollectorError("raw_ref must be derived from occurrence_id")
            object.__setattr__(self, "raw_ref", resolved)

        object.__setattr__(self, "record_digest", canonical_digest(self._digest_payload()))

    # --- projections -----------------------------------------------------------
    def _digest_payload(self) -> dict[str, object]:
        payload = self.to_public_dict()
        payload.pop("record_digest", None)
        return payload

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "occurrence_id": self.occurrence_id,
            "recorded_at": self.recorded_at,
            "component": self.component,
            "operation": self.operation,
            "target_ref": self.target_ref,
            "status_code": self.status_code,
            "exit_code": self.exit_code,
            "error_code": self.error_code,
            "observation_refs": list(self.observation_refs),
            "task_id": self.task_id,
            "signals": dict(self.signals),
            "raw_ref": self.raw_ref,
            "raw_digest": self.raw_digest,
            "raw_excerpt": self.raw_excerpt,
            "raw_truncated": self.raw_truncated,
            "redaction_count": self.redaction_count,
            "record_digest": self.record_digest,
        }

    def as_json_line(self) -> str:
        payload = self.to_public_dict()
        payload[RECORD_TYPE_FIELD] = RECORD_TYPE_OCCURRENCE
        return canonical_json(payload)

    @property
    def typed_signals(self) -> Mapping[str, object]:
        """The bounded signals the classifier is allowed to read."""
        return self.signals

    def classification(self) -> Classification:
        """Convenience view — the explanation stage normally does the classifying."""
        return classify(self)

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> "OccurrenceRecord":
        """Rebuild a stored occurrence, refusing one that no longer matches itself."""
        if not isinstance(payload, Mapping):
            raise CollectorError("payload must be a mapping")
        if payload.get(RECORD_TYPE_FIELD) != RECORD_TYPE_OCCURRENCE:
            raise CollectorError(f"not an occurrence record: {payload.get(RECORD_TYPE_FIELD)!r}")
        names = {f.name for f in dataclasses.fields(cls)}
        unknown = set(payload) - names - {RECORD_TYPE_FIELD}
        if unknown:
            raise CollectorError(f"occurrence carries unknown fields: {sorted(unknown)}")
        stored = payload.get("record_digest")
        kwargs = {key: value for key, value in payload.items() if key in names}
        kwargs.pop("record_digest", None)
        rebuilt = cls(**kwargs)  # type: ignore[arg-type]
        if stored != rebuilt.record_digest:
            raise LogIntegrityError(
                f"{rebuilt.occurrence_id}: the stored record_digest does not match its content"
            )
        return rebuilt


@dataclass(frozen=True)
class OccurrenceDraft:
    """What a caller supplies.  ``raw_detail`` is consumed here and never stored."""

    component: str
    operation: str
    target_ref: str
    raw_detail: str = ""
    status_code: str | None = None
    exit_code: int | None = None
    error_code: str | None = None
    observation_refs: tuple[str, ...] = ()
    task_id: str | None = None
    signals: Mapping[str, object] = field(default_factory=dict)
    occurrence_id: str = ""
    recorded_at: str = ""
    policy: RedactionPolicy | None = None

    def __post_init__(self) -> None:
        _bounded_str(self.component, limit=COMPONENT_MAX_CHARS, name="component")
        _bounded_str(self.operation, limit=OPERATION_MAX_CHARS, name="operation")
        if self.occurrence_id:
            _bounded_ref(self.occurrence_id, name="occurrence_id")
        if self.recorded_at:
            try:
                parse_iso8601_utc(self.recorded_at)
            except Exception as exc:  # noqa: BLE001
                raise CollectorError(f"recorded_at is not ISO-8601: {exc}") from exc
        if self.raw_detail is None or not isinstance(self.raw_detail, str):
            raise CollectorError("raw_detail must be str ('' when there is none)")
        if len(self.raw_detail) > INTAKE_RAW_MAX_CHARS:
            raise CollectorError("raw_detail is too large; store a reference instead")
        if self.policy is not None and not isinstance(self.policy, RedactionPolicy):
            raise CollectorError("policy must be a RedactionPolicy or None")

    def to_record(self) -> OccurrenceRecord:
        """Bind the raw bytes, project a bounded redacted copy, build the record."""
        occurrence_id = self.occurrence_id or new_occurrence_id(
            self.component,
            self.operation,
            self.target_ref,
            self.raw_detail,
            self.status_code,
            self.exit_code,
        )
        digest = _sha256_bytes(self.raw_detail.encode("utf-8"))
        truncated = len(self.raw_detail) > STORED_RAW_MAX_CHARS
        projection = redact_text(
            self.raw_detail[:STORED_RAW_MAX_CHARS],
            policy=self.policy,
            max_chars=STORED_RAW_MAX_CHARS,
        )
        return OccurrenceRecord(
            occurrence_id=occurrence_id,
            recorded_at=self.recorded_at or _utc_now(),
            component=self.component,
            operation=self.operation,
            target_ref=self.target_ref,
            status_code=self.status_code,
            exit_code=self.exit_code,
            error_code=self.error_code,
            observation_refs=tuple(self.observation_refs),
            task_id=self.task_id,
            signals=dict(self.signals),
            raw_ref=raw_ref_for(occurrence_id),
            raw_digest=digest,
            raw_excerpt=projection.text,
            raw_truncated=truncated,
            redaction_count=projection.secret_count,
        )


@dataclass(frozen=True)
class CorrelationRecord:
    """Observation refs appended *after* an occurrence — never an edit to it."""

    schema_version: int = COLLECTOR_SCHEMA_VERSION
    occurrence_id: str = ""
    observation_refs: tuple[str, ...] = ()
    note: str = ""
    recorded_at: str = ""

    def __post_init__(self) -> None:
        if self.schema_version != COLLECTOR_SCHEMA_VERSION:
            raise CollectorError(f"schema_version must be {COLLECTOR_SCHEMA_VERSION}")
        object.__setattr__(
            self, "occurrence_id", _bounded_ref(self.occurrence_id, name="occurrence_id")
        )
        refs = tuple(self.observation_refs)
        if not refs or len(refs) > MAX_OBSERVATION_REFS:
            raise CollectorError(f"observation_refs must be 1..{MAX_OBSERVATION_REFS}")
        object.__setattr__(
            self,
            "observation_refs",
            tuple(_bounded_ref(ref, name="observation_ref") for ref in refs),
        )
        bounded = redact_text(self.note, max_chars=OBSERVATION_NOTE_MAX_CHARS)
        object.__setattr__(self, "note", bounded.text)
        if not isinstance(self.recorded_at, str) or not self.recorded_at.strip():
            object.__setattr__(self, "recorded_at", _utc_now())
        else:
            try:
                parse_iso8601_utc(self.recorded_at)
            except Exception as exc:  # noqa: BLE001
                raise CollectorError(f"recorded_at is not ISO-8601: {exc}") from exc

    def to_public_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "occurrence_id": self.occurrence_id,
            "observation_refs": list(self.observation_refs),
            "note": self.note,
            "recorded_at": self.recorded_at,
            RECORD_TYPE_FIELD: RECORD_TYPE_OBSERVATION,
        }

    def as_json_line(self) -> str:
        return canonical_json(self.to_public_dict())

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> "CorrelationRecord":
        if not isinstance(payload, Mapping):
            raise CollectorError("payload must be a mapping")
        names = {f.name for f in dataclasses.fields(cls)}
        kwargs = {key: value for key, value in payload.items() if key in names}
        return cls(**kwargs)  # type: ignore[arg-type]


@dataclass(frozen=True)
class LogAudit:
    """The result of re-reading the log against its own digests."""

    lines: int = 0
    occurrences: int = 0
    correlations: int = 0
    unknown_record_types: int = 0
    digest_mismatches: tuple[str, ...] = ()
    duplicate_occurrence_ids: tuple[str, ...] = ()
    total_redactions: int = 0
    max_stored_field_chars: int = 0

    @property
    def ok(self) -> bool:
        return not (
            self.digest_mismatches
            or self.duplicate_occurrence_ids
            or self.unknown_record_types
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "lines": self.lines,
            "occurrences": self.occurrences,
            "correlations": self.correlations,
            "unknown_record_types": self.unknown_record_types,
            "digest_mismatches": list(self.digest_mismatches),
            "duplicate_occurrence_ids": list(self.duplicate_occurrence_ids),
            "total_redactions": self.total_redactions,
            "max_stored_field_chars": self.max_stored_field_chars,
            "ok": self.ok,
        }


class ErrorOccurrenceLog:
    """Append-only JSONL occurrence log.

    Public mutators: :meth:`append`, :meth:`record`, :meth:`correlate` — each writes one
    new line.  Everything else reads.
    """

    VERSION = "hz-error-collector/v1"

    def __init__(self, root: Path | str, *, policy: RedactionPolicy | None = None) -> None:
        candidate = root if isinstance(root, Path) else Path(str(root))
        if not candidate.is_absolute():
            raise CollectorError("the log root must be an absolute path")
        resolved = candidate.resolve()
        if not resolved.is_dir():
            raise CollectorError("the log root must be an existing directory")
        self._root = resolved
        self._path = resolved / LOG_FILE_NAME
        self._policy = policy or RedactionPolicy(name="collector")
        self._seen: dict[str, str] = {}
        self._load_existing()

    # --- read-only surface -----------------------------------------------------
    @property
    def path(self) -> Path:
        return self._path

    @property
    def root(self) -> Path:
        return self._root

    @property
    def policy(self) -> RedactionPolicy:
        return self._policy

    def __len__(self) -> int:
        return len(self._seen)

    def occurrence_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._seen))

    def get(self, occurrence_id: str) -> OccurrenceRecord | None:
        target = str(occurrence_id).strip()
        for record in self.read():
            if record.occurrence_id == target:
                return record
        return None

    def read(self) -> Iterator[OccurrenceRecord]:
        """Yield every stored occurrence, re-validating each line as it is read."""
        if not self._path.exists():
            return
        with self._path.open("r", encoding="utf-8", newline="") as handle:
            for line in handle:
                stripped = line.rstrip("\n")
                if not stripped.strip():
                    continue
                payload = json.loads(stripped)
                if payload.get(RECORD_TYPE_FIELD) == RECORD_TYPE_OCCURRENCE:
                    yield OccurrenceRecord.from_payload(payload)

    def read_correlations(self, occurrence_id: str) -> tuple[tuple[str, ...], ...]:
        """Correlation ref-sets recorded for an occurrence, in write order."""
        target = str(occurrence_id).strip()
        found: list[tuple[str, ...]] = []
        if not self._path.exists():
            return ()
        with self._path.open("r", encoding="utf-8", newline="") as handle:
            for line in handle:
                stripped = line.rstrip("\n")
                if not stripped.strip():
                    continue
                payload = json.loads(stripped)
                if payload.get(RECORD_TYPE_FIELD) != RECORD_TYPE_OBSERVATION:
                    continue
                if payload.get("occurrence_id") != target:
                    continue
                refs = payload.get("observation_refs")
                if isinstance(refs, list):
                    found.append(tuple(str(ref) for ref in refs))
        return tuple(found)

    # --- the mutators: append one line, never change one ----------------------
    def append(self, record: OccurrenceRecord | OccurrenceDraft) -> OccurrenceRecord:
        """Store one occurrence.  A replayed id raises and nothing is written."""
        if isinstance(record, OccurrenceDraft):
            record = record.to_record()
        if not isinstance(record, OccurrenceRecord):
            raise CollectorError("append accepts an OccurrenceRecord or an OccurrenceDraft")
        if record.occurrence_id in self._seen:
            raise DuplicateOccurrenceError(
                f"occurrence {record.occurrence_id} is already stored: raw records are "
                "immutable and cannot be rewritten"
            )
        if record.record_digest != canonical_digest(record._digest_payload()):
            raise CollectorError("record_digest does not match the record content")
        line = record.as_json_line()
        with self._path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
        self._seen[record.occurrence_id] = record.record_digest
        return record

    def record(
        self,
        *,
        component: str,
        operation: str,
        target_ref: str,
        raw_detail: str = "",
        **kwargs: object,
    ) -> OccurrenceRecord:
        """Draft and append in one step."""
        draft = OccurrenceDraft(
            component=component,
            operation=operation,
            target_ref=target_ref,
            raw_detail=raw_detail,
            policy=kwargs.pop("policy", self._policy) or self._policy,  # type: ignore[arg-type]
            **kwargs,  # type: ignore[arg-type]
        )
        return self.append(draft.to_record())

    def correlate(
        self,
        occurrence_id: str,
        observation_refs: Iterable[str],
        *,
        note: str = "",
    ) -> CorrelationRecord:
        """Append correlated observations for a stored occurrence as a new line."""
        target = _bounded_ref(occurrence_id, name="occurrence_id")
        if target not in self._seen:
            raise CollectorError(f"cannot correlate an unknown occurrence: {target}")
        marker = CorrelationRecord(
            occurrence_id=target,
            observation_refs=tuple(observation_refs),
            note=note,
        )
        with self._path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(marker.as_json_line() + "\n")
            handle.flush()
        return marker

    # --- integrity -------------------------------------------------------------
    def verify(self) -> LogAudit:
        """Re-read the whole log and check every line against its own digest."""
        lines = 0
        occurrences = 0
        correlations = 0
        unknown = 0
        digest_bad: list[str] = []
        duplicate: list[str] = []
        redactions = 0
        widest = 0
        seen: set[str] = set()
        if self._path.exists():
            with self._path.open("r", encoding="utf-8", newline="") as handle:
                for raw_line in handle:
                    stripped = raw_line.rstrip("\n")
                    if not stripped.strip():
                        continue
                    lines += 1
                    payload = json.loads(stripped)
                    record_type = payload.get(RECORD_TYPE_FIELD)
                    if record_type == RECORD_TYPE_OCCURRENCE:
                        occurrences += 1
                        occurrence_id = str(payload.get("occurrence_id") or "<missing>")
                        if occurrence_id in seen:
                            duplicate.append(occurrence_id)
                        seen.add(occurrence_id)
                        stored = str(payload.get("record_digest") or "")
                        try:
                            rebuilt = OccurrenceRecord.from_payload(payload)
                        except (CollectorError, ValueError, TypeError) as exc:
                            digest_bad.append(f"{occurrence_id}: {exc}")
                            continue
                        if rebuilt.record_digest != stored:
                            digest_bad.append(occurrence_id)
                        redactions += int(rebuilt.redaction_count)
                        widest = max(widest, _widest_string(rebuilt))
                    elif record_type == RECORD_TYPE_OBSERVATION:
                        correlations += 1
                    else:
                        unknown += 1
        return LogAudit(
            lines=lines,
            occurrences=occurrences,
            correlations=correlations,
            unknown_record_types=unknown,
            digest_mismatches=tuple(digest_bad),
            duplicate_occurrence_ids=tuple(duplicate),
            total_redactions=redactions,
            max_stored_field_chars=widest,
        )

    def _load_existing(self) -> None:
        for record in self.read():
            if record.occurrence_id in self._seen:
                raise LogIntegrityError(
                    f"the log already contains {record.occurrence_id} twice; refusing to "
                    "open a log whose raw records are not unique"
                )
            self._seen[record.occurrence_id] = record.record_digest


def _widest_string(record: OccurrenceRecord) -> int:
    sizes = [
        len(record.occurrence_id),
        len(record.component),
        len(record.operation),
        len(record.target_ref),
        len(record.raw_ref),
        len(record.raw_excerpt),
        len(record.raw_digest),
        len(record.recorded_at),
    ]
    for optional in (record.status_code, record.error_code, record.task_id):
        if isinstance(optional, str):
            sizes.append(len(optional))
    sizes.extend(len(ref) for ref in record.observation_refs)
    return max(sizes) if sizes else 0
