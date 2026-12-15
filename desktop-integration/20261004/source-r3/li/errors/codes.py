"""The closed registry of stable ``HZ_*`` error codes and the total classifier — HZ-063.

ARCHITECTURE.md §9: "A deterministic stage assigns a stable Herizon error code"; the
head table names that stage *Error classifier* with the boundary "Map observations to
stable error families / Raw error is immutable".  This module is that deterministic
stage.  It consumes **typed signals** — an exit code, an ``errno``, a status token
another component emitted, a :class:`~li.hz.availability.CapabilityFault` code — and
never interprets prose.

Two rules shape everything below:

1. **The registry is closed.**  ``error_code`` values are minted only here, in
   :data:`ERROR_CODES`.  A caller cannot add a code at runtime, and the public copy
   (``title`` / ``what_happened`` / ``impact`` / ``repairability`` / ``effect``) is
   *derived from the code* rather than supplied — which is what lets
   :mod:`li.errors.explain` promise that no raw text reaches a head.
2. **The classifier is total.**  :func:`classify` accepts *any* object and always
   returns a :class:`Classification`.  When nothing matches — including contradictory
   signals or unparseable input — it returns ``HZ_UNCLASSIFIED`` with
   ``INSUFFICIENT_EVIDENCE``.  It never guesses a family and never raises.  §13 #5:
   unknown causes stay unknown.

Availability is projected onto :mod:`li.hz.availability` unchanged: each code names
exactly one :class:`~li.hz.availability.AvailabilityState`, so an error copy can never
render a state the broker would have called a success.  Confidence uses
:mod:`li.hz.envelope`'s :class:`~li.hz.envelope.ConfidenceBand` ladder, never a
parallel one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from li.hz.availability import AVAILABILITY_STATES, AvailabilityState
from li.hz.envelope import CONFIDENCE_BANDS, ConfidenceBand, EvidenceRef
from li.errors.redaction import REDACTION_PLACEHOLDER

#: The public vocabulary may never widen outside this module.
CODE_PREFIX = "HZ_"

#: The abstention code.  Every input the classifier cannot place ends up here.
HZ_UNCLASSIFIED = "HZ_UNCLASSIFIED"

#: The synthetic rule id carried by an abstention (no registry rule matched).
ABSTENTION_RULE_ID = "HZERR_ABSTAIN_NO_RULE"

#: The synthetic rule id carried by a match on a machine token inside the already
#: redacted excerpt.  It is not in the registry table because it credits no rule.
SHAPE_RULE_ID = "HZERR_RAW_SHAPE_MATCH"

#: Why the classifier abstained.  Machine-visible, so an abstention is never silent.
ABSTENTION_REASONS: frozenset[str] = frozenset(
    {
        "no_signal",
        "conflicting_rules",
        "unknown_fault_code",
        "internal_fault",
    }
)

_REPAIRABILITY_VOCABULARY: tuple[str, ...] = (
    "auto_recoverable",
    "operator_action_required",
    "review_required",
    "not_repairable",
)

_PROVENANCE_VOCABULARY: tuple[str, ...] = ("confirmed", "inferred", "hypothesis")

#: §9's "what changed or did not change", as a closed vocabulary.  There is no token
#: that means "the work completed", so an error copy cannot assert a success even by
#: accident.
EFFECT_STATEMENTS: Mapping[str, str] = MappingProxyType(
    {
        "nothing_changed": "Nothing was changed.",
        "nothing_attempted": "Nothing was attempted.",
        "possibly_changed": "Part or all of the work may already have happened.",
        "unknown": "Whether anything changed is not known.",
    }
)

EFFECT_CLAIMS: frozenset[str] = frozenset(EFFECT_STATEMENTS)

REPAIRABILITY_VOCABULARY: frozenset[str] = frozenset(_REPAIRABILITY_VOCABULARY)
PROVENANCE_VOCABULARY: frozenset[str] = frozenset(_PROVENANCE_VOCABULARY)

_HZ_CODE_RE = re.compile(r"^HZ_[A-Z][A-Z0-9_]{1,63}$")
_SLOT_RE = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_IDENT_RE = re.compile(r"^[a-z][a-z0-9._\-]{0,63}$")
#: ``/``, ``\\``, ``:``, ``@``, ``<``, ``>`` and every control character are outside
#: this class, which is why a template slot cannot carry a path, a URL, an e-mail or a
#: redaction placeholder.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+\-]{0,63}$")


class ErrorCodeRegistryError(ValueError):
    """Raised for a registry entry that would break the contract."""


def normalize_band(value: object, *, field_name: str = "confidence") -> ConfidenceBand:
    """Accept the enum or its exact ``value`` string; refuse everything else.

    The ladder is owned by :mod:`li.hz.envelope` and is never redefined here.
    """
    if isinstance(value, ConfidenceBand):
        return value
    if isinstance(value, str):
        token = value.strip().upper()
        if token in CONFIDENCE_BANDS:
            return ConfidenceBand(token)
        raise ValueError(f"{field_name} must be one of {CONFIDENCE_BANDS}, got {value!r}")
    raise ValueError(f"{field_name} must be a ConfidenceBand or one of its values")


def _normalize_state(value: object) -> AvailabilityState:
    if isinstance(value, AvailabilityState):
        return value
    if isinstance(value, str) and value.strip().upper() in AVAILABILITY_STATES:
        return AvailabilityState(value.strip().upper())
    raise ErrorCodeRegistryError(f"availability state not in the ladder: {value!r}")


#: The recovery capabilities an explanation may propose.  Closed set: an unlisted code
#: is dropped (and reported), never silently mapped onto a near neighbour.
RECOVERY_CODES: frozenset[str] = frozenset(
    {
        "adapter.reconnect",
        "authority.grant",
        "authority.grant_privilege",
        "authority.grant_root",
        "authority.reissue",
        "audio.select_device",
        "capability.enable",
        "capability.retry_safe",
        "capability.select_route",
        "device.connect",
        "device.select_other",
        "display.select_monitor",
        "errors.expand_raw",
        "files.list_targets",
        "files.reopen_current",
        "files.review_large",
        "files.select_target",
        "index.refresh",
        "lane.retry_offline",
        "lane.select_other",
        "operator.review",
        "resources.await_capacity",
        "resources.lower_demand",
        "storage.choose_other_volume",
        "storage.free_space",
        "task.abort",
        "verifier.extend_budget",
        "verifier.recheck",
    }
)

#: Suggestions every family may offer, because the raw copy is already in the log and
#: an operator can always be asked to look.
BASELINE_RECOVERY_CODES: frozenset[str] = frozenset({"errors.expand_raw", "operator.review"})


def declared_slots(template: str) -> tuple[str, ...]:
    """The ``{slot}`` names a template interpolates."""
    return tuple(_SLOT_RE.findall(template or ""))


def safe_template_token(value: object) -> str | None:
    """The one path from a raw signal into public copy, and it is deliberately narrow.

    Returns ``None`` — meaning "use the slot default" — for anything that is not a
    short, single-token, printable scalar.  Paths, URLs, e-mail shapes, redaction
    placeholders and whitespace runs are all refused, so a template slot can never
    carry an argument, a filename or a fragment of an error message.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if -1_000_000 <= value <= 1_000_000 else None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        if abs(value) >= 1_000_000:
            return None
        return f"{value:g}"
    if not isinstance(value, str):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        # A control character anywhere -- including leading or trailing whitespace that a
        # strip would otherwise hide -- means this is not a single machine token.
        return None
    token = value.strip()
    if not token or len(token) > 64:
        return None
    if not _TOKEN_RE.match(token):
        return None
    return token


