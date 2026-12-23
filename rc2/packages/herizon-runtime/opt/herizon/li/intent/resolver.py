"""Outcome → typed candidates, with ambiguity made explicit — HZ-061, ARCHITECTURE §5.1.

``resolve`` is the only interpretation step in the lane.  It combines exactly four
sources and nothing else:

1. :class:`CapabilityRegistry` — the declared, versioned capability set;
2. :class:`Inventory` — the installed-command / app inventory rows;
3. :class:`FileIntelligence` — the existing file-intelligence boundary
   (selected roots, freshness states, partial coverage), reached through
   :class:`li.intent.planner.TargetIdentity`;
4. the request's :class:`li.hz.policy.Authority`.

It returns a :class:`Resolution` carrying either a fully typed
:class:`li.hz.plan.Plan`, or a ``Plan`` whose ``selection`` is a
``CapabilityFault(NEEDS_SELECTION, candidates=...)``, or a refusal fault.

Three properties the rest of the lane relies on, each pinned by a test:

* **ambiguity is detected, never silently resolved** — when two or more candidates
  tie on the deterministic score the result is ``NEEDS_SELECTION`` listing *all* of
  them, in any input order;
* **an index row is a candidate generator only** — a row (fresh or stale) becomes a
  target only after a *current* re-read confirms it, so a stale index cannot
  plan a vanished target and an out-of-scope row cannot plan outside the roots
  (§5.1, §10);
* **retrieved content is evidence, never a grant** — a row discovered from retrieved
  content may propose a candidate but may not add a capability or widen an
  authority, and an ``InventoryRow`` claiming an unregistered capability is refused
  by name (§4.1 trust rule).

The module is pure: no filesystem, no subprocess, no socket, no model.  Goal-phrase
recognition is delegated to the existing :func:`li.work_intent.parse_work_intent`
rather than forked (§12).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Sequence

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import EffectClass, IntentRequest, Plan, PrivilegeClass, Reversibility
from li.hz.policy import Authority
from li.hz.values import canonical_digest
from li.intent.planner import (
    POSTCONDITION_CHECKS,
    PlannerError,
    ResolvedCandidate,
    TargetIdentity,
    compile_plan,
    digest64,
    selection_fault,
)
from li.work_intent import parse_work_intent

__all__ = [
    "CAPABILITY_SCOPES",
    "INDEX_STATES",
    "SOURCE_CLASSES",
    "TRUSTED_SOURCES",
    "CapabilityRegistry",
    "FileIntelligence",
    "IndexRow",
    "Inventory",
    "InventoryRow",
    "RegistryEntry",
    "Resolution",
    "ResolverError",
    "resolve",
]

#: Trust classes for anything the resolver may read.  ``retrieved`` and
#: ``predicted`` content is untrusted: it may generate a candidate, never a
#: capability or a grant (§4.1).
SOURCE_CLASSES: tuple[str, ...] = ("declared", "installed", "retrieved", "predicted")
TRUSTED_SOURCES: frozenset[str] = frozenset({"declared", "installed"})

#: The policy scopes a registry entry may name (§5.2).
CAPABILITY_SCOPES: tuple[str, ...] = ("observe", "reversible", "consequential")

#: Index freshness classes, mirroring ``li/file_operations.py``'s partial-read truth.
INDEX_STATES: tuple[str, ...] = ("fresh", "stale", "unreadable", "skipped")

#: §5.4 discoverability ladder.
STAGES: tuple[str, ...] = ("installed", "connected", "callable", "tested")

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CAPABILITY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9. _-]{0,127}")

#: Words that name an outcome shape, never a target.  A fixed table keeps scoring
#: reproducible on any machine and in any run (no corpus, no idf, no model).
_FILLER: frozenset[str] = frozenset(
    {"a", "an", "and", "at", "for", "in", "into", "me", "my", "of", "on", "please", "the", "to", "with"}
)


class ResolverError(ValueError):
    """The resolver was handed something structurally unusable (which is not an ambiguity)."""


def _fold(value: str) -> str:
    return value.replace("\\", "/").rstrip("/").lower()


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_TOKEN_RE.findall(text.lower()))


def _content_tokens(text: str) -> tuple[str, ...]:
    return tuple(t for t in _tokens(text) if t not in _FILLER)


def _stem(target: str) -> str:
    return _fold(target).rsplit("/", 1)[-1]


def _filesystem_target(target: str) -> str | None:
    """The absolute-path form of a target, or ``None`` if it is a registered ref."""
    if "://" in target:
        return None
    if re.match(r"^(?:/[^\s]|[A-Za-z]:[\\/])", target):
        return _fold(target)
    return None


def _within_granted_roots(target: str, authority: Authority) -> bool:
    """``False`` only when the target is provably outside the granted roots.

    A registered reference carries no filesystem root here, so it is left to
    :meth:`li.hz.policy.Authority.covers`; a path must sit inside one of the granted
    roots, matched the same case-insensitive way the authority matches them.
    """
    granted = tuple(_fold(r) for r in authority.allowed_roots if r)
    if not granted:
        return True
    path = _filesystem_target(target)
    if path is None:
        return True
    return any(path == root or path.startswith(root + "/") for root in granted)


@dataclass(frozen=True)
class RegistryEntry:
    """One declared, versioned capability and everything it is allowed to do.

    ``aliases`` are the only phrases that may match an outcome.  ``ai_required``,
    ``network_required`` and ``device_required`` are declared *here* so a disabled AI
    or an offline box degrades deterministically instead of by accident, and so a
    device-dependent capability reports ``NOT_CHECKED`` rather than a borrowed PASS.
    """

    capability: str
    version: str
    aliases: tuple[str, ...]
    effect: EffectClass
    privilege: PrivilegeClass = PrivilegeClass.USER
    reversibility: Reversibility = Reversibility.REVERSIBLE
    accepted_args: tuple[str, ...] = ()
    observation_checks: tuple[str, ...] = ("target.exists", "target.readable")
    scope: str = "observe"
    stage: str = "tested"
    target_kind: str = "file"
    ai_required: bool = False
    network_required: bool = False
    device_required: bool = False
    timeout_seconds: int = 5
    compensation: str | None = None
    summary: str = ""
    source: str = "declared"
    idempotent: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.capability, str) or not _CAPABILITY_RE.fullmatch(self.capability):
            raise ResolverError(f"capability id {self.capability!r} is not a dotted identifier")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ResolverError("a registry entry must be versioned (§5.4)")
        if not isinstance(self.aliases, tuple) or not self.aliases:
            raise ResolverError(f"{self.capability} needs at least one declared alias")
        for alias in self.aliases:
            if not isinstance(alias, str) or not alias.strip():
                raise ResolverError("aliases must be non-empty strings")
            if any(char in alias for char in ";|&`$\n\r"):
                raise ResolverError("an alias may not carry shell syntax")
        if self.source not in SOURCE_CLASSES:
            raise ResolverError(f"unknown source class {self.source!r}")
        if self.source not in TRUSTED_SOURCES:
            raise ResolverError(
                f"a {self.source} record may not declare the capability "
                f"{self.capability}: a registry entry is a grant, and grants come from "
                "the installed system or the operator, never from retrieved content (§4.1)"
            )
        if not isinstance(self.effect, EffectClass) or not isinstance(
            self.privilege, PrivilegeClass
        ) or not isinstance(self.reversibility, Reversibility):
            raise ResolverError("effect/privilege/reversibility must be hz enums")
        if self.scope not in CAPABILITY_SCOPES:
            raise ResolverError(f"unknown scope {self.scope!r}")
        expected = {
            "observe": (EffectClass.NONE, EffectClass.READ),
            "reversible": (EffectClass.LOCAL_WRITE,),
            "consequential": (EffectClass.PROCESS, EffectClass.EXTERNAL),
        }[self.scope]
        if self.effect not in expected:
            raise ResolverError(
                f"{self.capability} declares effect {self.effect.value} outside scope {self.scope!r}"
            )
        if self.privilege is not PrivilegeClass.USER and self.effect is EffectClass.READ:
            raise ResolverError("a READ capability may not declare elevated privilege")
        if self.effect in (EffectClass.LOCAL_WRITE, EffectClass.PROCESS, EffectClass.EXTERNAL):
            if self.reversibility is Reversibility.UNKNOWN:
                raise ResolverError("an effecting capability must not be UNKNOWN-reversible")
            if self.reversibility is Reversibility.IRREVERSIBLE and not self.compensation:
                raise ResolverError(
                    "an IRREVERSIBLE capability must name a compensation or not be registered"
                )
        if not isinstance(self.accepted_args, tuple) or any(
            not isinstance(a, str) or not a.strip() for a in self.accepted_args
        ):
            raise ResolverError("accepted_args must be a tuple of declared slot names")
        if not isinstance(self.observation_checks, tuple) or not self.observation_checks:
            raise ResolverError("a capability must declare how its postcondition is observed")
        for check in self.observation_checks:
            if check not in POSTCONDITION_CHECKS:
                raise ResolverError(f"unknown observation check {check!r}")
        for flag in (self.ai_required, self.network_required, self.device_required, self.idempotent):
            if type(flag) is not bool:
                raise ResolverError("ai/network/device_required and idempotent must be bool")
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, int):
            raise ResolverError("timeout_seconds must be int")
        if not 0 < self.timeout_seconds <= 3600:
            raise ResolverError("timeout_seconds must be in 1..3600")
        if self.stage not in STAGES:
            raise ResolverError(f"stage must be one of {STAGES}")
        if self.target_kind not in ("file", "app", "declared"):
            raise ResolverError("target_kind must be file|app|declared")

    @property
    def ref(self) -> str:
        return f"{self.capability}@{self.version}"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "capability": self.capability,
            "version": self.version,
            "aliases": list(self.aliases),
            "effect": self.effect.value,
            "privilege": self.privilege.value,
            "reversibility": self.reversibility.value,
            "accepted_args": list(self.accepted_args),
            "observation_checks": list(self.observation_checks),
            "scope": self.scope,
            "stage": self.stage,
            "target_kind": self.target_kind,
            "ai_required": self.ai_required,
            "network_required": self.network_required,
            "device_required": self.device_required,
            "timeout_seconds": self.timeout_seconds,
            "compensation": self.compensation,
            "summary": self.summary,
            "source": self.source,
            "idempotent": self.idempotent,
        }


@dataclass(frozen=True)
class CapabilityRegistry:
    """Declared, versioned capabilities.  ``register`` is where untrusted content dies."""

    entries: tuple[RegistryEntry, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.entries, tuple) or any(
            not isinstance(e, RegistryEntry) for e in self.entries
        ):
            raise ResolverError("entries must be a tuple of RegistryEntry")
        seen: set[str] = set()
        for entry in self.entries:
            if entry.capability in seen:
                raise ResolverError(f"duplicate capability {entry.capability} in the registry")
            seen.add(entry.capability)

    def register(self, entry: RegistryEntry) -> "CapabilityRegistry":
        """A new registry with ``entry`` added.

        Only a :class:`RegistryEntry` constructed by the operator or the installed
        system reaches this point; the entry's own ``__post_init__`` has already
        refused a ``retrieved``/``predicted`` source.
        """
        if not isinstance(entry, RegistryEntry):
            raise ResolverError(
                "register takes a RegistryEntry only — a mapping parsed out of retrieved "
                "content is never accepted as a capability declaration"
            )
        if entry.capability in {e.capability for e in self.entries}:
            raise ResolverError(f"{entry.capability} is already registered")
        return CapabilityRegistry(self.entries + (entry,))

    def get(self, capability: str) -> RegistryEntry | None:
        for entry in self.entries:
            if entry.capability == capability:
                return entry
        return None

    def names(self) -> tuple[str, ...]:
        return tuple(e.capability for e in self.entries)

    def digest(self) -> str:
        return canonical_digest([e.to_public_dict() for e in self.entries])


@dataclass(frozen=True)
class InventoryRow:
    """One installed-command / app row.

    ``capability`` is what the row *claims* it serves.  A claim is only ever a
    proposal: the registry must independently declare that capability, and a claim
    from untrusted content is refused by name and recorded.
    """

    name: str
    target: str
    capability: str = ""
    terms: tuple[str, ...] = ()
    source: str = "installed"
    version: str = "1"

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _NAME_RE.fullmatch(self.name):
            raise ResolverError(f"inventory row name {self.name!r} is not a bare name")
        if not isinstance(self.target, str) or not self.target.strip():
            raise ResolverError("an inventory row must name a target")
        if any(char in self.target for char in "\n\r;|&`$<>"):
            raise ResolverError("an inventory target may not carry shell syntax")
        if self.source not in SOURCE_CLASSES:
            raise ResolverError(f"unknown source class {self.source!r}")
        if not isinstance(self.terms, tuple) or any(
            not isinstance(t, str) or not t for t in self.terms
        ):
            raise ResolverError("terms must be a tuple of non-empty strings")
        if self.capability and not _CAPABILITY_RE.fullmatch(self.capability):
            raise ResolverError(f"claimed capability {self.capability!r} is not an identifier")

    @property
    def trusted(self) -> bool:
        return self.source in TRUSTED_SOURCES

    def identity(self) -> TargetIdentity:
        """A current identity for a row the inventory itself observed.

        A row is the *installed* observation for apps and command entries; a file
        target must still be re-read through :meth:`FileIntelligence.current`.
        """
        return TargetIdentity(
            target=self.target,
            exists=True,
            digest=digest64(self.to_public_dict()),
            readable=True,
            observed_via="installed-inventory",
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "target": self.target,
            "capability": self.capability,
            "terms": list(self.terms),
            "source": self.source,
            "version": self.version,
            "trusted": self.trusted,
        }


@dataclass(frozen=True)
class IndexRow:
    """A file-intelligence index row: a pointer plus its own freshness state."""

    target: str
    terms: tuple[str, ...] = ()
    index_state: str = "fresh"
    observed_at: str = ""
    digest: str = ""
    source: str = "installed"

    def __post_init__(self) -> None:
        if not isinstance(self.target, str) or not self.target.strip():
            raise ResolverError("an index row must name a target")
        if any(char in self.target for char in "\n\r;|&`$<>"):
            raise ResolverError("an index target may not carry shell syntax")
        if self.index_state not in INDEX_STATES:
            raise ResolverError(f"unknown index state {self.index_state!r}")
        if self.digest and not re.fullmatch(r"[0-9a-f]{64}", self.digest):
            raise ResolverError("index digest must be 64 lowercase hex")
        if self.source not in SOURCE_CLASSES:
            raise ResolverError(f"unknown source class {self.source!r}")

    @property
    def trusted(self) -> bool:
        return self.source in TRUSTED_SOURCES


@dataclass(frozen=True)
class FileIntelligence:
    """The §5.1 file view: selected roots, freshness, and a *current* re-read.

    ``identity_of`` is the only route by which a row becomes a target — an index row
    alone is a candidate generator, never a target (§10).  ``roots`` narrows what the
    index may show; it can never widen the authority's own scope, and a row outside
    the selected roots is not even proposed.
    """

    rows: tuple[IndexRow, ...] = ()
    roots: tuple[str, ...] = ()
    identity_of: Callable[[str], TargetIdentity | None] | None = None
    coverage: str = "complete"

    def __post_init__(self) -> None:
        if not isinstance(self.rows, tuple) or any(
            not isinstance(r, IndexRow) for r in self.rows
        ):
            raise ResolverError("rows must be a tuple of IndexRow")
        if not isinstance(self.roots, tuple) or any(
            not isinstance(r, str) or not r.strip() for r in self.roots
        ):
            raise ResolverError("roots must be a tuple of selected root paths")
        if self.coverage not in ("complete", "partial", "unreadable"):
            raise ResolverError("coverage must be complete|partial|unreadable")
        if self.identity_of is not None and not callable(self.identity_of):
            raise ResolverError("identity_of must be callable")

    def in_scope(self, target: str) -> bool:
        folded = _fold(target)
        return any(
            folded == _fold(root) or folded.startswith(_fold(root) + "/")
            for root in self.roots
        )

    def candidates(self, terms: Sequence[str]) -> tuple[IndexRow, ...]:
        """Rows whose declared terms intersect ``terms`` inside the selected roots."""
        wanted = {t for t in terms if t}
        found = [
            row
            for row in self.rows
            if (wanted & set(row.terms)) and self.in_scope(row.target)
        ]
        return tuple(sorted(found, key=lambda r: (_fold(r.target), r.target)))

    def current(self, target: str) -> TargetIdentity | None:
        """A live re-read; ``None`` means it is not there (or not readable) now."""
        if self.identity_of is None:
            return None
        identity = self.identity_of(target)
        if identity is None:
            return None
        if not isinstance(identity, TargetIdentity):
            raise ResolverError("identity_of must return a TargetIdentity or None")
        if _fold(identity.target) != _fold(target):
            raise ResolverError(
                "a current identity must be for the target it was asked about; "
                "re-reading something else is how a wrong target is approved"
            )
        return identity


@dataclass(frozen=True)
class Inventory:
    """Installed-command/app rows plus the file-intelligence view they sit beside."""

    rows: tuple[InventoryRow, ...] = ()
    files: FileIntelligence = field(default_factory=FileIntelligence)

    def __post_init__(self) -> None:
        if not isinstance(self.rows, tuple) or any(
            not isinstance(r, InventoryRow) for r in self.rows
        ):
            raise ResolverError("rows must be a tuple of InventoryRow")
        if not isinstance(self.files, FileIntelligence):
            raise ResolverError("files must be a FileIntelligence view")

    def search(self, terms: Sequence[str]) -> tuple[InventoryRow, ...]:
        wanted = {t for t in terms if t}
        found: list[InventoryRow] = []
        for row in self.rows:
            keys = {row.name.lower().replace(" ", "-"), *_tokens(row.name)}
            keys.update(row.terms)
            keys.discard("")
            if wanted & keys:
                found.append(row)
        return tuple(sorted(found, key=lambda r: (r.name.lower(), _fold(r.target), r.target)))


@dataclass(frozen=True)
class Resolution:
    """The resolver's whole answer: a typed plan, or a structured refusal + evidence."""

    state: AvailabilityState
    plan: Plan | None = None
    fault: CapabilityFault | None = None
    candidates: tuple[ResolvedCandidate, ...] = ()
    objective_digest: str = ""
    inputs_digest: str = ""
    notes: tuple[str, ...] = ()
    refused_claims: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.state, AvailabilityState):
            raise ResolverError("state must be an AvailabilityState")
        if self.plan is not None and not isinstance(self.plan, Plan):
            raise ResolverError("plan must be a Plan or None")
        if self.fault is not None and not isinstance(self.fault, CapabilityFault):
            raise ResolverError("fault must be a CapabilityFault or None")
        if not isinstance(self.candidates, tuple) or any(
            not isinstance(c, ResolvedCandidate) for c in self.candidates
        ):
            raise ResolverError("candidates must be a tuple of ResolvedCandidate")
        if not isinstance(self.notes, tuple) or not isinstance(self.refused_claims, tuple):
            raise ResolverError("notes/refused_claims must be tuples")
        if self.state is AvailabilityState.AVAILABLE:
            if self.plan is None or not self.plan.executable:
                raise ResolverError("an AVAILABLE resolution carries an executable typed plan")
            if self.fault is not None:
                raise ResolverError("an AVAILABLE resolution cannot carry a refusal")
            if len(self.candidates) != 1:
                raise ResolverError(
                    "an AVAILABLE resolution must name exactly one winner; "
                    "more than one is a selection, not a resolution"
                )
        elif self.state is AvailabilityState.NEEDS_SELECTION:
            if self.fault is None or self.fault.state is not AvailabilityState.NEEDS_SELECTION:
                raise ResolverError("NEEDS_SELECTION must carry the selection fault")
            if self.plan is None or self.plan.steps:
                raise ResolverError("NEEDS_SELECTION must carry a stepless plan")
            if len(self.fault.candidates) < 2:
                raise ResolverError(
                    "NEEDS_SELECTION needs two or more tied candidates; one candidate is a decision"
                )
            if len(self.candidates) < 2:
                raise ResolverError("NEEDS_SELECTION must hand back every tied candidate")
        else:
            if self.plan is not None and self.plan.steps:
                raise ResolverError(
                    f"a {self.state.value} resolution may not carry executable steps"
                )
            if self.fault is None:
                raise ResolverError(
                    f"a {self.state.value} resolution must carry the structured fault (§13)"
                )
            if self.fault.allowed:
                raise ResolverError("an allowed state cannot be recorded as a refusal")
            if self.fault.state is not self.state:
                raise ResolverError("resolution state and fault state must agree")

    @property
    def refused(self) -> bool:
        return self.state is not AvailabilityState.AVAILABLE

    def to_public_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "objective_digest": self.objective_digest,
            "inputs_digest": self.inputs_digest,
            "plan": None if self.plan is None else self.plan.to_public_dict(),
            "fault": None if self.fault is None else self.fault.to_public_dict(),
            "candidates": [c.candidate_id for c in self.candidates],
            "notes": list(self.notes),
            "refused_claims": list(self.refused_claims),
        }


