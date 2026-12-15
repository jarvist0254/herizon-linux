"""Deterministic exact fallback — ARCHITECTURE.md §7; HZ-062.

§7: *"Retrieval ... falls back to deterministic exact search."*  "Falls back" is not a
degradation mode here, it is the floor under the whole area: when the semantic index is
stale, empty, corrupt or simply absent, the answer to "where is ``alpha.txt``" must still
be ``alpha.txt``.

So this module consults **no index at all**.  It compares the query text to a live
listing using exactly three operations, each of which is reproducible by hand:

1. case-fold (:meth:`str.casefold`);
2. separator/root normalization (see :func:`normalize_text` -- ``\\`` and ``/`` fold, a
   declared root and its ``root_id://`` scheme collapse to the same relative form);
3. name equality (leaf name, root-relative path, or the whole registered reference).

Ordering is a total, content-derived order -- facet rank, then the reference's wire form,
then the digest -- so the same inputs give the same tuple on every run, on either
platform, and with no dependence on hash randomisation, set iteration or file-system
enumeration order.

Reuse note (§12, "do not create parallel implementations if equivalents exist"): the
lexical scoring side of the workspace is ``li/local_retrieval.py`` (FTS5) and
``li/rag/index.py`` (BM25).  Neither can serve as the fallback, because both *are* an
index and the fallback is defined by not needing one.  What is reused here instead is
``li.rag.index.tokenize`` (via :mod:`li.workspace.contract`-built candidates in
``li/workspace/__init__.py``) for the *ranking* path, and nothing from either module is
forked.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from li.workspace.contract import (
    Candidate,
    Ref,
    WorkspaceContractError,
    facet_rank,
)

#: Why an exact scan produced nothing, kept separate from "the index is fine".
REASON_INDEX_STALE = "index_stale"
REASON_INDEX_EMPTY = "index_empty"
REASON_INDEX_ABSENT = "index_absent"
REASON_NOT_INDEXED = "facet_not_indexed"
REASON_ALWAYS_ON = "exact_ranking_always_applied"

REASONS: tuple[str, ...] = (
    REASON_INDEX_STALE,
    REASON_INDEX_EMPTY,
    REASON_INDEX_ABSENT,
    REASON_NOT_INDEXED,
    REASON_ALWAYS_ON,
)


def normalize_text(raw: object) -> str:
    """The one normalization every exact comparison uses.

    Deterministic, host-independent, and deliberately boring: casefold, fold ``\\`` to
    ``/``, drop ``.``, drop leading/trailing separators and a ``root_id://`` scheme, and
    squeeze repeated separators.  No stemming, no synonyms, no scoring -- an exact match
    is expected to be explainable in one line.
    """
    if isinstance(raw, Ref):
        text = raw.relative
    else:
        text = str(raw)
    folded = text.strip().replace("\\", "/").casefold()
    scheme, sep, rest = folded.partition("://")
    if sep and scheme and scheme != folded:
        folded = rest
    pieces = [piece.strip() for piece in folded.split("/")]
    return "/".join(piece for piece in pieces if piece and piece != ".")


def exact_keys(candidate: Candidate) -> frozenset[str]:
    """Every spelling of one location that a caller may reasonably type."""
    ref = candidate.ref
    keys = {
        normalize_text(ref.wire),
        normalize_text(ref.relative),
        normalize_text(ref.location),
        normalize_text(ref.name),
    }
    label = normalize_text(candidate.label)
    if label:
        keys.add(label)
    for term in candidate.terms:
        folded = normalize_text(term)
        if folded and "." in folded:
            # A term that looks like a file name is a name the record is known by
            # (a shortcut name, a settings key, an action id); prose is not.
            keys.add(folded)
    return frozenset(key for key in keys if key)


def is_exact_match(query_text: str, candidate: Candidate) -> bool:
    needle = normalize_text(query_text)
    if not needle:
        return False
    return needle in exact_keys(candidate)


def sort_key(candidate: Candidate) -> tuple[int, str, str]:
    """Total, content-derived order.  Never ``id()``, never insertion order."""
    return (facet_rank(candidate.facet), candidate.ref.wire.casefold(), candidate.digest)


def scan(
    query_text: str,
    candidates: Iterable[Candidate],
    *,
    limit: int | None = None,
) -> tuple[Candidate, ...]:
    """Exact matches only, deterministically ordered, index-independent."""
    hits = [candidate for candidate in candidates if is_exact_match(query_text, candidate)]
    hits.sort(key=sort_key)
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise WorkspaceContractError("limit must be a non-negative int")
        hits = hits[:limit]
    return tuple(hits)


@dataclass(frozen=True)
class ExactFallback:
    """An exact scan plus the accounting §5.4 demands of any read.

    ``examined`` counts live listing entries actually compared, so an empty result can be
    told apart from a scan that looked at nothing: ``matches == () and examined == 0`` is
    "the listing was empty", not "the file does not exist".
    """

    query_text: str
    matches: tuple[Candidate, ...] = ()
    examined: int = 0
    unreadable: int = 0
    skipped: int = 0
    denied: int = 0
    complete: bool = True

    def __post_init__(self) -> None:
        matches = tuple(self.matches)
        if any(not isinstance(candidate, Candidate) for candidate in matches):
            raise WorkspaceContractError("matches must be a tuple of Candidate")
        if self.examined < len(matches):
            raise WorkspaceContractError("cannot examine fewer entries than it matched")
        for name in ("examined", "unreadable", "skipped", "denied"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise WorkspaceContractError(f"{name} must be a non-negative int")
        if type(self.complete) is not bool:
            raise WorkspaceContractError("complete must be bool")
        object.__setattr__(self, "matches", matches)

    @property
    def found(self) -> bool:
        return bool(self.matches)

    @property
    def conclusive(self) -> bool:
        """An empty result only means "not there" when the whole listing was compared."""
        return self.complete and self.unreadable == 0 and self.skipped == 0 and self.examined > 0

    def ordering(self) -> tuple[str, ...]:
        return tuple(candidate.key for candidate in self.matches)


def exact_fallback(
    query_text: str,
    candidates: Iterable[Candidate],
    *,
    denied: int = 0,
    unreadable: int = 0,
    skipped: int = 0,
    limit: int | None = None,
    examined: int | None = None,
) -> ExactFallback:
    """The entry point the service calls; the ordering guarantee lives in :func:`scan`.

    ``unreadable``/``skipped``/``denied`` are passed in by the caller so this function can
    state whether its own negative is trustworthy (:attr:`ExactFallback.conclusive`)
    without pretending to know what the listing went through.
    """
    pool = list(candidates)
    matches = scan(query_text, pool, limit=limit)
    return ExactFallback(
        query_text=query_text,
        matches=matches,
        examined=len(pool) if examined is None else examined,
        unreadable=unreadable,
        skipped=skipped,
        denied=denied,
        complete=unreadable == 0,
    )


def resolve_exact_target(
    target: object,
    listing: Sequence[Ref],
    *,
    roots: object = None,
) -> Ref | None:
    """Resolve one named target against a live listing (no index in the path).

    Used when a query carries ``targets``: the caller named a location, so the answer is
    whichever listed reference normalizes to it -- or ``None``, which the service reports
    as "not present", never as "nothing matched anywhere".
    """
    wanted = normalize_text(target)
    if not wanted:
        return None
    candidates: list[Ref] = []
    for ref in listing:
        if not isinstance(ref, Ref):
            raise WorkspaceContractError("a listing must be a sequence of Ref")
        if wanted in {normalize_text(ref.wire), normalize_text(ref.relative),
                      normalize_text(ref.location), normalize_text(ref.name)}:
            candidates.append(ref)
    if not candidates:
        return None
    return sorted(candidates, key=lambda ref: ref.wire.casefold())[0]
