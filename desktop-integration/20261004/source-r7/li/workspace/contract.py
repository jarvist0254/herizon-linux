"""OS-neutral semantic workspace query contract — ARCHITECTURE.md §7, HZ-062.

One platform-neutral query contract across filename/path, metadata, content, OCR,
embeddings, applications, settings and registered actions (§7), with per-facet state on
the §5.5 ladder and an explicit partial-read accounting (§5.4: *"Partial reads
distinguish unreadable/skipped/stale entries.  Do not turn any of these into 'done.'"*).

This module is the *vocabulary* of the area: refs, query, candidate, facet outcome, hit
and result.  The gate is :mod:`li.workspace.acl`, the clock is
:mod:`li.workspace.freshness`, the OCR adapter is :mod:`li.workspace.ocr`, the
deterministic exact fallback is :mod:`li.workspace.fallback`, and the service that
enforces the *order* (scope → rank → fall back) is ``li.workspace``.

Dependency direction inside the lane (nothing imports back up)::

    li/workspace/freshness.py            -> li/hz/*
    li/workspace/contract.py             -> freshness, li/hz/*
    li/workspace/{acl,fallback,ocr}.py   -> contract, freshness, li/hz/*
    li/workspace/__init__.py             -> all of the above   (SemanticWorkspace)

OS-neutrality by construction (ARCHITECTURE §13 #12: "the semantic workspace must stay
OS-neutral (no Windows drive/UNC path, registry, or native-API assumptions in the shared
query contract)"):

* nothing here imports ``winreg``, ``ctypes``, ``msvcrt``, ``socket``, ``platform`` or
  any ``li.capabilities`` Windows probe.  ``li/workspace/__init__.py`` keeps that true
  for the whole package by importing platform adapters *inside* their functions;
* a path is never probed for a drive letter or a UNC prefix by string matching.  It is
  handed to :class:`pathlib.PureWindowsPath` / :class:`pathlib.PurePosixPath` -- the two
  *pure* parsers of the standard library, available and behaving identically on every
  OS.  They are used instead of ``Path`` on purpose: ``Path`` resolves against the
  *host*, and "correct on the OS I built it on" is precisely the assumption §13 #12
  forbids in a shared contract;
* a parsed anchor (``''``, ``'c:'``, ``'//server/share'``) becomes an **opaque volume
  token**: casefolded, never shape-tested.  So a Windows-style and a POSIX-style
  spelling of one location canonicalise to the same :class:`Ref` (normalized, not
  rejected), and a matched hit is addressed as a registered reference
  (``docs://documents/alpha.txt``) -- the shape ``li.hz.plan._TARGET_RE`` already
  accepts -- so a plan compiled from a hit carries neither platform's spelling.

Documented trade-off: because the contract folds ``\\`` and ``/`` to one separator (that
is what makes the two spellings comparable), a POSIX filename that literally contains a
backslash normalizes differently here than under ``Path``.  The fallback compares
*normalized* paths, so folding is the cheaper lie; the ``location`` an adapter reopens is
always the forward-slash form.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Callable, Iterable, Mapping, Sequence

from li.hz.availability import (
    NON_SUCCESS_STATES,
    OWNERS,
    AvailabilityState,
    CapabilityFault,
)
from li.hz.envelope import EvidenceRef
from li.hz.values import (
    BusinessValueError,
    canonical_digest,
    canonical_json,
    parse_iso8601_utc,
)
from li.workspace.freshness import (
    TRUST_LEVELS,
    DEFAULT_MAX_AGE_SECONDS,
    Freshness,
    IndexState,
)

#: The eight facets §7 names.  The tuple order is also the canonical order every
#: deterministic sort in the lane uses, so no result depends on dict or set iteration.
FACETS: tuple[str, ...] = (
    "filename",
    "metadata",
    "content",
    "ocr",
    "embeddings",
    "apps",
    "settings",
    "actions",
)
FACET_SET: frozenset[str] = frozenset(FACETS)
_FACET_RANK: dict[str, int] = {name: index for index, name in enumerate(FACETS)}


def facet_rank(name: str) -> int:
    """Canonical position of a facet in :data:`FACETS` (unknown facets sort last).

    Every tie-break in the lane goes through this instead of comparing floats or
    insertion order, which is what makes a result reproducible across runs.
    """
    return _FACET_RANK.get(name, len(FACETS))


#: ``li.hz.plan`` validates a registered reference as ``[a-z0-9][a-z0-9._-]{0,63}://...``,
#: so the same charset is required here: a ref this contract emits is accepted by the
#: planner unchanged.  A Windows drive letter is upper-case and cannot be read as a root
#: id -- and nothing here tests for one anyway.
_ROOT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SCHEME_SEP = "://"

OBJ_TYPES: tuple[str, ...] = ("file", "dir", "app", "setting", "action")
CLASSIFICATIONS: tuple[str, ...] = ("public", "internal", "secret")
REF_KINDS: tuple[str, ...] = ("registered", "rooted", "relative")
STATUSES: tuple[str, ...] = ("COMPLETE", "PARTIAL", "REFUSED")

#: ``.`` and ``..`` are refused, not silently resolved: rewriting ``..`` away would move
#: a target across an authority boundary while keeping the caller's spelling.
_UNSAFE_COMPONENTS = frozenset({"", ".", ".."})

#: Generation marker for a record read live (the exact fallback, a fresh listing).  It is
#: not an index, and it does not claim to be one -- but the record *is* current.
LIVE_GENERATION = "live"


class WorkspaceContractError(ValueError):
    """A query, ref or result that cannot be built without lying about its state."""


def canonical_stamp(value: str) -> str:
    """One timestamp form everywhere: UTC with a ``Z`` suffix, no offset drift.

    A hit's own stamp, its :class:`~li.hz.envelope.EvidenceRef` stamp and the freshness
    record's stamp are compared for equality below, so they must be the *same string* --
    two spellings of one instant would otherwise fail a correct hit.
    """
    try:
        parsed = parse_iso8601_utc(value)
    except BusinessValueError as exc:
        raise WorkspaceContractError(f"unparsable timestamp: {value!r}") from exc
    return parsed.isoformat().replace("+00:00", "Z")


def _as_text(raw: object) -> str:
    """Accept ``str``, any ``os.PathLike`` and any ``PurePath``; nothing else.

    This is the PathLike abstraction §7's platform-neutral contract needs: an adapter may
    hand a pathlib object of whichever flavour its platform speaks and the contract reads
    it through ``os.fspath`` without asking which OS it is on.
    """
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (PurePosixPath, PureWindowsPath)):
        return str(raw)
    try:
        path = os.fspath(raw)
    except TypeError:
        raise WorkspaceContractError(
            f"target must be str, PurePath or os.PathLike, got {type(raw).__name__}"
        ) from None
    if isinstance(path, bytes):
        path = path.decode("utf-8", "surrogateescape")
    return path


def _volume_of(anchor: str) -> str:
    """Opaque, casefolded volume token for a parser-reported anchor. Shape-blind."""
    return anchor.replace("\\", "/").rstrip("/").casefold()


def normalize_target(raw: object) -> tuple[str, tuple[str, ...], bool]:
    """Split any path-shaped input into ``(volume, components, anchored)``.

    Host-independent and deterministic: separators and ``.`` are folded by the pure
    parser, an anchored input keeps its anchor as an opaque token, and an unsafe
    component (``..``, empty, a control character, a ``:`` inside a component) is
    refused rather than normalized into something grantable.
    """
    text = _as_text(raw).strip()
    if not text:
        raise WorkspaceContractError("target is empty")
    if "\x00" in text or any(ord(ch) < 32 for ch in text):
        raise WorkspaceContractError("target contains a control character")
    win = PureWindowsPath(text)
    if win.anchor:
        volume = _volume_of(win.anchor)
        body: tuple[str, ...] = tuple(win.parts[1:])
    else:
        volume = ""
        body = tuple(win.parts)
    if not body:
        raise WorkspaceContractError(f"target {text!r} names no location")
    for component in body:
        if component in _UNSAFE_COMPONENTS:
            raise WorkspaceContractError(f"target {text!r} has an unsafe component")
        if ":" in component:
            raise WorkspaceContractError(
                f"target {text!r} embeds a scheme/alternate-data separator in a component"
            )
    return volume, body, bool(win.anchor)


@dataclass(frozen=True)
class Ref:
    """A location in the workspace, in whichever spelling it arrived.

    ``root_id`` is set when the location resolved under a *declared* root (or was given
    as a registered reference); that identity is what the ACL gate, the namespace rules
    and the action plan all match on.  ``volume`` is an opaque token carried so an
    adapter can reopen the location, never as a test for "is this Windows".
    """

    kind: str
    parts: tuple[str, ...]
    root_id: str = ""
    volume: str = ""
    root_parts: tuple[str, ...] = ()
    anchored: bool = False

    def __post_init__(self) -> None:
        if self.kind not in REF_KINDS:
            raise WorkspaceContractError(f"kind must be one of {REF_KINDS}")
        if self.root_id and not _ROOT_ID_RE.match(self.root_id):
            raise WorkspaceContractError(f"invalid root id {self.root_id!r}")
        if not self.parts:
            raise WorkspaceContractError("a ref must name at least one component")
        if any(component in _UNSAFE_COMPONENTS for component in self.parts):
            raise WorkspaceContractError("a ref component is unsafe")
        if self.kind == "registered":
            if len(self.parts) < len(self.root_parts):
                raise WorkspaceContractError("ref is shorter than its own root")
            if self.root_parts and self.parts[: len(self.root_parts)] != self.root_parts:
                raise WorkspaceContractError(
                    "a registered ref keeps the root's components so it can be reopened"
                )
        elif self.root_parts:
            raise WorkspaceContractError("only a registered ref carries root components")

    # --- forms ---------------------------------------------------------------

    @property
    def relative(self) -> str:
        """Forward-slash form relative to the declared root (raw form when unregistered)."""
        if self.kind == "registered":
            return "/".join(self.parts[len(self.root_parts) :])
        return "/".join(self.parts)

    @property
    def location(self) -> str:
        """Where an adapter reopens the target, normalized, forward slashes only."""
        joined = "/".join(self.parts)
        if not self.anchored:
            return joined
        return f"{self.volume}/{joined}" if self.volume else f"/{joined}"

    @property
    def wire(self) -> str:
        """Canonical identity of the ref: registered when a root id is known."""
        if self.root_id:
            return f"{self.root_id}{_SCHEME_SEP}{self.relative}"
        return self.location

    @property
    def name(self) -> str:
        return self.parts[-1]

    @property
    def fold(self) -> str:
        """Case-insensitive identity for comparison; display keeps the original case."""
        return self.wire.casefold()

    @property
    def namespace(self) -> tuple[str, ...]:
        """Casefolded directory components *inside* the root, outermost first."""
        return self.namespace_all[:-1]

    @property
    def namespace_all(self) -> tuple[str, ...]:
        """Casefolded root-relative components, including the leaf name."""
        if self.kind == "registered":
            body = self.parts[len(self.root_parts) :]
        else:
            body = self.parts
        return tuple(component.casefold() for component in body)

    def is_within(self, other: "Ref") -> bool:
        """Scope self-evidence; components compare case-insensitively by design."""
        mine = (self.root_id.casefold(), self.volume, *(c.casefold() for c in self.parts))
        theirs = (other.root_id.casefold(), other.volume, *(c.casefold() for c in other.parts))
        return mine[: len(theirs)] == theirs

    def to_public_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "root_id": self.root_id, "path": self.wire}


def root_map(
    roots: Mapping[str, str] | Sequence[str] | None,
) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Validate/normalize a ``root_id -> location`` mapping (order independent).

    Exposed because :class:`li.workspace.acl.AclScope` and the query builder must agree
    on exactly one spelling of "which roots exist"; a second parser would be a second
    chance to disagree about whether ``C:\\a`` and ``c:/a`` are the same place.
    """
    out: dict[str, tuple[str, tuple[str, ...]]] = {}
    if roots is None:
        return out
    items: Iterable[tuple[str, str]]
    if isinstance(roots, Mapping):
        items = roots.items()
    else:
        items = ((entry, entry) for entry in roots)
    for raw_id, location in items:
        root_id = str(raw_id)
        if not _ROOT_ID_RE.match(root_id):
            raise WorkspaceContractError(
                f"root id {root_id!r} must match {_ROOT_ID_RE.pattern}"
            )
        volume, parts, anchored = normalize_target(location)
        if not anchored:
            raise WorkspaceContractError(f"root {root_id!r} must be an absolute location")
        out[root_id] = (volume, parts)
    return out