def _fault(
    state: AvailabilityState,
    capability: str,
    code: str,
    reason: str,
    next_action: str,
    message: str,
    *,
    owner: str = "HEZ",
    candidates: tuple[str, ...] = (),
    evidence: tuple[str, ...] = (),
) -> CapabilityFault:
    return CapabilityFault(
        state=state,
        capability=capability,
        code=code,
        reason=reason,
        owner=owner,
        next_action=next_action,
        message=message,
        candidates=candidates,
        evidence_refs=evidence,
    )


def _refusal(
    state: AvailabilityState,
    fault: CapabilityFault,
    request: IntentRequest,
    notes: tuple[str, ...] = (),
    candidates: tuple[ResolvedCandidate, ...] = (),
    refused_claims: tuple[str, ...] = (),
    objective_digest: str = "",
) -> Resolution:
    return Resolution(
        state=state,
        plan=compile_plan(request, (), ambiguities=(fault.code,)),
        fault=fault,
        candidates=candidates,
        objective_digest=objective_digest or digest64(request.objective),
        notes=tuple(notes),
        refused_claims=tuple(refused_claims),
    )


def _availability_gate(
    entry: RegistryEntry, *, ai_enabled: bool, offline: bool
) -> CapabilityFault | None:
    """Deterministic degradation for a disabled AI, an offline box, no device."""
    if entry.ai_required and not ai_enabled:
        return _fault(
            AvailabilityState.DISABLED,
            entry.capability,
            "HZ_AI_DISABLED",
            "the capability needs the optional AI lane and this request ran with it disabled",
            "intent.retry_with_ai",
            "That needs the AI assistant, which is switched off. A local capability can "
            "still do it exactly.",
            owner="OPERATOR",
        )
    if entry.network_required and offline:
        return _fault(
            AvailabilityState.UNAVAILABLE,
            entry.capability,
            "HZ_OFFLINE",
            "the capability needs a network and this request ran offline",
            "intent.retry_online",
            "This ran offline, so that was not attempted rather than assumed.",
        )
    if entry.device_required:
        return _fault(
            AvailabilityState.NOT_CHECKED,
            entry.capability,
            "HZ_DEVICE_NOT_CHECKED",
            "the capability needs a real device or VM this offline slice cannot observe",
            "operator.attach_device",
            "No device was observed, so this is reported as not checked, never as done.",
        )
    if entry.stage == "installed" and entry.effect is not EffectClass.READ:
        # §5.4: installed-but-never-called is not "callable" for an effect.
        return _fault(
            AvailabilityState.UNAVAILABLE,
            entry.capability,
            "HZ_NOT_YET_CALLABLE",
            f"{entry.ref} is installed but has never been exercised on this machine",
            "operator.test_capability",
            "That action has never been run here, so it will not be run blind.",
        )
    return None