@dataclass(frozen=True)
class CodeDefinition:
    """One registry entry.

    ``title`` / ``what_happened_template`` / ``impact`` / ``repairability`` / ``effect``
    are the *public copy source*.  ``what_happened_template`` may interpolate ``{slots}``;
    a slot value only ever gets in through :func:`safe_template_token`.
    """

    code: str
    title: str
    what_happened_template: str
    impact: str
    repairability: str
    availability: AvailabilityState
    effect: str = "nothing_changed"
    owner: str = "PLATFORM"
    default_recovery_codes: frozenset[str] = field(default_factory=frozenset)
    default_confidence: ConfidenceBand = ConfidenceBand.DERIVED_FROM_INPUT
    #: ``True`` only for the abstention family, which forces INSUFFICIENT_EVIDENCE.
    abstention: bool = False
    slots: frozenset[str] = field(default_factory=frozenset)
    slot_defaults: Mapping[str, str] = field(default_factory=dict)

    _COPY_MAX_CHARS = 240

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not _HZ_CODE_RE.match(self.code):
            raise ErrorCodeRegistryError("code must be HZ_UPPER_SNAKE, e.g. HZ_TARGET_NOT_FOUND")
        if not isinstance(self.availability, AvailabilityState):
            raise ErrorCodeRegistryError("availability must be an AvailabilityState")
        if self.availability.value not in AVAILABILITY_STATES:  # pragma: no cover
            raise ErrorCodeRegistryError("availability state is outside the ladder")
        if self.repairability not in REPAIRABILITY_VOCABULARY:
            raise ErrorCodeRegistryError(
                f"repairability must be one of {sorted(REPAIRABILITY_VOCABULARY)}"
            )
        if self.effect not in EFFECT_CLAIMS:
            raise ErrorCodeRegistryError(f"effect must be one of {sorted(EFFECT_CLAIMS)}")
        if not isinstance(self.owner, str) or not self.owner.strip():
            raise ErrorCodeRegistryError("owner is required")
        if not isinstance(self.default_confidence, ConfidenceBand):
            raise ErrorCodeRegistryError("default_confidence must be a ConfidenceBand")
        if type(self.abstention) is not bool:
            raise ErrorCodeRegistryError("abstention must be bool")
        for name in ("title", "what_happened_template", "impact"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ErrorCodeRegistryError(f"{name} is required")
            if len(value) > self._COPY_MAX_CHARS:
                raise ErrorCodeRegistryError(f"{name} exceeds the copy bound")
            if "\n" in value or "\t" in value or "\r" in value:
                raise ErrorCodeRegistryError(f"{name} must be single-line")
            if REDACTION_PLACEHOLDER in value:
                raise ErrorCodeRegistryError(f"{name} may not contain the redaction placeholder")
        if not isinstance(self.default_recovery_codes, frozenset):
            raise ErrorCodeRegistryError("default_recovery_codes must be a frozenset")
        if not self.default_recovery_codes <= RECOVERY_CODES:
            raise ErrorCodeRegistryError(
                f"{self.code}: recovery codes outside the closed set: "
                f"{sorted(self.default_recovery_codes - RECOVERY_CODES)}"
            )
        if not isinstance(self.slots, frozenset):
            raise ErrorCodeRegistryError("slots must be a frozenset")
        declared = set(declared_slots(self.what_happened_template))
        if declared != set(self.slots):
            raise ErrorCodeRegistryError(
                f"{self.code}: template slots {sorted(declared)} != declared {sorted(self.slots)}"
            )
        defaults = dict(self.slot_defaults)
        if set(defaults) != declared:
            raise ErrorCodeRegistryError(f"{self.code}: every template slot needs a default")
        for slot, default in defaults.items():
            if safe_template_token(default) is None:
                raise ErrorCodeRegistryError(
                    f"{self.code}: default for slot {slot!r} is not a safe token"
                )
        if self.abstention and self.code != HZ_UNCLASSIFIED:
            raise ErrorCodeRegistryError("only HZ_UNCLASSIFIED may be an abstention code")
        if self.code == HZ_UNCLASSIFIED and not self.abstention:
            raise ErrorCodeRegistryError("HZ_UNCLASSIFIED must be marked as the abstention code")
        if self.abstention and self.default_confidence is not ConfidenceBand.INSUFFICIENT_EVIDENCE:
            raise ErrorCodeRegistryError("an abstention code must default to INSUFFICIENT_EVIDENCE")
        object.__setattr__(self, "title", self.title.strip())
        object.__setattr__(self, "impact", self.impact.strip())
        object.__setattr__(
            self, "what_happened_template", self.what_happened_template.strip()
        )
        object.__setattr__(self, "owner", self.owner.strip())
        object.__setattr__(self, "slot_defaults", MappingProxyType(defaults))

    def render_impact(self) -> str:
        """The family line plus the truthful effect statement for this code."""
        return f"{self.impact} {EFFECT_STATEMENTS[self.effect]}"

    def render_what_happened(self, facts: Mapping[str, object] | None = None) -> str:
        if not self.slots:
            return self.what_happened_template
        supplied = dict(facts or {})
        rendered = self.what_happened_template
        for slot in sorted(self.slots):
            token = safe_template_token(supplied.get(slot))
            if token is None:
                token = self.slot_defaults[slot]
            rendered = rendered.replace("{" + slot + "}", token)
        if REDACTION_MARK in rendered or len(rendered) > self._COPY_MAX_CHARS:
            return self.what_happened_template
        return rendered


REDACTION_MARK = "<redacted>"


@dataclass(frozen=True)
class EvidenceItem:
    """One typed, bounded fact in ``confirmed_evidence``.

    ``ref`` is a :class:`~li.hz.envelope.EvidenceRef`, so the item stays bound to the
    exact bytes it was read from and carries its own trust class.  The rendered
    ``statement`` is assembled from a whitelisted token; it can never contain a path, a
    URL, a slash or raw error text.
    """

    kind: str
    value: object
    unit: str = ""
    prefix: str = ""
    suffix: str = ""
    ref: EvidenceRef | None = None

    _KIND_RE = re.compile(r"^[a-z][a-z0-9_.\-]{0,31}$")
    _AFFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 ._\-]{0,31}$")
    _VALUE_RE = re.compile(r"^-?[A-Za-z0-9][A-Za-z0-9 .,%+_\-]{0,63}$")
    STATEMENT_MAX_CHARS = 96

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not self._KIND_RE.match(self.kind):
            raise ErrorCodeRegistryError("kind must be lower-case identifier-shaped")
        for name in ("unit", "prefix", "suffix"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise ErrorCodeRegistryError(f"{name} must be str")
            if value and not self._AFFIX_RE.match(value):
                raise ErrorCodeRegistryError(f"{name} must be a short word, not a phrase")
        if isinstance(self.value, bool) or not isinstance(
            self.value, (int, float, str)
        ):
            raise ErrorCodeRegistryError("value must be a number or a short token")
        if isinstance(self.value, str):
            token = self.value.strip()
            if not token or not self._VALUE_RE.match(token):
                raise ErrorCodeRegistryError(
                    "string value must be short and free of paths, URLs and separators"
                )
            object.__setattr__(self, "value", token)
        elif isinstance(self.value, float):
            if self.value != self.value or self.value in (
                float("inf"),
                float("-inf"),
            ):
                raise ErrorCodeRegistryError("value must be finite")
        if self.ref is not None and not isinstance(self.ref, EvidenceRef):
            raise ErrorCodeRegistryError("ref must be an EvidenceRef or None")

    def _value_text(self) -> str:
        if isinstance(self.value, float):
            return f"{self.value:g}"
        return str(self.value)

    @property
    def statement(self) -> str:
        parts = [
            str(piece)
            for piece in (self.prefix, self._value_text(), self.unit, self.suffix)
            if piece
        ]
        text = " ".join(parts)
        return text if len(text) <= self.STATEMENT_MAX_CHARS else text[: self.STATEMENT_MAX_CHARS]

    @property
    def authoritative(self) -> bool:
        return self.ref is not None and self.ref.authoritative

    @property
    def ref_id(self) -> str:
        return "" if self.ref is None else self.ref.ref

    @property
    def has_ref(self) -> bool:
        return self.ref is not None

    def to_machine_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "value": self._value_text(),
            "unit": self.unit,
            "statement": self.statement,
            "ref": self.ref_id,
            "source": None if self.ref is None else self.ref.source,
            "trust": None if self.ref is None else self.ref.trust,
            "digest": None if self.ref is None else self.ref.digest,
            "observed_at": None if self.ref is None else self.ref.observed_at,
        }


def signal_digest(*parts: object) -> str:
    """Bind an evidence ref to the exact signal that produced it."""
    from li.hz.values import canonical_digest

    return canonical_digest([str(part) for part in parts])