def parse_ref(
    raw: object,
    *,
    roots: Mapping[str, str] | Sequence[str] | None = None,
) -> Ref:
    """Turn any spelling into a :class:`Ref`, resolving it against declared roots.

    Accepted spellings: a registered reference (``docs://documents/alpha.txt``), an
    absolute POSIX path, an absolute Windows or UNC path, a relative path in either
    separator style, and any ``PurePath``/``os.PathLike``.  Nothing is rejected for
    *style* -- normalizing style is the contract's job.  What is refused is an unsafe
    component (see :func:`normalize_target`).
    """
    text = _as_text(raw).strip()
    declared = root_map(roots)
    scheme, sep, rest = text.partition(_SCHEME_SEP)
    if sep and _ROOT_ID_RE.match(scheme):
        volume, parts, anchored = normalize_target(rest)
        if anchored or volume:
            raise WorkspaceContractError(
                f"registered reference {text!r} must be root-relative, not absolute"
            )
        grant = declared.get(scheme)
        if grant is None:
            # Known by id, no location declared yet: still a registered ref, still
            # scopeable, and not reopenable -- so re-verification fails closed.
            return Ref(kind="registered", parts=parts, root_id=scheme)
        return Ref(
            kind="registered",
            parts=grant[1] + parts,
            root_id=scheme,
            volume=grant[0],
            root_parts=grant[1],
            anchored=True,
        )
    volume, parts, anchored = normalize_target(text)
    if not anchored:
        return Ref(kind="relative", parts=parts)
    best: tuple[int, str] | None = None
    for root_id, (root_volume, root_parts) in declared.items():
        if root_volume != volume:
            continue
        folded = tuple(component.casefold() for component in parts)
        folded_root = tuple(component.casefold() for component in root_parts)
        if folded[: len(folded_root)] != folded_root:
            continue
        if best is None or len(folded_root) > best[0] or (
            len(folded_root) == best[0] and root_id < best[1]
        ):
            best = (len(folded_root), root_id)
    if best is None:
        return Ref(kind="rooted", parts=parts, volume=volume, anchored=True)
    root_id = best[1]
    root_volume, root_parts = declared[root_id]
    return Ref(
        kind="registered",
        parts=parts,
        root_id=root_id,
        volume=root_volume,
        root_parts=root_parts,
        anchored=True,
    )