def _score_entry(entry: RegistryEntry, content: tuple[str, ...]) -> int:
    """Alias coverage only, gated on the leading imperative verb.

    A fully present alias whose verb is *not* the objective's first content token is
    ignored, so an ordinary question that merely mentions a known verb ("could you
    open alpha?") is not mistaken for a directive — the same line ``li/work_intent``
    draws for goal phrases.  Same registry in, same score out: no corpus, no idf, no
    model.
    """
    if not content:
        return 0
    lead = content[0]
    best = 0
    for alias in entry.aliases:
        wanted = _content_tokens(alias)
        if not wanted or any(token not in content for token in wanted):
            continue
        if wanted[0] != lead and lead not in wanted:
            continue
        best = max(best, 3 * (len(wanted) + 1))
    return best


def _target_bonus(target: str, content: tuple[str, ...]) -> int:
    stem = _stem(target)
    return sum(3 for token in content if token not in _FILLER and token in stem)


def _file_matches(
    entry: RegistryEntry,
    content: tuple[str, ...],
    files: FileIntelligence,
    base: int,
    notes: list[str],
) -> list[ResolvedCandidate]:
    """Index rows that survive a *current* re-read, never the row alone."""
    matches: list[ResolvedCandidate] = []
    for row in files.candidates(content):
        if row.index_state not in ("fresh", "stale"):
            notes.append(f"index row {row.target} is {row.index_state}; not usable")
            continue
        identity = files.current(row.target)
        if identity is None or not identity.exists:
            notes.append(
                f"index row {row.target} ({row.index_state}) has no current target; "
                "dropped, an index row is a candidate generator only"
            )
            continue
        if not identity.readable:
            notes.append(f"current target {row.target} is not readable; dropped")
            continue
        bonus = _target_bonus(row.target, content)
        if bonus == 0:
            continue
        matches.append(
            _candidate(entry, row.target, base + bonus, identity, "file-index", content)
        )
    return matches