def make_evidence(
    kind: str,
    value: object,
    *,
    unit: str = "",
    prefix: str = "",
    suffix: str = "",
    ref: str = "evidence/error/signal",
    source: str = "observed",
    observed_at: str = "1970-01-01T00:00:00+00:00",
    digest: str = "",
    trust: str = "trusted",
) -> EvidenceItem:
    """Build an :class:`EvidenceItem` with a defaulted :class:`EvidenceRef`."""
    return EvidenceItem(
        kind=kind,
        value=value,
        unit=unit,
        prefix=prefix,
        suffix=suffix,
        ref=EvidenceRef(
            ref=ref,
            source=source,
            digest=digest or signal_digest(kind, value, unit, ref),
            observed_at=observed_at,
            trust=trust,
        ),
    )


# --------------------------------------------------------------------- the registry


def _defn(
    code: str,
    title: str,
    what: str,
    impact: str,
    repairability: str,
    state: AvailabilityState,
    effect: str,
    recovery: Iterable[str],
    *,
    owner: str = "PLATFORM",
    confidence: ConfidenceBand = ConfidenceBand.DERIVED_FROM_INPUT,
    abstention: bool = False,
    slots: Iterable[str] = (),
    slot_defaults: Mapping[str, str] | None = None,
) -> CodeDefinition:
    return CodeDefinition(
        code=code,
        title=title,
        what_happened_template=what,
        impact=impact,
        repairability=repairability,
        availability=_normalize_state(state),
        effect=effect,
        owner=owner,
        default_recovery_codes=frozenset(recovery),
        default_confidence=confidence,
        abstention=abstention,
        slots=frozenset(slots),
        slot_defaults=dict(slot_defaults or {}),
    )


#: The closed registry.  Each entry names the code, title, ``what_happened`` template,
#: impact, repairability and the :class:`AvailabilityState` it maps to.
ERROR_CODES: Mapping[str, CodeDefinition] = MappingProxyType(
    {
        definition.code: definition
        for definition in (
            _defn(
                "HZ_STORAGE_SPACE_INSUFFICIENT",
                "The update needs more free disk space",
                "Not enough free space was available, so the operation did not complete.",
                "The requested write did not happen.",
                "operator_action_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_changed",
                ("storage.free_space", "storage.choose_other_volume", "errors.expand_raw"),
            ),
            _defn(
                "HZ_PERMISSION_DENIED",
                "Access to the target was refused",
                "The system refused access to the selected target.",
                "That target was not read or modified.",
                "operator_action_required",
                AvailabilityState.DENIED,
                "nothing_changed",
                ("authority.grant", "authority.grant_privilege", "errors.expand_raw"),
            ),
            _defn(
                "HZ_TARGET_AMBIGUOUS",
                "More than one target matches what was asked for",
                "The request matched several targets, so none was used.",
                "No target was selected.",
                "review_required",
                AvailabilityState.NEEDS_SELECTION,
                "nothing_changed",
                ("files.select_target", "files.list_targets", "capability.select_route"),
            ),
            _defn(
                "HZ_TARGET_NOT_FOUND",
                "The target could not be found",
                "The named target was not present where the operation looked.",
                "Nothing was created.",
                "operator_action_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_changed",
                ("files.list_targets", "files.reopen_current", "index.refresh"),
            ),
            _defn(
                "HZ_CAPABILITY_UNAVAILABLE",
                "The capability cannot be used right now",
                "The capability is registered but cannot be reached in this state.",
                "The step did not run.",
                "review_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_attempted",
                ("capability.retry_safe", "adapter.reconnect", "lane.retry_offline"),
            ),
            _defn(
                "HZ_CAPABILITY_DISABLED",
                "The capability is switched off",
                "The capability is deliberately disabled for this task.",
                "The step did not run.",
                "operator_action_required",
                AvailabilityState.DISABLED,
                "nothing_attempted",
                ("capability.enable", "operator.review"),
                owner="OPERATOR",
            ),
            _defn(
                "HZ_ADAPTER_INTERRUPTED",
                "The adapter stopped before reporting a result",
                "The adapter was interrupted while the effect may have been happening.",
                "The result was never observed.",
                "review_required",
                AvailabilityState.UNAVAILABLE,
                "unknown",
                ("verifier.recheck", "files.reopen_current", "adapter.reconnect"),
                confidence=ConfidenceBand.HEURISTIC,
            ),
            _defn(
                "HZ_RESOURCE_CONTENTION",
                "The work is waiting for capacity",
                "The work was not admitted because capacity is held elsewhere.",
                "This attempt did not run.",
                "auto_recoverable",
                AvailabilityState.DEGRADED,
                "nothing_changed",
                ("resources.await_capacity", "resources.lower_demand", "capability.retry_safe"),
            ),
            _defn(
                "HZ_INDEX_STALE",
                "The search index is older than the files",
                "The candidate came from an index that is no longer current.",
                "The candidate was not trusted for any effect.",
                "auto_recoverable",
                AvailabilityState.NOT_CHECKED,
                "nothing_changed",
                ("index.refresh", "files.reopen_current", "errors.expand_raw"),
                confidence=ConfidenceBand.HEURISTIC,
            ),
            _defn(
                "HZ_LANE_UNAVAILABLE",
                "The requested model lane is not available",
                "The requested lane is not available, so the work was not routed.",
                "Nothing was sent to a model.",
                "operator_action_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_attempted",
                ("lane.select_other", "lane.retry_offline", "operator.review"),
                owner="HEZ",
            ),
            _defn(
                "HZ_AUTHORITY_EXPIRED",
                "The permission for this task has expired",
                "The authority that covered this action is no longer valid.",
                "The step did not run.",
                "operator_action_required",
                AvailabilityState.DENIED,
                "nothing_attempted",
                ("authority.reissue", "authority.grant", "operator.review"),
                owner="HEZ",
            ),
            _defn(
                "HZ_COMMAND_UNKNOWN",
                "No command matches what was asked",
                "Nothing was run, because no command matched {command}.",
                "No command was executed.",
                "operator_action_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_attempted",
                ("capability.select_route", "operator.review", "errors.expand_raw"),
                slots=("command",),
                slot_defaults={"command": "that request"},
            ),
            _defn(
                "HZ_AUDIO_UNAVAILABLE",
                "Audio is not available",
                "No usable audio route was present for the requested device.",
                "Nothing was played or recorded.",
                "operator_action_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_changed",
                ("audio.select_device", "device.connect", "operator.review"),
            ),
            _defn(
                "HZ_DISPLAY_UNAVAILABLE",
                "No display is available",
                "No usable display was present for the requested output.",
                "Nothing was shown.",
                "operator_action_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_changed",
                ("display.select_monitor", "device.connect", "operator.review"),
            ),
            _defn(
                "HZ_VERIFIER_TIMEOUT",
                "The independent check did not finish in time",
                "The verification of the result did not finish within {budget}.",
                "The check simply did not complete.",
                "review_required",
                AvailabilityState.NOT_CHECKED,
                "unknown",
                ("verifier.recheck", "verifier.extend_budget", "files.reopen_current"),
                confidence=ConfidenceBand.HEURISTIC,
                slots=("budget",),
                slot_defaults={"budget": "the allowed time"},
            ),
            _defn(
                "HZ_DEVICE_ABSENT",
                "The device is not connected",
                "The requested device is not present.",
                "Nothing used that device.",
                "operator_action_required",
                AvailabilityState.UNAVAILABLE,
                "nothing_changed",
                ("device.connect", "device.select_other", "operator.review"),
            ),
            _defn(
                HZ_UNCLASSIFIED,
                "The problem is not classified yet",
                "The failure could not be placed in a known error family.",
                "No error family matched the recorded signals.",
                "review_required",
                AvailabilityState.NOT_CHECKED,
                "unknown",
                ("errors.expand_raw", "operator.review"),
                owner="HEZ",
                confidence=ConfidenceBand.INSUFFICIENT_EVIDENCE,
                abstention=True,
            ),
        )
    }
)

CODE_VALUES: frozenset[str] = frozenset(ERROR_CODES)

#: Code -> availability state, as plain data so a test can assert the whole table.
CODE_TO_AVAILABILITY: Mapping[str, str] = MappingProxyType(
    {code: definition.availability.value for code, definition in ERROR_CODES.items()}
)


# ------------------------------------------------------------------ the classifier