@dataclass(frozen=True)
class WorkspaceQuery:
    """One request across the facets: frozen, canonical, serialisable.

    ``facets`` is stored in canonical :data:`FACETS` order, so two callers asking the
    same question in a different order get the same digest -- and the same result.
    """

    query_id: str
    text: str
    facets: tuple[str, ...] = FACETS
    roots: tuple[str, ...] = ()
    targets: tuple[Ref, ...] = ()
    limit: int = 20
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS
    require_fresh: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.query_id, str) or not self.query_id.strip():
            raise WorkspaceContractError("query_id is required")
        if not isinstance(self.text, str) or not self.text.strip():
            raise WorkspaceContractError("text is required")
        if len(self.text) > 4000:
            raise WorkspaceContractError("text exceeds the 4000 character bound")
        facets = tuple(self.facets)
        if len(facets) != len(set(facets)):
            raise WorkspaceContractError("facets must be unique")
        for facet in facets:
            if facet not in FACET_SET:
                raise WorkspaceContractError(
                    f"unknown facet {facet!r}; the contract has {FACETS}"
                )
        if not facets:
            raise WorkspaceContractError("a query must ask at least one facet")
        object.__setattr__(
            self, "facets", tuple(sorted(facets, key=lambda name: _FACET_RANK[name]))
        )
        if not isinstance(self.roots, tuple) or any(
            not _ROOT_ID_RE.match(str(root)) for root in self.roots
        ):
            raise WorkspaceContractError("roots must be a tuple of valid root ids")
        object.__setattr__(self, "roots", tuple(sorted(set(self.roots))))
        if not isinstance(self.targets, tuple) or any(
            not isinstance(target, Ref) for target in self.targets
        ):
            raise WorkspaceContractError("targets must be a tuple of Ref")
        if isinstance(self.limit, bool) or not isinstance(self.limit, int):
            raise WorkspaceContractError("limit must be int")
        if not 1 <= self.limit <= 500:
            raise WorkspaceContractError("limit must be in 1..500")
        if isinstance(self.max_age_seconds, bool) or not isinstance(
            self.max_age_seconds, int
        ):
            raise WorkspaceContractError("max_age_seconds must be int")
        if self.max_age_seconds < 0:
            raise WorkspaceContractError("max_age_seconds must not be negative")
        if type(self.require_fresh) is not bool:
            raise WorkspaceContractError("require_fresh must be bool")
        object.__setattr__(self, "query_id", self.query_id.strip())
        object.__setattr__(self, "text", " ".join(self.text.split()))

    @classmethod
    def build(
        cls,
        query_id: str,
        text: str,
        *,
        facets: Iterable[str] | None = None,
        roots: Iterable[str] | None = None,
        targets: Iterable[object] | None = None,
        granted_roots: Mapping[str, str] | Sequence[str] | None = None,
        **kw: object,
    ) -> "WorkspaceQuery":
        """The only supported way to put a path in a query.

        Targets are normalized through :func:`parse_ref` here rather than stored as
        strings, because a raw string field is a field where a platform spelling survives
        into a digest.
        """
        return cls(
            query_id=query_id,
            text=text,
            facets=FACETS if facets is None else tuple(facets),
            roots=() if roots is None else tuple(roots),
            targets=()
            if targets is None
            else tuple(parse_ref(target, roots=granted_roots) for target in targets),
            **kw,  # type: ignore[arg-type]
        )

    def digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "query_id": self.query_id,
            "text": self.text,
            "facets": list(self.facets),
            "roots": list(self.roots),
            "targets": [target.to_public_dict() for target in self.targets],
            "limit": self.limit,
            "max_age_seconds": self.max_age_seconds,
            "require_fresh": self.require_fresh,
        }

    def canonical(self) -> str:
        return canonical_json(self.to_public_dict())


