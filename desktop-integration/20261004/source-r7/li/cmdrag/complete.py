"""Prefix and fuzzy completion that emits EXACT command text — HZ-046.

Two rules drive every decision in this module.

1. **Exact text only.**  A candidate is always a byte-for-byte member of the
   inventory.  Matching may be case-folded and Unicode-normalized, but the emitted
   string is the stored ``CommandEntry.name`` object, never a rendered, casefolded or
   NFC-normalized copy of it.  :attr:`CompletionResult.inventory_members` is carried on
   the result and checked in :meth:`CompletionResult.__post_init__`, so a hand-built
   result containing an invented (for example model-rendered) string cannot be
   constructed at all.
2. **ARCHITECTURE §5.1** — "Traditional shell completion and manual terminal use remain
   available with AI disabled."  ``ai_enabled`` gates only the natural-language
   suggestion facet, which this build never surfaces (it is ``DISABLED`` with AI off and
   ``NOT_CHECKED`` with AI on, because no model adapter is wired here).  The exact
   completion list is computed by the same deterministic path either way, and a test
   asserts the two lists are identical.

A fuzzy candidate is *labelled* fuzzy and its
:attr:`Completion.exact_command_text` is ``None``: a close-but-not-exact match is never
returned as command text.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from difflib import get_close_matches

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState, CapabilityFault
from li.hz.availability import OWNER_HEZ
from li.cmdrag.inventory import Inventory

COMPLETION_KINDS: tuple[str, ...] = ("prefix", "fuzzy")

#: difflib ratio below which a "close" match is refused rather than offered.
DEFAULT_FUZZY_CUTOFF = 0.62
DEFAULT_LIMIT = 10
MAX_LIMIT = 64
PROMPT_MAX = 512


class CompletionError(ValueError):
    """A completion request or result that would overstate what was matched."""


def fold_key(text: str) -> str:
    """The *matching* key only.  Never returned to a caller as command text."""
    return unicodedata.normalize("NFC", text).casefold()


@dataclass(frozen=True)
class Completion:
    """One candidate.  ``text`` is exact inventory text; ``display`` is a rendering."""

    text: str
    kind: str
    score: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise CompletionError("text must be a non-empty exact inventory member")
        if self.kind not in COMPLETION_KINDS:
            raise CompletionError(f"kind must be one of {COMPLETION_KINDS}")
        if self.kind == "prefix":
            if self.score is not None:
                raise CompletionError("a prefix (exact) match carries no fuzzy score")
        else:
            if isinstance(self.score, bool) or not isinstance(self.score, (int, float)):
                raise CompletionError("a fuzzy match must carry its similarity score")
            if not 0.0 <= float(self.score) <= 1.0:
                raise CompletionError("score must be within 0..1")
            if float(self.score) < DEFAULT_FUZZY_CUTOFF:
                raise CompletionError(
                    "a fuzzy match below the cutoff must be refused, not offered"
                )

    @property
    def is_exact(self) -> bool:
        return self.kind == "prefix"

    @property
    def exact_command_text(self) -> str | None:
        """The only form a caller may place on a command line — ``None`` when fuzzy."""
        return self.text if self.kind == "prefix" else None

    @property
    def display(self) -> str:
        """Normalized copy for rendering.  Deliberately not :attr:`text`."""
        return unicodedata.normalize("NFC", self.text)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "kind": self.kind,
            "score": None if self.score is None else float(self.score),
            "exact_command_text": self.exact_command_text,
        }


@dataclass(frozen=True)
class CompletionResult:
    """Completion candidates plus the honest state of the AI suggestion facet."""

    prompt: str
    ai_enabled: bool
    completions: tuple[Completion, ...] = ()
    suggestion_state: AvailabilityState = AvailabilityState.NOT_CHECKED
    limit: int = DEFAULT_LIMIT
    truncated: bool = False
    inventory_members: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str):
            raise CompletionError("prompt must be a str (the empty prompt is allowed)")
        if type(self.ai_enabled) is not bool:
            raise CompletionError("ai_enabled must be bool")
        if not isinstance(self.completions, tuple):
            raise CompletionError("completions must be a tuple")
        if not isinstance(self.inventory_members, frozenset):
            self.inventory_members = frozenset(self.inventory_members)
        seen: set[str] = set()
        for candidate in self.completions:
            if not isinstance(candidate, Completion):
                raise CompletionError("completions must be Completion records")
            # The load-bearing rule: emitted text must already be an inventory member.
            if candidate.text not in self.inventory_members:
                raise CompletionError(
                    f"{candidate.text!r} is not an exact inventory member; "
                    "only installed command text may be emitted"
                )
            if candidate.text in seen:
                raise CompletionError(f"duplicate candidate {candidate.text!r}")
            seen.add(candidate.text)
        if not isinstance(self.suggestion_state, AvailabilityState):
            raise CompletionError("suggestion_state must be an AvailabilityState")
        # A suggestion facet is never surfaced as available by this build: it has no
        # wired model adapter, so it is either disabled or not checked.
        if self.suggestion_state.value not in NON_SUCCESS_STATES:
            raise CompletionError("the AI suggestion facet may not be surfaced as success")
        if self.suggestion_state is AvailabilityState.NOT_CHECKED and self.ai_enabled is False:
            raise CompletionError(
                "with AI disabled the suggestion facet is DISABLED, not merely unchecked"
            )
        if self.suggestion_state is AvailabilityState.DISABLED and self.ai_enabled is True:
            raise CompletionError("the suggestion facet cannot be disabled while AI is enabled")
        if isinstance(self.limit, bool) or not isinstance(self.limit, int) or self.limit <= 0:
            raise CompletionError("limit must be a positive int")
        if type(self.truncated) is not bool:
            raise CompletionError("truncated must be bool")

    def texts(self) -> tuple[str, ...]:
        """Exact command texts, in emission order."""
        return tuple(c.text for c in self.completions)

    def exact_commands(self) -> tuple[str, ...]:
        """Text a caller may put on a command line: prefix matches only."""
        return tuple(c.exact_command_text for c in self.completions if c.is_exact)

    @property
    def has_command_line_candidate(self) -> bool:
        return bool(self.exact_commands())

    def suggestions(self) -> tuple[str, ...]:
        """Always empty in this build — the state field says why, in machine terms."""
        return ()

    def suggestion_fault(self) -> CapabilityFault:
        return CapabilityFault(
            state=self.suggestion_state,
            capability="cmdrag.suggest",
            code="CMDRAG_AI_SUGGESTION_NOT_CHECKED"
            if self.suggestion_state is AvailabilityState.NOT_CHECKED
            else "CMDRAG_AI_DISABLED",
            reason="no model adapter is wired in this build"
            if self.ai_enabled
            else "AI is disabled; exact completion is unaffected (§5.1)",
            owner=OWNER_HEZ,
            next_action="operator.use_exact_completion",
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "prompt": self.prompt,
            "ai_enabled": self.ai_enabled,
            "completions": [c.to_public_dict() for c in self.completions],
            "exact_command": self.exact_commands()[0] if self.exact_commands() else None,
            "suggestion_state": self.suggestion_state.value,
            "suggestions": list(self.suggestions()),
            "limit": self.limit,
            "truncated": self.truncated,
        }


def _candidates(inventory: Inventory) -> tuple[tuple[str, str], ...]:
    """``(exact_name, fold_key)`` pairs in scan order, deduped on the exact name."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in inventory.entries:
        if entry.name in seen:
            continue
        seen.add(entry.name)
        out.append((entry.name, fold_key(entry.name)))
    return tuple(out)