class SignalKind:
    """The typed signal names a rule may read.  There is no prose key."""

    STATUS = "status_code"
    FAULT_CODE = "fault_code"
    AVAILABILITY = "availability"
    ERRNO = "errno"
    WINERROR = "winerror"
    EXIT_CODE = "exit_code"
    COMPONENT = "component"
    OPERATION = "operation"
    CAPABILITY = "capability"
    COMMAND = "command"
    BUDGET = "budget"
    CANDIDATES = "candidates"
    RAW_EXCERPT = "raw_excerpt"


_SIGNAL_KEYS: frozenset[str] = frozenset(
    {
        SignalKind.STATUS,
        SignalKind.FAULT_CODE,
        SignalKind.AVAILABILITY,
        SignalKind.ERRNO,
        SignalKind.WINERROR,
        SignalKind.EXIT_CODE,
        SignalKind.COMPONENT,
        SignalKind.OPERATION,
        SignalKind.CAPABILITY,
        SignalKind.COMMAND,
        SignalKind.BUDGET,
        SignalKind.CANDIDATES,
    }
)

#: Signals that may be read but never become evidence on their own.
_CONTEXT_KEYS: frozenset[str] = frozenset(
    {
        SignalKind.RAW_EXCERPT,
        "observed_at",
        "occurred_at",
        "recorded_at",
        "occurrence_id",
        "task_id",
        "raw_ref",
    }
)


def _tokens(*values: str) -> frozenset[str]:
    return frozenset(value.strip().lower() for value in values if value.strip())


@dataclass(frozen=True)
class Rule:
    """One deterministic classifier rule.

    ``provenance`` may be left empty to take the tier's own ceiling (see
    :data:`_TIER_PROVENANCE`); an explicit value must agree with the tier, so a rule
    cannot declare a confirmation its signal does not carry.
    """

    rule_id: str
    signal: str
    code: str
    tier: int
    match: frozenset[str] = field(default_factory=frozenset)
    predicates: frozenset[str] = field(default_factory=frozenset)
    provenance: str = ""

    _ID_RE = re.compile(r"^HZERR_[A-Z][A-Z0-9_]{1,47}$")

    def __post_init__(self) -> None:
        if not isinstance(self.rule_id, str) or not self._ID_RE.match(self.rule_id):
            raise ErrorCodeRegistryError("rule_id must look like HZERR_UPPER_SNAKE")
        if self.code not in ERROR_CODES:
            raise ErrorCodeRegistryError(f"{self.rule_id}: unknown code {self.code!r}")
        if isinstance(self.tier, bool) or not isinstance(self.tier, int):
            raise ErrorCodeRegistryError(f"{self.rule_id}: tier must be int")
        if self.tier not in _TIER_BANDS:
            raise ErrorCodeRegistryError(f"{self.rule_id}: tier must be 1, 2 or 3")
        declared = self.provenance or _TIER_PROVENANCE[self.tier]
        if declared not in PROVENANCE_VOCABULARY:
            raise ErrorCodeRegistryError(
                f"{self.rule_id}: provenance must be one of {sorted(PROVENANCE_VOCABULARY)}"
            )
        if declared not in _TIER_PROVENANCE_ALLOWED[self.tier]:
            raise ErrorCodeRegistryError(
                f"{self.rule_id}: tier {self.tier} cannot claim provenance {declared!r}"
            )
        if not self.match and not self.predicates:
            raise ErrorCodeRegistryError(f"{self.rule_id}: a rule must constrain something")
        if self.signal not in _SIGNAL_KEYS:
            raise ErrorCodeRegistryError(f"{self.rule_id}: signal {self.signal!r} is not typed")
        if ERROR_CODES[self.code].abstention:
            raise ErrorCodeRegistryError(f"{self.rule_id}: an abstention cannot be a rule target")
        object.__setattr__(self, "match", frozenset(self.match))
        object.__setattr__(self, "predicates", frozenset(self.predicates))
        object.__setattr__(self, "provenance", declared)


#: Which confidence band each tier earns, and the provenance it may claim.  Kept as
#: data so a test can assert the whole policy at once.
_TIER_BANDS: Mapping[int, ConfidenceBand] = MappingProxyType(
    {
        1: ConfidenceBand.CONFIRMED_BY_EVIDENCE,
        2: ConfidenceBand.DERIVED_FROM_INPUT,
        3: ConfidenceBand.HEURISTIC,
    }
)
_TIER_PROVENANCE: Mapping[int, str] = MappingProxyType(
    {1: "confirmed", 2: "inferred", 3: "inferred"}
)
_TIER_PROVENANCE_ALLOWED: Mapping[int, frozenset[str]] = MappingProxyType(
    {
        1: frozenset({"confirmed"}),
        2: frozenset({"inferred"}),
        3: frozenset({"inferred", "hypothesis"}),
    }
)