@dataclass(frozen=True)
class Candidate:
    """One record a facet backend could offer, before any scope decision.

    A candidate is *not* a result: nothing here has been ranked, filtered or shown to a
    caller.  ``secret_values`` lists literals the backend knows are credentials, so the
    ACL layer can prove a refusal also discloses nothing.
    """

    ref: Ref
    facet: str
    obj_type: str
    label: str
    terms: tuple[str, ...] = ()
    excerpt: str = ""
    digest: str = ""
    observed_at: str | None = None
    index_generation: str | None = LIVE_GENERATION
    classification: str = "internal"
    provenance_source: str = "observed"
    trust: str = "trusted"
    secret_values: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.facet not in FACET_SET:
            raise WorkspaceContractError(f"unknown facet {self.facet!r}")
        if not isinstance(self.ref, Ref):
            raise WorkspaceContractError("candidate ref must be a Ref")
        if self.obj_type not in OBJ_TYPES:
            raise WorkspaceContractError(f"obj_type must be one of {OBJ_TYPES}")
        if self.classification not in CLASSIFICATIONS:
            raise WorkspaceContractError(f"classification must be one of {CLASSIFICATIONS}")
        if self.provenance_source not in ("observed", "derived", "retrieved", "predicted"):
            raise WorkspaceContractError("provenance_source must be a recognised source")
        if self.trust not in TRUST_LEVELS:
            raise WorkspaceContractError(f"trust must be one of {TRUST_LEVELS}")
        if self.digest and not self.digest.startswith("sha256:"):
            raise WorkspaceContractError("digest must be sha256-prefixed")
        if self.observed_at is not None:
            parse_iso8601_utc(self.observed_at)
        if not isinstance(self.terms, tuple) or any(
            not isinstance(term, str) for term in self.terms
        ):
            raise WorkspaceContractError("terms must be a tuple of str")
        if not isinstance(self.secret_values, tuple) or any(
            not isinstance(value, str) or not value for value in self.secret_values
        ):
            raise WorkspaceContractError("secret_values must be a tuple of non-empty str")
        if not self.label.strip():
            raise WorkspaceContractError("label is required")

    @property
    def key(self) -> str:
        """Stable identity for a ranking spy: never a Python ``id()``."""
        return f"{self.facet}|{self.ref.wire}|{self.digest or self.label.casefold()}"


