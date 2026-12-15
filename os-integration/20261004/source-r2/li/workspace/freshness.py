"""Index state, freshness and the pre-effect re-verification hook (HZ-062).

ARCHITECTURE.md §7: *"Retrieval enforces the caller's access scope before ranking,
shows source/freshness/index state and falls back to deterministic exact search.  A
stale index is a candidate generator only; an action adapter reopens and verifies the
current target before any effect."*

Three index states only -- ``fresh|stale|unknown``.  ``unknown`` is *not* a fourth
kind of "probably fine": it is fail-closed, so :attr:`Freshness.stale` is true for it.
A caller who cannot show *why* a record is current may not act on it.

The clock is always injected (:data:`Clock`), never read from a wall clock inside a
helper, because the whole lane must be deterministic offline.

This module is a leaf of ``li.workspace``: it imports ``li.hz.*`` and the standard
library only, and refers to :class:`li.workspace.contract.WorkspaceHit` under
``TYPE_CHECKING`` so no import cycle exists.  It performs no I/O and imports no
platform module -- see the OS-neutrality gate in ``tests/hz/test_semantic_workspace.py``
and ARCHITECTURE §13 non-negotiable #12.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Callable

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.values import BusinessValueError, canonical_digest, parse_iso8601_utc

if TYPE_CHECKING:  # pragma: no cover - annotation only, never executed at runtime
    from li.workspace.contract import WorkspaceHit

#: The only three index states the contract may report (§7).
STATE_FRESH = "fresh"
STATE_STALE = "stale"
STATE_UNKNOWN = "unknown"
INDEX_STATES: tuple[str, ...] = (STATE_FRESH, STATE_STALE, STATE_UNKNOWN)


class IndexState(str, Enum):
    FRESH = STATE_FRESH
    STALE = STATE_STALE
    UNKNOWN = STATE_UNKNOWN


#: Same trust ladder ``li.hz.envelope.EvidenceRef`` validates against.  ``stale`` is
#: a *trust* value as well as an index state on purpose: a record that was trusted
#: when it was indexed is not trusted once the index has aged past its max age.
TRUST_LEVELS: tuple[str, ...] = ("trusted", "untrusted", "stale")

#: How old an index generation may be and still be called current.  Overridable per
#: query; there is no default "forever".
DEFAULT_MAX_AGE_SECONDS = 900

CAPABILITY = "workspace.search"

#: Structured codes; automation consumes these, never the prose (§5.4, §9).
CODE_NO_VERIFIER = "HZ_WORKSPACE_VERIFIER_ABSENT"
CODE_TARGET_UNREADABLE = "HZ_WORKSPACE_TARGET_UNREADABLE"
CODE_TARGET_CHANGED = "HZ_WORKSPACE_TARGET_CHANGED"
CODE_RECORD_STALE = "HZ_WORKSPACE_RECORD_STALE"
CODE_RECORD_UNTRUSTED = "HZ_WORKSPACE_RECORD_UNTRUSTED"


Clock = Callable[[], str]
Reader = Callable[[str], bytes]


def utc_now() -> str:
    """RFC-3339 UTC stamp in the canonical ``Z`` form the lane uses."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def fixed_clock(instant: str) -> Clock:
    """A clock frozen at ``instant`` -- how every HZ-lane test gets determinism."""
    parse_iso8601_utc(instant)  # reject an unparsable freeze rather than drift silently
    stamp = instant.strip().replace("Z", "+00:00")

    def _now() -> str:
        return parse_iso8601_utc(stamp).isoformat().replace("+00:00", "Z")

    return _now


def digest_of_value(value: object) -> str:
    """``sha256:<hex>`` over canonical JSON -- the digest of a non-byte record."""
    return canonical_digest(value)