#: Tier semantics (fixed, tested):
#:   1 an explicit status another deterministic component emitted ·
#:   2 a typed numeric failure code · 3 a heuristic, keyed on a machine family plus a
#:   component or operation.
#: Two *different* codes matching inside one tier is a contradiction: the classifier
#: abstains and records both rule ids rather than picking one.
_CLASSIFIER_RULES: tuple[Rule, ...] = (
    # --- tier 1: another component already named the failure -----------------------
    Rule("HZERR_STATUS_TARGET_AMBIGUOUS", SignalKind.STATUS, "HZ_TARGET_AMBIGUOUS", 1,
         match=_tokens("TARGET_AMBIGUOUS", "AMBIGUOUS_TARGET", "MULTIPLE_MATCHES",
                       "NEEDS_SELECTION", "HZ_TARGET_AMBIGUOUS")),
    Rule("HZERR_STATUS_TARGET_NOT_FOUND", SignalKind.STATUS, "HZ_TARGET_NOT_FOUND", 1,
         match=_tokens("TARGET_NOT_FOUND", "NOT_FOUND", "NO_MATCH", "HZ_TARGET_NOT_FOUND")),
    Rule("HZERR_STATUS_PERMISSION_DENIED", SignalKind.STATUS, "HZ_PERMISSION_DENIED", 1,
         match=_tokens("PERMISSION_DENIED", "ACCESS_DENIED", "DENIED", "UNAUTHORIZED",
                       "HZ_PERMISSION_DENIED")),
    Rule("HZERR_STATUS_NO_SPACE", SignalKind.STATUS, "HZ_STORAGE_SPACE_INSUFFICIENT", 1,
         match=_tokens("NO_SPACE_LEFT", "DISK_FULL", "STORAGE_SPACE_INSUFFICIENT",
                       "HZ_STORAGE_SPACE_INSUFFICIENT")),
    Rule("HZERR_STATUS_CAPABILITY_UNAVAILABLE", SignalKind.STATUS, "HZ_CAPABILITY_UNAVAILABLE", 1,
         match=_tokens("CAPABILITY_UNAVAILABLE", "HANDLER_MISSING", "NOT_ALLOWLISTED",
                       "HZ_CAPABILITY_UNAVAILABLE")),
    Rule("HZERR_STATUS_CAPABILITY_DISABLED", SignalKind.STATUS, "HZ_CAPABILITY_DISABLED", 1,
         match=_tokens("CAPABILITY_DISABLED", "DISABLED", "FEATURE_DISABLED",
                       "HZ_CAPABILITY_DISABLED")),
    Rule("HZERR_STATUS_ADAPTER_INTERRUPTED", SignalKind.STATUS, "HZ_ADAPTER_INTERRUPTED", 1,
         match=_tokens("ADAPTER_INTERRUPTED", "DISPATCHED_UNCERTAIN", "TIMEOUT_UNCERTAIN",
                       "HZ_ADAPTER_INTERRUPTED")),
    Rule("HZERR_STATUS_CONTENTION", SignalKind.STATUS, "HZ_RESOURCE_CONTENTION", 1,
         match=_tokens("RESOURCE_CONTENTION", "LOCK_HELD", "BACKPRESSURE",
                       "HZ_RESOURCE_CONTENTION")),
    Rule("HZERR_STATUS_INDEX_STALE", SignalKind.STATUS, "HZ_INDEX_STALE", 1,
         match=_tokens("INDEX_STALE", "STALE_INDEX", "NOT_FRESH", "HZ_INDEX_STALE")),
    Rule("HZERR_STATUS_LANE_UNAVAILABLE", SignalKind.STATUS, "HZ_LANE_UNAVAILABLE", 1,
         match=_tokens("LANE_UNAVAILABLE", "NO_LANE", "ADMISSION_DENIED", "MODEL_OUTAGE",
                       "HZ_LANE_UNAVAILABLE")),
    Rule("HZERR_STATUS_AUTHORITY_EXPIRED", SignalKind.STATUS, "HZ_AUTHORITY_EXPIRED", 1,
         match=_tokens("AUTHORITY_EXPIRED", "TOKEN_EXPIRED", "ACCESS_TOKEN_EXPIRED",
                       "HZ_AUTHORITY_EXPIRED")),
    Rule("HZERR_STATUS_COMMAND_UNKNOWN", SignalKind.STATUS, "HZ_COMMAND_UNKNOWN", 1,
         match=_tokens("COMMAND_UNKNOWN", "UNKNOWN_COMMAND", "COMMAND_NOT_FOUND",
                       "HZ_COMMAND_UNKNOWN")),
    Rule("HZERR_STATUS_AUDIO_UNAVAILABLE", SignalKind.STATUS, "HZ_AUDIO_UNAVAILABLE", 1,
         match=_tokens("AUDIO_UNAVAILABLE", "NO_SINK", "MIC_ABSENT", "HZ_AUDIO_UNAVAILABLE")),
    Rule("HZERR_STATUS_DISPLAY_UNAVAILABLE", SignalKind.STATUS, "HZ_DISPLAY_UNAVAILABLE", 1,
         match=_tokens("DISPLAY_UNAVAILABLE", "NO_DISPLAY", "NO_MONITOR",
                       "HZ_DISPLAY_UNAVAILABLE")),
    Rule("HZERR_STATUS_VERIFIER_TIMEOUT", SignalKind.STATUS, "HZ_VERIFIER_TIMEOUT", 1,
         match=_tokens("VERIFIER_TIMEOUT", "VERIFICATION_TIMEOUT", "HZ_VERIFIER_TIMEOUT")),
    Rule("HZERR_STATUS_DEVICE_ABSENT", SignalKind.STATUS, "HZ_DEVICE_ABSENT", 1,
         match=_tokens("DEVICE_ABSENT", "NO_DEVICE", "PERIPHERAL_ABSENT", "HZ_DEVICE_ABSENT")),
    # fault codes already minted by li/hz/policy.py and li/capabilities/broker.py
    Rule("HZERR_FAULT_AUTHORITY_EXPIRED", SignalKind.FAULT_CODE, "HZ_AUTHORITY_EXPIRED", 1,
         match=_tokens("HZ_AUTHORITY_EXPIRED", "HZ_AUTHORITY_EXPIRY_UNPARSABLE")),
    Rule("HZERR_FAULT_NOT_GRANTED", SignalKind.FAULT_CODE, "HZ_PERMISSION_DENIED", 1,
         match=_tokens("HZ_AUTHORITY_CAPABILITY_NOT_GRANTED",
                       "HZ_AUTHORITY_PRIVILEGE_REQUIRED",
                       "HZ_AUTHORITY_TARGET_OUT_OF_SCOPE")),
    Rule("HZERR_FAULT_STANDING_POLICY", SignalKind.FAULT_CODE, "HZ_CAPABILITY_DISABLED", 1,
         match=_tokens("HZ_POLICY_STANDING_POLICY_REQUIRED")),
    # the availability ladder, when a caller hands over only a state
    Rule("HZERR_LADDER_DENIED", SignalKind.AVAILABILITY, "HZ_PERMISSION_DENIED", 1,
         match=_tokens("DENIED")),
    Rule("HZERR_LADDER_NEEDS_SELECTION", SignalKind.AVAILABILITY, "HZ_TARGET_AMBIGUOUS", 1,
         match=_tokens("NEEDS_SELECTION")),
    Rule("HZERR_LADDER_DISABLED", SignalKind.AVAILABILITY, "HZ_CAPABILITY_DISABLED", 1,
         match=_tokens("DISABLED")),
    Rule("HZERR_LADDER_UNAVAILABLE", SignalKind.AVAILABILITY, "HZ_CAPABILITY_UNAVAILABLE", 1,
         match=_tokens("UNAVAILABLE")),
    # The same explicit ladder state, specialised by the capability namespace it was
    # refused on.  Specificity, not prose: "audio.speak" is structured data.
    Rule("HZERR_LADDER_AUDIO_UNAVAILABLE", SignalKind.AVAILABILITY, "HZ_AUDIO_UNAVAILABLE", 1,
         match=_tokens("UNAVAILABLE"), predicates=frozenset({"audio_component"})),
    Rule("HZERR_LADDER_DISPLAY_UNAVAILABLE", SignalKind.AVAILABILITY, "HZ_DISPLAY_UNAVAILABLE", 1,
         match=_tokens("UNAVAILABLE"), predicates=frozenset({"display_component"})),
    # --- tier 2: a typed numeric failure code --------------------------------------
    Rule("HZERR_ERRNO_NO_SPACE", SignalKind.ERRNO, "HZ_STORAGE_SPACE_INSUFFICIENT", 2,
         match=_tokens("28")),
    Rule("HZERR_ERRNO_ACCESS", SignalKind.ERRNO, "HZ_PERMISSION_DENIED", 2,
         match=_tokens("1", "13")),
    Rule("HZERR_ERRNO_NO_ENTITY", SignalKind.ERRNO, "HZ_TARGET_NOT_FOUND", 2,
         match=_tokens("2")),
    # ``ENOENT`` on an exec-shaped operation is the shell saying "no such command", which
    # is a more specific claim in the same tier: specificity, not prose, decides.
    Rule("HZERR_EXEC_NOT_FOUND", SignalKind.ERRNO, "HZ_COMMAND_UNKNOWN", 2,
         match=_tokens("2"), predicates=frozenset({"exec_operation"})),
    Rule("HZERR_ERRNO_NO_DEVICE", SignalKind.ERRNO, "HZ_DEVICE_ABSENT", 2,
         match=_tokens("19")),
    Rule("HZERR_ERRNO_BUSY", SignalKind.ERRNO, "HZ_RESOURCE_CONTENTION", 2,
         match=_tokens("11", "16")),
    Rule("HZERR_ERRNO_UNSUPPORTED", SignalKind.ERRNO, "HZ_CAPABILITY_UNAVAILABLE", 2,
         match=_tokens("95")),
    Rule("HZERR_WINERROR_ACCESS", SignalKind.WINERROR, "HZ_PERMISSION_DENIED", 2,
         match=_tokens("5")),
    Rule("HZERR_WINERROR_NO_ENTITY", SignalKind.WINERROR, "HZ_TARGET_NOT_FOUND", 2,
         match=_tokens("2", "3")),
    Rule("HZERR_WINERROR_SHARING_VIOLATION", SignalKind.WINERROR, "HZ_RESOURCE_CONTENTION", 2,
         match=_tokens("32", "33")),
    Rule("HZERR_EXIT_NOT_EXECUTABLE", SignalKind.EXIT_CODE, "HZ_PERMISSION_DENIED", 2,
         match=_tokens("126")),
    Rule("HZERR_EXIT_NOT_FOUND", SignalKind.EXIT_CODE, "HZ_COMMAND_UNKNOWN", 2,
         match=_tokens("127")),
    Rule("HZERR_EXIT_SIGNAL_INTERRUPT", SignalKind.EXIT_CODE, "HZ_ADAPTER_INTERRUPTED", 2,
         match=_tokens("130", "143")),
    # --- tier 3: heuristic, keyed on a machine family plus context -----------------
    Rule("HZERR_EXIT_KILLED", SignalKind.EXIT_CODE, "HZ_ADAPTER_INTERRUPTED", 3,
         match=_tokens("137", "139", "134", "152", "156"),
         predicates=frozenset({"dispatched_operation"})),
    Rule("HZERR_TIMEOUT_VERIFIER", SignalKind.EXIT_CODE, "HZ_VERIFIER_TIMEOUT", 3,
         match=_tokens("124"), predicates=frozenset({"verification_component"})),
    Rule("HZERR_STATUS_GENERIC_UNAVAILABLE", SignalKind.STATUS, "HZ_CAPABILITY_UNAVAILABLE", 3,
         match=_tokens("UNAVAILABLE", "NOT_AVAILABLE", "OFFLINE")),
    Rule("HZERR_AUDIO_CAPABILITY", SignalKind.STATUS, "HZ_AUDIO_UNAVAILABLE", 3,
         match=_tokens("UNAVAILABLE", "NOT_AVAILABLE"),
         predicates=frozenset({"audio_component"})),
    Rule("HZERR_DISPLAY_CAPABILITY", SignalKind.STATUS, "HZ_DISPLAY_UNAVAILABLE", 3,
         match=_tokens("UNAVAILABLE", "NOT_AVAILABLE"),
         predicates=frozenset({"display_component"})),
    Rule("HZERR_AMBIGUOUS_CANDIDATES", SignalKind.CANDIDATES, "HZ_TARGET_AMBIGUOUS", 3,
         predicates=frozenset({"multiple_candidates"})),
)