@dataclass(frozen=True)
class FacetOutcome:
    """What one facet backend returned for one query, honestly labelled.

    The invariant that makes §5.4 enforceable at construction time: a facet that did not
    run (``UNAVAILABLE``/``DENIED``/``DISABLED``/``NOT_CHECKED``/``NEEDS_SELECTION``)
    carries **no** candidates and must carry a code.  It may not report "nothing matched",
    and it may not smuggle candidates in beside a refusal.
    """

    facet: str
    state: AvailabilityState = AvailabilityState.AVAILABLE
    candidates: tuple[Candidate, ...] = ()
    code: str = ""
    reason: str = ""
    #: References this facet could not read, and references it deliberately did not read.
    #: Named rather than counted so the result can report *entries* instead of
    #: facet-by-entry pairs: one unreadable file seen by three facets is one unreadable
    #: entry, not three, and never zero (§5.4).
    unread_refs: tuple[str, ...] = ()
    skipped_refs: tuple[str, ...] = ()
    owner: str = "HEZ"
    next_action: str = "operator.review"

    def __post_init__(self) -> None:
        if self.facet not in FACET_SET:
            raise WorkspaceContractError(f"unknown facet {self.facet!r}")
        if not isinstance(self.state, AvailabilityState):
            raise WorkspaceContractError("state must be an AvailabilityState")
        candidates = tuple(self.candidates)
        if any(not isinstance(candidate, Candidate) for candidate in candidates):
            raise WorkspaceContractError("candidates must be a tuple of Candidate")
        for candidate in candidates:
            if candidate.facet != self.facet:
                raise WorkspaceContractError(
                    f"facet {self.facet} returned a {candidate.facet} candidate"
                )
        for name in ("unread_refs", "skipped_refs"):
            refs = tuple(getattr(self, name))
            if any(not isinstance(ref, str) or not ref.strip() for ref in refs):
                raise WorkspaceContractError(f"{name} must be a tuple of non-empty str")
            object.__setattr__(self, name, refs)
        if self.state.value in NON_SUCCESS_STATES:
            if not self.code.strip():
                raise WorkspaceContractError(
                    f"{self.state.value} needs a structured code (§5.5)"
                )
            if candidates:
                raise WorkspaceContractError(
                    f"a {self.state.value} facet may not return candidates"
                )
        if self.owner not in OWNERS:
            raise WorkspaceContractError(f"owner must be one of {sorted(OWNERS)}")
        if not isinstance(self.next_action, str) or not self.next_action.strip():
            raise WorkspaceContractError("next_action is required")
        object.__setattr__(self, "code", self.code.strip().upper())
        object.__setattr__(self, "candidates", candidates)

    @property
    def unreadable(self) -> int:
        return len(set(self.unread_refs))

    @property
    def skipped(self) -> int:
        return len(set(self.skipped_refs))

    @property
    def conclusive(self) -> bool:
        """True only when an empty candidate list genuinely means "nothing matched"."""
        return (
            self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)
            and not self.unread_refs
            and not self.skipped_refs
        )

    def fault(self) -> CapabilityFault | None:
        if self.state.value not in NON_SUCCESS_STATES:
            return None
        return CapabilityFault(
            state=self.state,
            capability=f"workspace.{self.facet}",
            code=self.code,
            reason=self.reason or f"the {self.facet} facet is {self.state.value}",
            owner=self.owner,
            next_action=self.next_action,
            message=f"The {self.facet} search could not be completed.",
        )

    def report(self, *, returned: int, denied: int = 0) -> "FacetReport":
        """The caller-facing view: state and counts, never the candidate pool.

        A report is a *count*, deliberately.  Carrying the candidates (or the refused
        references) into the object a caller logs, prints or ships is how a denied
        namespace gets disclosed by the accounting instead of by the search.
        """
        return FacetReport(
            facet=self.facet,
            state=self.state,
            code=self.code,
            reason=self.reason,
            candidate_count=len(self.candidates),
            returned=returned,
            denied=denied,
            unreadable=self.unreadable,
            skipped=self.skipped,
            owner=self.owner,
            next_action=self.next_action,
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "facet": self.facet,
            "state": self.state.value,
            "code": self.code,
            "reason": self.reason,
            "candidates": len(self.candidates),
            "unreadable": self.unreadable,
            "skipped": self.skipped,
            "owner": self.owner,
            "next_action": self.next_action,
            "conclusive": self.conclusive,
        }