def _candidate(
    entry: RegistryEntry,
    target: str,
    score: int,
    identity: TargetIdentity | None,
    origin: str,
    content: tuple[str, ...],
) -> ResolvedCandidate:
    return ResolvedCandidate(
        capability=entry.capability,
        capability_version=entry.version,
        target=target,
        effect=entry.effect,
        privilege=entry.privilege,
        reversibility=entry.reversibility,
        arguments={},
        observation_checks=entry.observation_checks,
        identity=identity,
        score=score,
        matched_terms=content,
        origin=origin,
        accepted_args=entry.accepted_args,
        compensation=entry.compensation,
        idempotent=entry.idempotent,
        timeout_seconds=entry.timeout_seconds,
    )


def resolve(
    request: IntentRequest,
    registry: CapabilityRegistry,
    inventory: Inventory,
    authority: Authority | None = None,
    *,
    ai_enabled: bool = True,
    offline: bool = False,
) -> Resolution:
    """Resolve an outcome into a typed plan, a selection request, or a refusal.

    Deterministic: the same four inputs always yield a byte-identical
    :class:`Resolution`; ``inputs_digest`` records exactly what was read.
    """
    if not isinstance(request, IntentRequest):
        raise ResolverError("request must be an IntentRequest")
    if not isinstance(registry, CapabilityRegistry):
        raise ResolverError("registry must be a CapabilityRegistry")
    if not isinstance(inventory, Inventory):
        raise ResolverError("inventory must be an Inventory")
    if authority is not None and not isinstance(authority, Authority):
        raise ResolverError("authority must be an Authority or None")

    notes: list[str] = []
    parsed = parse_work_intent(request.objective)
    if parsed is not None:
        notes.append(f"goal phrase recognised by li/work_intent: {parsed['kind']}")
        if parsed.get("needs_root"):
            return _refusal(
                AvailabilityState.UNAVAILABLE,
                _fault(
                    AvailabilityState.UNAVAILABLE,
                    "intent.resolve",
                    "HZ_TARGET_ROOT_MISSING",
                    "the goal phrase names a scope without a root to act on",
                    "operator.provide_root",
                    "Tell me which location to use and it will be planned exactly.",
                    evidence=(str(parsed.get("kind") or ""),),
                ),
                request,
                notes=tuple(notes),
            )
        objective = str(parsed.get("objective") or request.objective)
    else:
        objective = request.objective

    content = _content_tokens(objective)
    if not content:
        return _refusal(
            AvailabilityState.UNAVAILABLE,
            _fault(
                AvailabilityState.UNAVAILABLE,
                "intent.resolve",
                "HZ_NO_CONTENT_TERMS",
                "the outcome carries no content term to match; nothing was guessed",
                "operator.restate_outcome",
                "I could not tell what you want done. Say the action and the target.",
            ),
            request,
        )

    inputs_digest = digest64(
        [
            request.request_id,
            objective,
            registry.digest(),
            [r.to_public_dict() for r in sorted(
                inventory.rows, key=lambda r: (r.name.lower(), _fold(r.target))
            )],
            sorted(_fold(r.target) for r in inventory.files.rows),
            inventory.files.coverage,
            None if authority is None else authority.authority_id,
            ai_enabled,
            offline,
        ]
    )
    objective_digest = digest64(objective)

    matches: list[ResolvedCandidate] = []
    refusals: list[CapabilityFault] = []
    refused_claims: list[str] = []
    app_rows = inventory.search(content)
    for row in sorted(app_rows, key=lambda r: (_fold(r.target), r.name.lower())):
        if not row.trusted:
            # Refused *by name*: the claim itself is reported, so the operator can see
            # what the retrieved content tried to grant.
            refused_claims.append(
                f"{row.name}:{row.source}"
                + (f":claims={row.capability}" if row.capability else "")
            )
            notes.append(
                f"inventory row {row.name} came from {row.source} content; kept as evidence "
                "only, never as a capability or a grant"
            )
            continue
        if row.capability:
            entry = registry.get(row.capability)
            if entry is None:
                refused_claims.append(f"{row.name}:unregistered:{row.capability}")
                notes.append(
                    f"inventory row {row.name} claims {row.capability}, which no registry "
                    "entry declares; the claim is refused and no step was planned for it"
                )
                continue
            base = _score_entry(entry, content)
            if base == 0:
                continue
            gate = _availability_gate(entry, ai_enabled=ai_enabled, offline=offline)
            if gate is not None:
                refusals.append(gate)
                notes.append(f"{entry.capability}: {gate.code}")
                continue
            matches.append(
                _candidate(
                    entry,
                    row.target,
                    base + _target_bonus(row.target, content),
                    row.identity(),
                    "inventory",
                    content,
                )
            )

    for entry in sorted(registry.entries, key=lambda e: e.capability):
        if entry.target_kind == "app":
            continue  # app capabilities arrive only through an installed inventory row
        base = _score_entry(entry, content)
        if base == 0:
            continue
        gate = _availability_gate(entry, ai_enabled=ai_enabled, offline=offline)
        if gate is not None:
            refusals.append(gate)
            notes.append(f"{entry.capability}: {gate.code}")
            continue
        if entry.target_kind == "file":
            matches.extend(_file_matches(entry, content, inventory.files, base, notes))
        else:
            ref = f"registered-app://{entry.capability}@{entry.version}"
            matches.append(
                _candidate(
                    entry,
                    ref,
                    base,
                    TargetIdentity(
                        target=ref,
                        exists=True,
                        digest=digest64(entry.to_public_dict()),
                        observed_via="capability-registry",
                    ),
                    "declared",
                    content,
                )
            )

    # ACL-first (§5.1): scope is enforced *before* ranking, so an out-of-scope row is
    # never even offered, and the authority record is left exactly as it was found.
    out_of_scope: list[str] = []
    if authority is not None:
        kept: list[ResolvedCandidate] = []
        for candidate in matches:
            if _within_granted_roots(candidate.target, authority):
                kept.append(candidate)
            else:
                out_of_scope.append(candidate.target)
        matches = kept

    if not matches:
        if out_of_scope:
            return _refusal(
                AvailabilityState.DENIED,
                _fault(
                    AvailabilityState.DENIED,
                    "intent.resolve",
                    "HZ_AUTHORITY_TARGET_OUT_OF_SCOPE",
                    "every matching target is outside the roots this authority grants",
                    "authority.grant_root",
                    "The folder that matches is outside what this task may touch, so "
                    "nothing was done to it.",
                    evidence=tuple(sorted(out_of_scope)),
                ),
                request,
                notes=tuple(notes) + ("the authority was not widened to fit the target",),
                refused_claims=tuple(refused_claims),
                objective_digest=objective_digest,
            )
        if refusals:
            lead = refusals[0]
            return _refusal(
                lead.state, lead, request,
                notes=tuple(notes), refused_claims=tuple(refused_claims),
                objective_digest=objective_digest,
            )
        code = "HZ_CAPABILITY_NOT_FOUND"
        message = "I have no registered capability for that. I did not guess a command."
        if inventory.files.coverage != "complete":
            code = "HZ_INDEX_COVERAGE_INCOMPLETE"
            message = (
                "The index did not cover everything, so I cannot say the target is absent — "
                "only that I could not confirm it."
            )
        return _refusal(
            AvailabilityState.UNAVAILABLE,
            _fault(
                AvailabilityState.UNAVAILABLE,
                "intent.resolve",
                code,
                f"no confirmed capability/target matches this outcome (index coverage "
                f"{inventory.files.coverage}); nothing was guessed",
                "operator.pick_capability",
                message,
                evidence=tuple(sorted(registry.names())),
            ),
            request,
            notes=tuple(notes),
            refused_claims=tuple(refused_claims),
            objective_digest=objective_digest,
        )

    ordered = sorted(
        matches, key=lambda c: (-c.score, c.capability, _fold(c.target))
    )
    top = ordered[0].score
    tied = [c for c in ordered if c.score == top]
    distinct = sorted({_fold(c.target) + "|" + c.capability for c in tied})
    if len(distinct) > 1:
        # Ambiguity is *detected*.  The picker never runs, in any input order.
        fault = selection_fault(
            tied[0].capability,
            [c.candidate_id for c in tied],
            f"{len(tied)} candidates tie on score {top}; §5.2 asks the operator to select",
        )
        return Resolution(
            state=AvailabilityState.NEEDS_SELECTION,
            plan=compile_plan(request, (), selection=fault),
            fault=fault,
            candidates=tuple(tied),
            objective_digest=objective_digest,
            inputs_digest=inputs_digest,
            notes=tuple(notes),
            refused_claims=tuple(refused_claims),
        )

    candidate = tied[0]
    if authority is not None and request.authority_id not in (None, authority.authority_id):
        return _refusal(
            AvailabilityState.DENIED,
            _fault(
                AvailabilityState.DENIED,
                candidate.capability,
                "HZ_AUTHORITY_MISMATCH",
                "the request names an authority id other than the resolved record; an action "
                "may not invent an authority (§4.1)",
                "authority.rebind",
                "That request pointed at a different permission record, so it was refused.",
            ),
            request,
            notes=tuple(notes),
            refused_claims=tuple(refused_claims),
            objective_digest=objective_digest,
        )

    try:
        plan = compile_plan(request, (candidate,))
    except PlannerError as exc:
        return _refusal(
            AvailabilityState.UNAVAILABLE,
            _fault(
                AvailabilityState.UNAVAILABLE,
                candidate.capability,
                "HZ_PLAN_COMPILE_REFUSED",
                f"the typed step was refused rather than loosened: {exc}",
                "operator.review_plan",
                "That could not be turned into a safe typed step.",
            ),
            request,
            notes=tuple(notes),
            refused_claims=tuple(refused_claims),
            objective_digest=objective_digest,
        )

    # The capability *grant* is deliberately not checked here.  Policy is enforced in
    # the broker and adapters (§4.1), and a denial there has to reach a receipt; the
    # resolver's authority role is scope and identity — it may not invent either.
    return Resolution(
        state=AvailabilityState.AVAILABLE,
        plan=plan,
        candidates=(candidate,),
        objective_digest=objective_digest,
        inputs_digest=inputs_digest,
        notes=tuple(notes),
        refused_claims=tuple(refused_claims),
    )