CLASSIFIER_RULE_IDS: tuple[str, ...] = tuple(rule.rule_id for rule in _CLASSIFIER_RULES)
_RULE_BY_ID: Mapping[str, Rule] = MappingProxyType(
    {rule.rule_id: rule for rule in _CLASSIFIER_RULES}
)

# A repeated rule id would make ``conflicting_rules`` ambiguous to a reader.
if len(_RULE_BY_ID) != len(_CLASSIFIER_RULES):
    raise ErrorCodeRegistryError("classifier rule ids must be unique")

#: Shapes that may be matched inside an already-redacted excerpt.  These are machine
#: emissions — an errno name, a libc ``strerror`` literal — not prose: a sentence in a
#: program's own message is never matched.  Matching one puts *nothing* into the copy;
#: the code's own registry constant is rendered instead.
_RAW_TOKEN_FAMILIES: tuple[tuple[str, str, "re.Pattern[str]"], ...] = (
    ("HZ_STORAGE_SPACE_INSUFFICIENT", "raw_enospc",
     re.compile(r"(?i)(?:\benospc\b|no space left)")),
    ("HZ_PERMISSION_DENIED", "raw_eacces",
     re.compile(r"(?i)(?:\beacces\b|\beperm\b|permission denied|access is denied"
                r"|operation not permitted)")),
    ("HZ_TARGET_NOT_FOUND", "raw_enoent",
     re.compile(r"(?i)(?:\benoent\b|no such file|does not exist|cannot find the path"
                r"|file not found)")),
    ("HZ_COMMAND_UNKNOWN", "raw_command_not_found",
     re.compile(r"(?i)(?:command not found|not recognized as|is not an internal or"
                r" external command|unrecognized command)")),
    ("HZ_DEVICE_ABSENT", "raw_enodev",
     re.compile(r"(?i)(?:\benodev\b|no such device|device not found|no default sink"
                r"|no audio (?:device|input|output))")),
    ("HZ_RESOURCE_CONTENTION", "raw_ebusy",
     re.compile(r"(?i)(?:\bebusy\b|\beagain\b|resource temporarily unavailable"
                r"|being used by another process|device or resource busy)")),
    ("HZ_CAPABILITY_UNAVAILABLE", "raw_enotsup",
     re.compile(r"(?i)(?:\beopnotsupp\b|\benotsup\b|operation not supported"
                r"|unsupported operation)")),
    ("HZ_ADAPTER_INTERRUPTED", "raw_killed",
     re.compile(r"(?i)(?:adapter interrupted|dispatch interrupted|process killed"
                r"|core dumped|segmentation fault)")),
    ("HZ_VERIFIER_TIMEOUT", "raw_verifier_timeout",
     re.compile(r"(?i)(?:verifier|verification|postcondition)[ _-]?(?:timed out|timeout)")),
    ("HZ_INDEX_STALE", "raw_index_stale",
     re.compile(r"(?i)(?:index is stale|stale index|index out of date|reindex required)")),
    ("HZ_DISPLAY_UNAVAILABLE", "raw_no_display",
     re.compile(r"(?i)(?:cannot open display|no display (?:available|found)"
                r"|display refused|wayland connection refused)")),
    ("HZ_AUDIO_UNAVAILABLE", "raw_no_audio",
     re.compile(r"(?i)(?:alsa|pulseaudio|pipewire|jackd)[^\n]{0,40}"
                r"(?:failure|failed|unavailable|no device)")),
)

_RAW_FAMILY_CODES: frozenset[str] = frozenset(code for code, _, _ in _RAW_TOKEN_FAMILIES)

_EXEC_OPERATIONS = _tokens("exec", "shell", "run", "spawn", "terminal.run", "dispatch_command")
_DISPATCHED_OPERATIONS = _tokens("dispatch", "effect.execute", "adapter.dispatch", "run")
_VERIFICATION_COMPONENTS = _tokens(
    "verifier", "independent_verifier", "task_verifier", "postcondition", "observation"
)
_AUDIO_COMPONENTS = _tokens(
    "audio", "voice", "sink", "microphone", "speaker", "pulse", "alsa", "pipewire"
)
_DISPLAY_COMPONENTS = _tokens(
    "display", "compositor", "monitor", "wayland", "x11", "output", "screen"
)
_CAPABILITY_PREFIXES_AUDIO = ("audio.", "voice.", "mic.")
_CAPABILITY_PREFIXES_DISPLAY = ("display.", "output.", "monitor.", "screen.")
_CAPABILITY_PREFIXES_EXEC = ("terminal.", "shell.", "command.")


@dataclass(frozen=True)
class Classification:
    """The deterministic stage's output.  Prose-free by construction.

    ``HZ_UNCLASSIFIED`` and ``INSUFFICIENT_EVIDENCE`` are equivalent here: neither can
    be reported without the other, which is what makes a confident-looking abstention
    impossible to construct.
    """

    code: str = HZ_UNCLASSIFIED
    confidence: ConfidenceBand = ConfidenceBand.INSUFFICIENT_EVIDENCE
    rule_id: str = ABSTENTION_RULE_ID
    evidence: tuple[EvidenceItem, ...] = ()
    facts: Mapping[str, object] = field(default_factory=dict)
    abstained: bool = True
    conflicting_rules: tuple[str, ...] = ()
    matched_signals: tuple[str, ...] = ()
    provenance: str = "hypothesis"
    abstention_reason: str = "no_signal"

    def __post_init__(self) -> None:
        if self.code not in ERROR_CODES:
            raise ErrorCodeRegistryError(f"unknown code {self.code!r}")
        definition = ERROR_CODES[self.code]
        object.__setattr__(self, "confidence", normalize_band(self.confidence))
        if not isinstance(self.evidence, tuple) or any(
            not isinstance(item, EvidenceItem) for item in self.evidence
        ):
            raise ErrorCodeRegistryError("evidence must be a tuple of EvidenceItem")
        if not isinstance(self.rule_id, str) or not self.rule_id:
            raise ErrorCodeRegistryError("rule_id is required")
        if self.rule_id == SHAPE_RULE_ID:
            # The redacted-excerpt shape stage is its own deterministic step; it credits
            # no registry rule and may only ever infer.
            if definition.abstention:
                raise ErrorCodeRegistryError("a shape match cannot be an abstention")
            if self.provenance != "inferred":
                raise ErrorCodeRegistryError("a shape match may only claim 'inferred'")
            if self.confidence is not ConfidenceBand.HEURISTIC:
                raise ErrorCodeRegistryError("a shape match is heuristic by definition")
        elif self.rule_id != ABSTENTION_RULE_ID:
            if self.rule_id not in CLASSIFIER_RULE_IDS:
                raise ErrorCodeRegistryError(
                    f"rule_id not in the classifier table: {self.rule_id}"
                )
            # A classification may not credit a rule that did not name this family: the
            # rule id is audit evidence, not decoration.
            source_rule = _RULE_BY_ID[self.rule_id]
            if source_rule.code != self.code:
                raise ErrorCodeRegistryError(
                    f"rule {self.rule_id} assigns {source_rule.code}, not {self.code}"
                )
            if self.provenance not in _TIER_PROVENANCE_ALLOWED[source_rule.tier]:
                raise ErrorCodeRegistryError(
                    f"rule {self.rule_id} (tier {source_rule.tier}) cannot claim "
                    f"provenance {self.provenance!r}"
                )
        if self.confidence is ConfidenceBand.INSUFFICIENT_EVIDENCE:
            if not definition.abstention:
                raise ErrorCodeRegistryError(
                    "INSUFFICIENT_EVIDENCE may not carry a classified code"
                )
            if not self.abstained:
                raise ErrorCodeRegistryError("an abstention-level confidence must report abstained")
            if self.evidence:
                raise ErrorCodeRegistryError("an abstention reports no evidence")
        else:
            if self.abstained:
                raise ErrorCodeRegistryError("a classified code cannot report abstained")
            if definition.abstention:
                raise ErrorCodeRegistryError(
                    "the abstention code cannot carry a classified confidence"
                )
            if not self.evidence:
                raise ErrorCodeRegistryError("a classification needs at least one evidence item")
            if self.rule_id == ABSTENTION_RULE_ID:
                raise ErrorCodeRegistryError("a classification must name its rule")
        if self.provenance not in PROVENANCE_VOCABULARY:
            raise ErrorCodeRegistryError("provenance must be one of the three axes")
        if self.confidence is ConfidenceBand.CONFIRMED_BY_EVIDENCE and self.provenance != "confirmed":
            raise ErrorCodeRegistryError(
                "CONFIRMED_BY_EVIDENCE requires provenance 'confirmed'"
            )
        if self.provenance == "confirmed" and self.evidence and not any(
            item.authoritative for item in self.evidence
        ):
            raise ErrorCodeRegistryError("a confirmed classification needs authoritative evidence")
        if self.abstained:
            if self.abstention_reason not in ABSTENTION_REASONS:
                raise ErrorCodeRegistryError(
                    f"abstention_reason must be one of {sorted(ABSTENTION_REASONS)}"
                )
        else:
            object.__setattr__(self, "abstention_reason", "")
        object.__setattr__(self, "facts", MappingProxyType(dict(self.facts)))
        object.__setattr__(self, "matched_signals", tuple(self.matched_signals))
        object.__setattr__(self, "conflicting_rules", tuple(self.conflicting_rules))

    @property
    def availability_state(self) -> AvailabilityState:
        return ERROR_CODES[self.code].availability

    @property
    def default_recovery_codes(self) -> frozenset[str]:
        return ERROR_CODES[self.code].default_recovery_codes

    def to_machine_dict(self) -> dict[str, object]:
        return {
            "error_code": self.code,
            "confidence": self.confidence.value,
            "provenance": self.provenance,
            "rule_id": self.rule_id,
            "abstained": self.abstained,
            "abstention_reason": self.abstention_reason,
            "availability": self.availability_state.value,
            "evidence": [item.to_machine_dict() for item in self.evidence],
            "conflicting_rules": list(self.conflicting_rules),
            "matched_signals": list(self.matched_signals),
        }