def digest_of_bytes(data: bytes) -> str:
    """``sha256:<hex>`` over the exact bytes that were reopened."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _fault(
    code: str,
    reason: str,
    *,
    state: AvailabilityState = AvailabilityState.UNAVAILABLE,
    next_action: str = "retrieval.reverify",
    message: str = "The saved view of that item is too old to act on.",
    evidence: tuple[str, ...] = (),
) -> CapabilityFault:
    return CapabilityFault(
        state=state,
        capability=CAPABILITY,
        code=code,
        reason=reason,
        owner="HEZ",
        next_action=next_action,
        message=message,
        evidence_refs=evidence,
    )


@dataclass(frozen=True)
class Freshness:
    """One record's currency, as an auditable value rather than an adjective.

    ``state`` describes the *index generation*; ``observed_at`` is when the record
    was last actually read.  ``digest_matches`` is the reconciliation between the
    indexed digest and what the target holds now -- an aged index whose records still
    match is stale-but-consistent, and an index that claims to be fresh while a
    digest disagrees is the dangerous case, so the digest always wins.
    """

    state: IndexState = IndexState.UNKNOWN
    observed_at: str | None = None
    age_seconds: int | None = None
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS
    trust: str = "trusted"
    digest_matches: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.state, IndexState):
            raise ValueError("state must be an IndexState")
        if self.trust not in TRUST_LEVELS:
            raise ValueError(f"trust must be one of {TRUST_LEVELS}")
        if isinstance(self.max_age_seconds, bool) or not isinstance(self.max_age_seconds, int):
            raise ValueError("max_age_seconds must be int")
        if self.max_age_seconds < 0:
            raise ValueError("max_age_seconds must not be negative")
        if self.age_seconds is not None:
            if isinstance(self.age_seconds, bool) or not isinstance(self.age_seconds, int):
                raise ValueError("age_seconds must be int or None")
            if self.age_seconds < 0:
                raise ValueError("age_seconds must not be negative (a future stamp is unknown)")
        if self.observed_at is not None:
            # Validate, and store the canonical form so a digest of a hit is stable.
            object.__setattr__(
                self,
                "observed_at",
                parse_iso8601_utc(self.observed_at).isoformat().replace("+00:00", "Z"),
            )

    # --- the §7 predicates ---------------------------------------------------

    @property
    def is_current(self) -> bool:
        return self.state is IndexState.FRESH and self.digest_matches

    @property
    def stale(self) -> bool:
        """True for ``stale`` *and* ``unknown`` -- an unprovable record is not current."""
        return not self.is_current

    @property
    def usable_for_action(self) -> bool:
        """The one field an effecting adapter may consult (§7)."""
        return (not self.stale) and self.trust == "trusted"

    # --- construction -------------------------------------------------------

    @classmethod
    def evaluate(
        cls,
        observed_at: str | None,
        *,
        now: str,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
        trust: str = "trusted",
        digest_matches: bool = True,
    ) -> "Freshness":
        """Max-age rule, fail-closed on anything the age arithmetic cannot prove."""
        if trust not in TRUST_LEVELS:
            raise ValueError(f"trust must be one of {TRUST_LEVELS}")
        if not digest_matches:
            return cls(
                state=IndexState.STALE,
                observed_at=observed_at,
                age_seconds=None,
                max_age_seconds=max_age_seconds,
                trust=trust,
                digest_matches=False,
            )
        if observed_at is None or not str(observed_at).strip():
            return cls(
                state=IndexState.UNKNOWN,
                observed_at=None,
                age_seconds=None,
                max_age_seconds=max_age_seconds,
                trust=trust,
            )
        try:
            observed = parse_iso8601_utc(observed_at)
            reference = parse_iso8601_utc(now)
        except BusinessValueError:
            return cls(
                state=IndexState.UNKNOWN,
                observed_at=None,
                age_seconds=None,
                max_age_seconds=max_age_seconds,
                trust=trust,
            )
        age = int((reference - observed).total_seconds())
        if age < 0:
            # A record stamped in the future cannot be shown to be current either.
            return cls(
                state=IndexState.UNKNOWN,
                observed_at=observed.isoformat().replace("+00:00", "Z"),
                age_seconds=None,
                max_age_seconds=max_age_seconds,
                trust=trust,
            )
        state = IndexState.STALE if age > max_age_seconds else IndexState.FRESH
        return cls(
            state=state,
            observed_at=observed.isoformat().replace("+00:00", "Z"),
            age_seconds=age,
            max_age_seconds=max_age_seconds,
            trust=trust,
        )

    def fault(self, ref_wire: str = "") -> CapabilityFault | None:
        """The structured reason this record may not drive an effect, or ``None``."""
        if self.usable_for_action:
            return None
        evidence = (ref_wire,) if ref_wire else ()
        if not self.digest_matches or self.state is IndexState.STALE:
            return _fault(
                CODE_RECORD_STALE,
                f"index state is {self.state.value} for {ref_wire or 'the target'}",
                state=AvailabilityState.DEGRADED,
                evidence=evidence,
            )
        if self.state is IndexState.UNKNOWN:
            return _fault(
                CODE_RECORD_STALE,
                f"index state is unknown for {ref_wire or 'the target'}",
                state=AvailabilityState.NOT_CHECKED,
                message="The currency of that item could not be established.",
                evidence=evidence,
            )
        return _fault(
            CODE_RECORD_UNTRUSTED,
            f"record trust is {self.trust}",
            state=AvailabilityState.DENIED,
            next_action="authority.review",
            message="That item came from a source this task may not act on.",
            evidence=evidence,
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "index_state": self.state.value,
            "observed_at": self.observed_at,
            "age_seconds": self.age_seconds,
            "max_age_seconds": self.max_age_seconds,
            "trust": self.trust,
            "digest_matches": self.digest_matches,
            "stale": self.stale,
            "usable_for_action": self.usable_for_action,
        }


def index_state(
    generation_observed_at: str | None,
    *,
    now: str,
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    present: bool = True,
) -> IndexState:
    """State of an index *generation* (or of no index at all).

    ``present=False`` -- the index is absent or empty -- is ``UNKNOWN``, never
    ``FRESH``: an empty index is indistinguishable from a broken one at the query
    layer, which is the lesson ``li/rag/index.py`` already records (SPEC 509).
    """
    if not present:
        return IndexState.UNKNOWN
    return Freshness.evaluate(
        generation_observed_at, now=now, max_age_seconds=max_age_seconds
    ).state


@dataclass(frozen=True)
class Reverification:
    """The outcome of reopening a target.  ``ok`` is the only gate an effect needs."""

    ok: bool
    digest: str | None
    observed_at: str | None
    state: IndexState
    code: str = ""
    reason: str = ""
    expected_digest: str = ""
    actual_digest: str = ""

    def __post_init__(self) -> None:
        if type(self.ok) is not bool:
            raise ValueError("ok must be bool")
        if not isinstance(self.state, IndexState):
            raise ValueError("state must be an IndexState")
        if self.ok and (self.state is not IndexState.FRESH or not self.digest):
            raise ValueError("a passing reverification reports a fresh digest")
        if not self.ok and not self.code:
            raise ValueError("a failing reverification must carry a structured code")

    @property
    def freshness(self) -> Freshness:
        return Freshness(
            state=self.state,
            observed_at=self.observed_at,
            trust="trusted" if self.ok else "untrusted",
            digest_matches=self.ok,
        )

    def fault(self) -> CapabilityFault | None:
        if self.ok:
            return None
        state = (
            AvailabilityState.NOT_CHECKED
            if self.code == CODE_TARGET_UNREADABLE
            else AvailabilityState.DEGRADED
        )
        return _fault(
            self.code,
            self.reason,
            state=state,
            message="The current target could not be verified, so nothing was changed.",
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "digest": self.digest,
            "observed_at": self.observed_at,
            "index_state": self.state.value,
            "code": self.code,
            "reason": self.reason,
            "expected_digest": self.expected_digest,
            "actual_digest": self.actual_digest,
        }


def reverify(
    hit: "WorkspaceHit",
    *,
    reader: Reader | None,
    now: str,
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
) -> Reverification:
    """Reopen the current target and prove it is still the one that was matched.

    This is the hook §7 requires an action adapter to call *before any effect*.  It
    fails closed in every direction: no reader is a refusal, a reader that raises is
    a refusal, a digest that disagrees is a refusal, and only a matching digest read
    right now yields ``ok=True``.  Nothing here mutates the hit -- the caller decides
    whether to act on the freshly observed digest.

    Digest contract: ``WorkspaceHit.digest`` is ``sha256`` over the *exact bytes* the
    backend observed.  A record-type facet (app, setting, action) therefore reopens by
    returning ``canonical_json(record).encode()`` -- which hashes to the same value as
    :func:`digest_of_value` of the record, so one comparison covers every facet.
    """
    expected = hit.digest
    if reader is None or not callable(reader):
        return Reverification(
            ok=False,
            digest=None,
            observed_at=None,
            state=IndexState.UNKNOWN,
            code=CODE_NO_VERIFIER,
            reason="no reopen adapter is wired, so the current target cannot be observed",
            expected_digest=expected,
        )
    location = hit.ref.location
    try:
        data = reader(location)
    except Exception as exc:  # noqa: BLE001 - any reopen failure is a refusal, not a retry
        return Reverification(
            ok=False,
            digest=None,
            observed_at=None,
            state=IndexState.UNKNOWN,
            code=CODE_TARGET_UNREADABLE,
            reason=f"reopen of {location} failed: {type(exc).__name__}",
            expected_digest=expected,
        )
    if data is None:
        return Reverification(
            ok=False,
            digest=None,
            observed_at=None,
            state=IndexState.UNKNOWN,
            code=CODE_TARGET_UNREADABLE,
            reason=f"reopen of {location} returned no current content",
            expected_digest=expected,
        )
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not isinstance(data, (bytes, bytearray)):
        return Reverification(
            ok=False,
            digest=None,
            observed_at=None,
            state=IndexState.UNKNOWN,
            code=CODE_TARGET_UNREADABLE,
            reason=f"reopen of {location} returned {type(data).__name__}, not bytes",
            expected_digest=expected,
        )
    actual = digest_of_bytes(bytes(data))
    if actual != expected:
        return Reverification(
            ok=False,
            digest=actual,
            observed_at=None,
            state=IndexState.STALE,
            code=CODE_TARGET_CHANGED,
            reason=f"{location} changed since it was indexed",
            expected_digest=expected,
            actual_digest=actual,
        )
    stamp = parse_iso8601_utc(now).isoformat().replace("+00:00", "Z")
    return Reverification(
        ok=True,
        digest=actual,
        observed_at=stamp,
        state=IndexState.FRESH,
        expected_digest=expected,
        actual_digest=actual,
    )