@dataclass(frozen=True)
class FacetReport:
    """Per-facet §5.5 state plus counts, as disclosed to the caller (§5.4)."""

    facet: str
    state: AvailabilityState
    code: str = ""
    reason: str = ""
    candidate_count: int = 0
    returned: int = 0
    denied: int = 0
    unreadable: int = 0
    skipped: int = 0
    owner: str = "HEZ"
    next_action: str = "operator.review"

    def __post_init__(self) -> None:
        if self.facet not in FACET_SET:
            raise WorkspaceContractError(f"unknown facet {self.facet!r}")
        if not isinstance(self.state, AvailabilityState):
            raise WorkspaceContractError("state must be an AvailabilityState")
        for name in (
            "candidate_count",
            "returned",
            "denied",
            "unreadable",
            "skipped",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise WorkspaceContractError(f"{name} must be a non-negative int")
        if self.state.value in NON_SUCCESS_STATES:
            if not self.code.strip():
                raise WorkspaceContractError(
                    f"{self.state.value} needs a structured code (§5.5)"
                )
            if self.candidate_count or self.returned:
                raise WorkspaceContractError(
                    f"a {self.state.value} facet may not report candidates"
                )
        if self.owner not in OWNERS:
            raise WorkspaceContractError(f"owner must be one of {sorted(OWNERS)}")
        object.__setattr__(self, "code", self.code.strip().upper())

    @property
    def conclusive(self) -> bool:
        return (
            self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)
            and self.unreadable == 0
            and self.skipped == 0
        )

    @property
    def candidates(self) -> int:
        """Read-only alias: a report discloses a count, never a candidate."""
        return self.candidate_count

    def fault(self) -> CapabilityFault | None:
        if self.state.value not in NON_SUCCESS_STATES:
            return None
        return CapabilityFault(
            state=self.state,
            capability=f"workspace.{self.facet}",
            code=self.code,
            reason=self.reason or f"the {self.facet} facet is {self.state.value}",
            owner=self.owner,
            next_action=self.next_action,
            message=f"The {self.facet} search could not be completed.",
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "facet": self.facet,
            "state": self.state.value,
            "code": self.code,
            "reason": self.reason,
            "candidates": self.candidate_count,
            "returned": self.returned,
            # A count of refusals only: naming *which* reference was refused would itself
            # disclose the denied namespace it lives in.
            "denied": self.denied,
            "unreadable": self.unreadable,
            "skipped": self.skipped,
            "owner": self.owner,
            "next_action": self.next_action,
            "conclusive": self.conclusive,
        }