def classify(observation: Any) -> Classification:
    """Assign a stable code, or abstain.  Total: never raises, never guesses.

    Accepts a :class:`~li.hz.availability.CapabilityFault`, an
    :class:`~li.errors.collector.OccurrenceRecord`, a mapping of typed signals, or
    anything at all — a string, a number, ``None``, an object whose attributes raise.
    The only permitted outcome for an input that cannot be placed is
    ``HZ_UNCLASSIFIED`` with ``INSUFFICIENT_EVIDENCE``.
    """
    try:
        signals = _signals_from(observation)
        result = _classify_signals(signals)
        # A classification produced outside the validator's reach could still be
        # inconsistent; re-checking here keeps "never raises" true of *input* shape
        # only, not of our own bookkeeping.
        if not isinstance(result, Classification):  # pragma: no cover
            return _abstain("internal_fault", ())
        return result
    except Exception:  # noqa: BLE001 - totality: our own fault becomes an abstention
        return _abstain("internal_fault", ())


def _abstain(reason: str = "no_signal", conflicts: Iterable[str] = ()) -> Classification:
    return Classification(
        code=HZ_UNCLASSIFIED,
        confidence=ConfidenceBand.INSUFFICIENT_EVIDENCE,
        rule_id=ABSTENTION_RULE_ID,
        evidence=(),
        facts={},
        abstained=True,
        conflicting_rules=tuple(sorted(set(conflicts))),
        provenance="hypothesis",
        abstention_reason=reason,
    )


def _classify_signals(signals: Mapping[str, object]) -> Classification:
    hits: list[tuple[int, Rule, object]] = []
    for rule in _CLASSIFIER_RULES:
        raw = signals.get(rule.signal)
        if raw is None:
            continue
        rendered = _signal_token(raw)
        if rule.match and rendered not in rule.match:
            continue
        if not _predicates_ok(rule, signals):
            continue
        hits.append((rule.tier, rule, raw))

    if hits:
        # Order by (tier, specificity): a rule that also had to satisfy a context
        # predicate is the more specific claim, so "status UNAVAILABLE on an audio
        # capability" beats a bare "status UNAVAILABLE".  Two equally specific rules
        # naming different families is a contradiction, and the classifier abstains
        # rather than picking one.
        def rank(hit: tuple[int, Rule, object]) -> tuple[int, int]:
            return (hit[0], 0 if hit[1].predicates else 1)

        best = min(rank(hit) for hit in hits)
        best_hits = [hit for hit in hits if rank(hit) == best]
        codes = {hit[1].code for hit in best_hits}
        if len(codes) > 1:
            return _abstain(
                "conflicting_rules", [hit[1].rule_id for hit in best_hits]
            )
        return _classification_from_rule(best_hits[0][1], signals, best_hits[0][2])

    excerpt = signals.get(SignalKind.RAW_EXCERPT)
    if isinstance(excerpt, str) and excerpt.strip():
        matched = [
            (code, family) for code, family, pattern in _RAW_TOKEN_FAMILIES if pattern.search(excerpt)
        ]
        codes = {code for code, _ in matched}
        if len(codes) == 1:
            return _raw_classification(matched[0][0], matched[0][1], signals)
        if len(codes) > 1:
            return _abstain("conflicting_rules", sorted(codes))

    if _unknown_hz_code(signals):
        return _abstain("unknown_fault_code", ())
    return _abstain("no_signal", ())


def _classification_from_rule(
    rule: Rule, signals: Mapping[str, object], raw: object
) -> Classification:
    evidence = (
        make_evidence(
            _evidence_kind(rule.signal),
            _bounded_value(raw),
            prefix=_signal_label(rule.signal),
            ref="evidence/error/signal",
            source="observed",
            observed_at=_timestamp_of(signals),
        ),
    )
    confidence, provenance = _band_and_provenance(rule, evidence)
    facts: dict[str, object] = {}
    if rule.code == "HZ_COMMAND_UNKNOWN":
        command = safe_template_token(signals.get(SignalKind.COMMAND))
        if command is not None:
            facts["command"] = command
    if rule.code == "HZ_VERIFIER_TIMEOUT":
        budget = safe_template_token(signals.get(SignalKind.BUDGET))
        if budget is not None:
            facts["budget"] = budget
    return Classification(
        code=rule.code,
        confidence=confidence,
        rule_id=rule.rule_id,
        evidence=evidence,
        facts=facts,
        abstained=False,
        matched_signals=(rule.signal,),
        provenance=provenance,
    )


def _raw_classification(
    code: str, family: str, signals: Mapping[str, object]
) -> Classification:
    evidence = (
        make_evidence(
            "machine_token",
            family,
            prefix="shape",
            ref="evidence/error/raw",
            source="derived",
            observed_at=_timestamp_of(signals),
        ),
    )
    return Classification(
        code=code,
        confidence=ConfidenceBand.HEURISTIC,
        rule_id=SHAPE_RULE_ID,
        evidence=evidence,
        facts={},
        abstained=False,
        matched_signals=(SignalKind.RAW_EXCERPT,),
        provenance="inferred",
    )


def _band_and_provenance(
    rule: Rule, evidence: tuple[EvidenceItem, ...]
) -> tuple[ConfidenceBand, str]:
    """Derive the (confidence, provenance) pair from the tier, then clamp it.

    A rule's declared provenance is a ceiling, not a licence: if the evidence the tier
    produced is not authoritative (see :attr:`li.hz.envelope.EvidenceRef.authoritative`),
    the pair steps down together, so a band and a provenance can never disagree.
    """
    band = _TIER_BANDS[rule.tier]
    provenance = rule.provenance
    if band is ConfidenceBand.CONFIRMED_BY_EVIDENCE and not any(
        item.authoritative for item in evidence
    ):
        return ConfidenceBand.DERIVED_FROM_INPUT, "inferred"
    return band, provenance