def complete(
    inventory: Inventory,
    prompt: str,
    *,
    ai_enabled: bool = True,
    limit: int = DEFAULT_LIMIT,
    fuzzy: bool = True,
    cutoff: float = DEFAULT_FUZZY_CUTOFF,
) -> CompletionResult:
    """Prefix then fuzzy completion over one inventory, emitting exact command text.

    The deterministic candidate list is independent of ``ai_enabled`` — that flag only
    labels the suggestion facet, which is never surfaced as success by this build.
    """
    if not isinstance(inventory, Inventory):
        raise CompletionError("inventory must be a li.cmdrag.inventory.Inventory")
    if not isinstance(prompt, str):
        raise CompletionError("prompt must be a str")
    if len(prompt) > PROMPT_MAX:
        raise CompletionError(f"prompt exceeds the {PROMPT_MAX} character bound")
    if type(ai_enabled) is not bool:
        raise CompletionError("ai_enabled must be bool")
    if type(fuzzy) is not bool:
        raise CompletionError("fuzzy must be bool")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= MAX_LIMIT:
        raise CompletionError(f"limit must be an int in 1..{MAX_LIMIT}")
    if isinstance(cutoff, bool) or not isinstance(cutoff, (int, float)) or not 0.0 < float(cutoff) <= 1.0:
        raise CompletionError("cutoff must be a number in (0, 1]")
    if float(cutoff) < DEFAULT_FUZZY_CUTOFF:
        raise CompletionError(
            f"cutoff may not be relaxed below {DEFAULT_FUZZY_CUTOFF}: a looser match is "
            "a guess, not a completion"
        )

    members = inventory.exact_names
    pairs = _candidates(inventory)
    key = fold_key(prompt)

    matched: list[Completion] = []
    used: set[str] = set()

    if key:
        for name, folded in pairs:
            if folded.startswith(key):
                matched.append(Completion(text=name, kind="prefix"))
                used.add(name)

    if fuzzy and key and pairs:
        scored = get_close_matches(
            key, [folded for _, folded in pairs], n=max(1, len(pairs)), cutoff=float(cutoff)
        )
        if scored:
            by_key: dict[str, list[str]] = {}
            for name, folded in pairs:
                by_key.setdefault(folded, []).append(name)
            order = {folded: position for position, folded in enumerate(scored)}
            # Score is the prompt/candidate similarity, never a candidate against itself.
            ranked = sorted(set(scored), key=lambda folded: (-ratio(key, folded), order[folded]))
            for folded in ranked:
                if folded == key:
                    continue  # a candidate identical to the prompt is not a fuzzy match
                score = ratio(key, folded)
                if score < DEFAULT_FUZZY_CUTOFF:
                    # difflib and SequenceMatcher can disagree at the boundary; the
                    # score carried on the record is the one this module enforces.
                    continue
                for name in by_key.get(folded, ()):
                    if name in used:
                        continue
                    matched.append(
                        Completion(text=name, kind="fuzzy", score=score)
                    )
                    used.add(name)

    kept = tuple(matched[:limit])
    return CompletionResult(
        prompt=prompt,
        ai_enabled=ai_enabled,
        completions=kept,
        suggestion_state=AvailabilityState.DISABLED
        if not ai_enabled
        else AvailabilityState.NOT_CHECKED,
        limit=limit,
        truncated=len(matched) > limit,
        inventory_members=members,
    )


def ratio(left: str, right: str) -> float:
    """difflib similarity of two fold keys, rounded nowhere (the raw float is the score)."""
    from difflib import SequenceMatcher

    return SequenceMatcher(None, left, right, autojunk=False).ratio()