@dataclass(frozen=True)
class WorkspaceHit:
    """One result, carrying the §7 provenance/freshness/index-state disclosure.

    ``source`` is the facet that produced it and ``provenance`` is the lane's own
    :class:`li.hz.envelope.EvidenceRef`, so a hit cites exactly the way a head does.  The
    flattened ``index_state``/``freshness``/``observed_at``/``digest``/``trust`` fields are
    *checked against* ``provenance`` here: a hit whose digest differs from the evidence it
    cites cannot be built, which closes the route where an aged index digest is laundered
    into a fresh-looking answer.
    """

    ref: Ref
    source: str
    provenance: EvidenceRef
    index_state: IndexState
    freshness: Freshness
    observed_at: str
    digest: str
    trust: str
    label: str
    excerpt: str = ""
    score: float = 0.0
    exact: bool = False

    def __post_init__(self) -> None:
        if self.source not in FACET_SET:
            raise WorkspaceContractError("source must be one of the eight facets")
        object.__setattr__(self, "observed_at", canonical_stamp(self.observed_at))
        if not isinstance(self.provenance, EvidenceRef):
            raise WorkspaceContractError("provenance must be an EvidenceRef")
        if not isinstance(self.index_state, IndexState):
            raise WorkspaceContractError("index_state must be an IndexState")
        if not isinstance(self.freshness, Freshness):
            raise WorkspaceContractError("freshness must be a Freshness")
        if self.digest != self.provenance.digest:
            raise WorkspaceContractError("digest must equal the provenance digest")
        if self.trust != self.provenance.trust:
            raise WorkspaceContractError("trust must equal the provenance trust")
        if self.observed_at != self.provenance.observed_at:
            raise WorkspaceContractError("observed_at must equal the provenance observed_at")
        if self.freshness.state is IndexState.FRESH and self.index_state is not IndexState.FRESH:
            raise WorkspaceContractError(
                "a hit may not report a fresher record than the index it came from "
                "(anti-laundering rule: stale index => never a fresh-looking answer)"
            )
        if isinstance(self.score, bool) or not isinstance(self.score, (int, float)):
            raise WorkspaceContractError("score must be numeric")
        if type(self.exact) is not bool:
            raise WorkspaceContractError("exact must be bool")
        parse_iso8601_utc(self.observed_at)
        if not self.label.strip():
            raise WorkspaceContractError("label is required")

    # --- the only two questions an effecting caller may ask ------------------

    @property
    def stale(self) -> bool:
        """True when this hit may not be trusted as current (§7)."""
        return self.freshness.stale or self.index_state is not IndexState.FRESH

    @property
    def usable_for_action(self) -> bool:
        """``not stale and trust == 'trusted'`` (§7), with the index folded in."""
        return self.freshness.usable_for_action and not self.stale

    @property
    def candidate_only(self) -> bool:
        return not self.usable_for_action

    def action_fault(self) -> CapabilityFault | None:
        """The structured reason this hit may not drive an effect, or ``None``."""
        if self.usable_for_action:
            return None
        existing = self.freshness.fault(self.ref.wire)
        if existing is not None:
            return existing
        return CapabilityFault(
            state=AvailabilityState.DEGRADED,
            capability="workspace.search",
            code="HZ_WORKSPACE_INDEX_STALE",
            reason=f"the {self.source} index generation is {self.index_state.value}",
            owner="HEZ",
            next_action="index.rebuild",
            message="That match came from an out-of-date index; it is a lead, not a fact.",
            evidence_refs=(self.ref.wire,),
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "ref": self.ref.to_public_dict(),
            "source": self.source,
            "label": self.label,
            "excerpt": self.excerpt,
            "provenance": {
                "ref": self.provenance.ref,
                "source": self.provenance.source,
                "digest": self.provenance.digest,
                "observed_at": self.provenance.observed_at,
                "trust": self.provenance.trust,
            },
            "index_state": self.index_state.value,
            "freshness": self.freshness.to_public_dict(),
            "observed_at": self.observed_at,
            "digest": self.digest,
            "trust": self.trust,
            "score": self.score,
            "exact": self.exact,
            "usable_for_action": self.usable_for_action,
        }


#: ``scorer(candidate, query) -> float``.  Ranking only ever sees permitted candidates.
Scorer = Callable[[Candidate, WorkspaceQuery], float]