def _evidence_kind(signal: str) -> str:
    return {
        SignalKind.STATUS: "status_code",
        SignalKind.FAULT_CODE: "fault_code",
        SignalKind.AVAILABILITY: "availability_state",
        SignalKind.EXIT_CODE: "exit_code",
        SignalKind.CANDIDATES: "candidate_count",
    }.get(signal, signal)


def _signal_label(signal: str) -> str:
    return {
        SignalKind.STATUS: "status",
        SignalKind.FAULT_CODE: "fault",
        SignalKind.AVAILABILITY: "state",
        SignalKind.ERRNO: "errno",
        SignalKind.WINERROR: "winerror",
        SignalKind.EXIT_CODE: "exit",
        SignalKind.CANDIDATES: "candidates",
    }.get(signal, signal)


def _bounded_value(raw: object) -> object:
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return "unbounded"
    if isinstance(raw, (list, tuple, set, frozenset)):
        return len(raw)
    if isinstance(raw, str):
        # The stored value keeps the observed casing -- ``HZ_TARGET_NOT_FOUND`` is the
        # token another component emitted, and lower-casing it would misreport it.
        # Matching used the normalised form in ``_signal_token``.
        token = raw.strip()
        return token[:64] if token else "empty"
    return "empty"


def _timestamp_of(signals: Mapping[str, object]) -> str:
    for key in ("observed_at", "occurred_at", "recorded_at", "finished_at"):
        value = signals.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "1970-01-01T00:00:00+00:00"


def _signal_token(raw: object) -> str:
    if isinstance(raw, bool):
        return str(int(raw))
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, str):
        return raw.strip().lower()
    return ""


def _unknown_hz_code(signals: Mapping[str, object]) -> bool:
    for key in (SignalKind.STATUS, SignalKind.FAULT_CODE):
        value = signals.get(key)
        if isinstance(value, str):
            token = value.strip().upper()
            if token.startswith(CODE_PREFIX) and token not in CODE_VALUES:
                return True
    return False


def _predicates_ok(rule: Rule, signals: Mapping[str, object]) -> bool:
    for predicate in rule.predicates:
        if predicate == "exec_operation":
            if not (
                _operation_is(signals, _EXEC_OPERATIONS)
                or _capability_prefixed(signals, _CAPABILITY_PREFIXES_EXEC)
            ):
                return False
        elif predicate == "dispatched_operation":
            if not _operation_is(signals, _DISPATCHED_OPERATIONS):
                return False
        elif predicate == "verification_component":
            if not _component_is(signals, _VERIFICATION_COMPONENTS):
                return False
        elif predicate == "audio_component":
            if not (
                _capability_prefixed(signals, _CAPABILITY_PREFIXES_AUDIO)
                or _component_is(signals, _AUDIO_COMPONENTS)
            ):
                return False
        elif predicate == "display_component":
            if not (
                _capability_prefixed(signals, _CAPABILITY_PREFIXES_DISPLAY)
                or _component_is(signals, _DISPLAY_COMPONENTS)
            ):
                return False
        elif predicate == "multiple_candidates":
            if not _has_multiple_candidates(signals):
                return False
        else:  # an unknown predicate cannot be satisfied
            return False
    return True


def _operation_is(signals: Mapping[str, object], names: frozenset[str]) -> bool:
    operation = signals.get(SignalKind.OPERATION)
    return isinstance(operation, str) and _tokens(operation) & names != frozenset()


def _component_is(signals: Mapping[str, object], names: frozenset[str]) -> bool:
    component = signals.get(SignalKind.COMPONENT)
    return isinstance(component, str) and _tokens(component) & names != frozenset()


def _capability_prefixed(signals: Mapping[str, object], prefixes: tuple[str, ...]) -> bool:
    capability = signals.get(SignalKind.CAPABILITY)
    return isinstance(capability, str) and capability.strip().lower().startswith(prefixes)


def _has_multiple_candidates(signals: Mapping[str, object]) -> bool:
    candidates = signals.get(SignalKind.CANDIDATES)
    if isinstance(candidates, bool):
        return False
    if isinstance(candidates, (list, tuple, set, frozenset)):
        return len(candidates) > 1
    if isinstance(candidates, int):
        return candidates > 1
    return False


def _signals_from(observation: Any) -> Mapping[str, object]:
    """Project any object onto the typed signal set, ignoring everything else."""
    signals: dict[str, object] = {}
    if observation is None:
        return MappingProxyType(signals)

    if isinstance(observation, Mapping):
        for key, value in observation.items():
            if isinstance(key, str) and (key in _SIGNAL_KEYS or key in _CONTEXT_KEYS):
                signals[key] = _scalar(value)
        nested = observation.get("signals")
        if isinstance(nested, Mapping):
            for key, value in nested.items():
                if isinstance(key, str) and (key in _SIGNAL_KEYS or key in _CONTEXT_KEYS):
                    signals.setdefault(key, _scalar(value))
        return MappingProxyType(signals)

    state = getattr(observation, "state", None)
    state_value = getattr(state, "value", None)
    if isinstance(state_value, str) and state_value in AVAILABILITY_STATES:
        signals[SignalKind.AVAILABILITY] = state_value

    for key in (
        SignalKind.STATUS,
        SignalKind.ERRNO,
        SignalKind.WINERROR,
        SignalKind.EXIT_CODE,
        SignalKind.COMPONENT,
        SignalKind.OPERATION,
        SignalKind.CAPABILITY,
        SignalKind.COMMAND,
        SignalKind.BUDGET,
        SignalKind.CANDIDATES,
        SignalKind.RAW_EXCERPT,
        "observed_at",
        "occurred_at",
        "recorded_at",
        "occurrence_id",
    ):
        value = getattr(observation, key, None)
        if value is None:
            continue
        if isinstance(value, str) or isinstance(value, (int, float, list, tuple)):
            signals[key] = _scalar(value)

    # A stable code already assigned upstream — a CapabilityFault's ``code``, or a
    # collector record whose ``error_code`` a previous deterministic stage chose — is
    # the strongest signal available, so it is projected onto the keys the rules read.
    for attribute in ("error_code", "code"):
        value = getattr(observation, attribute, None)
        if not isinstance(value, str):
            continue
        token = value.strip().upper()
        if token in CODE_VALUES:
            signals.setdefault(SignalKind.STATUS, token)
            # A named family subsumes the ladder state it was raised with: keeping both
            # would report a contradiction between two views of one refusal.
            signals.pop(SignalKind.AVAILABILITY, None)
        elif token.startswith(CODE_PREFIX):
            signals[SignalKind.FAULT_CODE] = token
    return MappingProxyType(signals)


def _scalar(value: object) -> object:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:512]
    if isinstance(value, (list, tuple, set, frozenset)):
        # Candidate identity is a count, never a path: the classifier only ever reads
        # "more than one" out of it, and a copy must not carry a candidate list.
        return len(value)
    return str(value)[:512]


def registry_integrity_report() -> dict[str, object]:
    """Machine-checkable statement of the registry's closed-ness (used by tests)."""
    states = {definition.availability.value for definition in ERROR_CODES.values()}
    return {
        "codes": sorted(CODE_VALUES),
        "code_count": len(CODE_VALUES),
        "states_used": sorted(states),
        "states_unused": sorted(AVAILABILITY_STATES - states),
        "repairability_vocabulary": sorted(REPAIRABILITY_VOCABULARY),
        "provenance_vocabulary": sorted(PROVENANCE_VOCABULARY),
        "effect_claims": sorted(EFFECT_CLAIMS),
        "recovery_code_count": len(RECOVERY_CODES),
        "rule_ids": list(CLASSIFIER_RULE_IDS),
        "rule_count": len(CLASSIFIER_RULE_IDS),
        "raw_family_codes": sorted(_RAW_FAMILY_CODES),
        "abstention_code": HZ_UNCLASSIFIED,
        "abstention_reasons": sorted(ABSTENTION_REASONS),
    }