@dataclass(frozen=True)
class WorkspaceResult:
    """The result object: hits plus everything §5.4 requires about a partial read."""

    query_id: str
    query_digest: str
    status: str
    hits: tuple[WorkspaceHit, ...] = ()
    facet_reports: tuple[FacetReport, ...] = ()
    denied: int = 0
    denied_by: tuple[tuple[str, int], ...] = ()
    unreadable: int = 0
    skipped: int = 0
    stale: int = 0
    unknown_index: int = 0
    index_state: IndexState = IndexState.UNKNOWN
    exact_fallback_used: bool = False
    exact_fallback_only: bool = False
    fallback_reason: str = ""
    truncated: bool = False

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise WorkspaceContractError(f"status must be one of {STATUSES}")
        hits = tuple(self.hits)
        if any(not isinstance(hit, WorkspaceHit) for hit in hits):
            raise WorkspaceContractError("hits must be a tuple of WorkspaceHit")
        reports = tuple(self.facet_reports)
        if any(not isinstance(report, FacetReport) for report in reports):
            raise WorkspaceContractError("facet_reports must be a tuple of FacetReport")
        facets = [report.facet for report in reports]
        if len(facets) != len(set(facets)):
            raise WorkspaceContractError("one report per facet, no duplicates")
        keys = [(hit.ref.wire, hit.source, hit.digest, hit.exact) for hit in hits]
        if len(keys) != len(set(keys)):
            raise WorkspaceContractError("duplicate hit in result")
        for name in ("denied", "unreadable", "skipped", "stale", "unknown_index"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise WorkspaceContractError(f"{name} must be a non-negative int")
        if not isinstance(self.index_state, IndexState):
            raise WorkspaceContractError("index_state must be an IndexState")
        for name in ("exact_fallback_used", "exact_fallback_only", "truncated"):
            if type(getattr(self, name)) is not bool:
                raise WorkspaceContractError(f"{name} must be bool")
        partial = self._partial_reasons()
        if self.status == "COMPLETE" and partial:
            raise WorkspaceContractError(
                "a result with unreadable/skipped/stale/denied entries or a non-success "
                f"facet may not claim COMPLETE (§5.4): {partial}"
            )
        if self.status == "PARTIAL" and not partial:
            raise WorkspaceContractError("PARTIAL needs at least one partial entry")
        if self.status == "REFUSED" and hits:
            raise WorkspaceContractError("REFUSED carries no hits")
        object.__setattr__(self, "hits", hits)
        object.__setattr__(self, "facet_reports", reports)
        object.__setattr__(
            self,
            "denied_by",
            tuple(sorted(((str(name), int(count)) for name, count in self.denied_by))),
        )

    def _partial_reasons(self) -> tuple[str, ...]:
        """Every reason this read cannot be called done (§5.4)."""
        reasons: list[str] = []
        for report in self.facet_reports:
            if report.state.value in NON_SUCCESS_STATES:
                reasons.append(f"facet:{report.facet}={report.state.value}")
            elif report.state is AvailabilityState.DEGRADED:
                reasons.append(f"facet:{report.facet}=DEGRADED")
            if report.unreadable:
                reasons.append(f"facet_unreadable:{report.facet}={report.unreadable}")
            if report.skipped:
                reasons.append(f"facet_skipped:{report.facet}={report.skipped}")
            if report.denied:
                reasons.append(f"facet_denied:{report.facet}={report.denied}")
        for name in ("unreadable", "skipped", "stale", "denied", "unknown_index"):
            value = getattr(self, name)
            if value:
                reasons.append(f"{name}={value}")
        if self.truncated:
            reasons.append("truncated")
        return tuple(reasons)

    @property
    def complete(self) -> bool:
        return self.status == "COMPLETE"

    @property
    def partial_reasons(self) -> tuple[str, ...]:
        return self._partial_reasons()

    @property
    def usable_hits(self) -> tuple[WorkspaceHit, ...]:
        return tuple(hit for hit in self.hits if hit.usable_for_action)

    @property
    def candidate_only_hits(self) -> tuple[WorkspaceHit, ...]:
        return tuple(hit for hit in self.hits if not hit.usable_for_action)

    def facet(self, name: str) -> FacetReport | None:
        for report in self.facet_reports:
            if report.facet == name:
                return report
        return None

    def faults(self) -> tuple[CapabilityFault, ...]:
        out: list[CapabilityFault] = []
        for report in self.facet_reports:
            fault = report.fault()
            if fault is not None:
                out.append(fault)
        return tuple(out)

    def summary(self) -> str:
        """Bounded operator copy: the numbers, never a claim of done."""
        blockers = list(self._partial_reasons())
        return (
            f"{self.status} hits={len(self.hits)} index={self.index_state.value} "
            f"exact_fallback={self.exact_fallback_used}"
            + (f" partial[{','.join(blockers)}]" if blockers else "")
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "query_id": self.query_id,
            "query_digest": self.query_digest,
            "status": self.status,
            "complete": self.complete,
            "partial_reasons": list(self.partial_reasons),
            "index_state": self.index_state.value,
            "counts": {
                "hits": len(self.hits),
                "usable_for_action": len(self.usable_hits),
                "candidate_only": len(self.candidate_only_hits),
                "denied": self.denied,
                "unreadable": self.unreadable,
                "skipped": self.skipped,
                "stale": self.stale,
                "unknown_index": self.unknown_index,
            },
            "denied_by": [list(pair) for pair in self.denied_by],
            "facets": [report.to_public_dict() for report in self.facet_reports],
            "exact_fallback": {
                "used": self.exact_fallback_used,
                "only": self.exact_fallback_only,
                "reason": self.fallback_reason,
            },
            "truncated": self.truncated,
            "hits": [hit.to_public_dict() for hit in self.hits],
        }

    def canonical(self) -> str:
        return canonical_json(self.to_public_dict())


def record_digest(*parts: object) -> str:
    """``sha256`` over a non-byte record (app metadata, a settings key, an action)."""
    return canonical_digest(list(parts))


def canonical_stamp(value: str) -> str:
    """One timestamp form everywhere: UTC, ``Z`` suffix, no offset drift."""
    return parse_iso8601_utc(value).isoformat().replace("+00:00", "Z")


def make_provenance(
    ref: Ref,
    *,
    digest: str,
    observed_at: str,
    trust: str = "trusted",
    source: str = "observed",
) -> EvidenceRef:
    """An :class:`EvidenceRef` citing the *reference*, not a copy of the content."""
    return EvidenceRef(
        ref=ref.wire,
        source=source,
        digest=digest,
        observed_at=canonical_stamp(observed_at),
        trust=trust,
    )
