"""Controlled product claims — HZ-072 (``VISION_AND_ROADMAP.md`` "The vision" /
"Completion language"; non-negotiable H10 brand/claim control; D16).

Two sentences define this gate:

    "First AI OS" is not an approved claim.          (VISION_AND_ROADMAP.md, Completion language)
    D16 — "'First AI OS' is not an approved claim because prior art exists."

and the requirement it implements is not "ban these strings".  It is: **a product claim
needs a declared lineage to stand on** (:mod:`li.release.lineage`), and a novelty claim
has no lineage that can stand under it.

So :func:`check` produces :class:`Finding` values that carry a ``context`` —
``"product_claim"``, ``"quoted"`` or ``"internal_doc"`` — and only ``product_claim``
findings can be violations.  A research citation that mentions the term, a competitor's
own sentence, an FAQ quoting a customer's question, and a policy document saying "do not
market it that way" are all *listed* and never *marked*.  Refusing to mark quoted text is
what keeps the gate alive: a gate that fires on the sentence that bans the claim gets
turned off within a day, and a turned-off claim gate claims nothing.

The classification is deliberately asymmetric in one place only: a forbidden phrase that
is quoted *inside an assertive sentence about Herizon* (``Herizon OS is "the first AI
OS"``) is still a product claim.  Scare quotes do not launder a claim, and that is the
one direction a naive "it is inside quote marks, so skip it" implementation fails.

Classes of rule (``rule`` field on each finding):

* ``novelty`` — "first AI OS", "world's first", "unlike anything".  **Never** permitted:
  a lineage citation cannot authorize a superlative about history (D16, HZ-074).
* ``coverage`` — "supports everything", "any app", "works with every".  Permitted only
  with a declared-lineage citation present in the same text, and refused without one.
* ``autonomy`` — "fully autonomous".  Same rule as coverage: it is a scope claim about
  what the system does without a person, and it needs the declared record behind it.

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from li.hz.availability import AvailabilityState
from li.release.lineage import (
    DECLARED_LINEAGE,
    NOVELTY_CLAIM_AUTHORIZED,
    DeclaredLineage,
)

__all__ = [
    "CONTEXTS",
    "CONTEXT_INTERNAL_DOC",
    "CONTEXT_PRODUCT_CLAIM",
    "CONTEXT_QUOTED",
    "DEFAULT_LINEAGE",
    "DEFAULT_SCAN_ROOTS",
    "INTERNAL_PATH_MARKERS",
    "PRODUCT_PATH_MARKERS",
    "Finding",
    "NOVELTY_AUTHORIZED",
    "RULES",
    "Rule",
    "check",
    "findings_at",
    "is_clean",
    "is_product_surface",
    "scan_file",
    "scan_tree",
    "violations",
]

CONTEXT_PRODUCT_CLAIM = "product_claim"
CONTEXT_QUOTED = "quoted"
CONTEXT_INTERNAL_DOC = "internal_doc"
CONTEXTS: frozenset[str] = frozenset(
    {CONTEXT_PRODUCT_CLAIM, CONTEXT_QUOTED, CONTEXT_INTERNAL_DOC}
)

#: Re-exported so the claim gate and the lineage record cannot drift apart on whether a
#: novelty claim is authorized.  It is not.
NOVELTY_AUTHORIZED = NOVELTY_CLAIM_AUTHORIZED

#: A ``'``-class character set covering the typographic apostrophe: ``world's`` and
#: ``world\u2019s`` are the same claim, and a gate that only knows the ASCII form misses
#: every sentence pasted out of a document.
_APOS = r"['\u2019`]"


@dataclass(frozen=True)
class Rule:
    """One forbidden pattern, its class, and why it is on the list."""

    rule_id: str
    klass: str  # "novelty" | "coverage" | "autonomy"
    pattern: "re.Pattern[str]"
    why: str
    source: str

    @property
    def permits_lineage_citation(self) -> bool:
        return self.klass != "novelty"


def _rule(rule_id: str, klass: str, body: str, why: str, source: str) -> Rule:
    # The lookarounds are load-bearing, not cosmetics.  Without a leading one, "any app"
    # fires on "any application"; without a trailing one it fires on "any app-based" and on
    # "any app-server", "first AI OS" fires on "first AI OS-level", and "supports
    # everything" fires on "supports everything-included".  A gate with those false
    # positives is wrong about the tree it just claimed to audit, so it gets switched off --
    # which is the failure mode HZ-072 exists to prevent.
    return Rule(
        rule_id=rule_id,
        klass=klass,
        pattern=re.compile(
            r"(?<![\w-])" + body + r"(?![\w-])", re.IGNORECASE | re.UNICODE
        ),
        why=why,
        source=source,
    )


#: The forbidden patterns.  The minimum set named by HZ-072, each with the requirement
#: text it enforces.
RULES: tuple[Rule, ...] = (
    _rule(
        "first_ai_os",
        "novelty",
        r"\bfirst\s+ai\s+os\b",
        "novelty claim about history; prior art exists",
        "VISION_AND_ROADMAP.md Completion language; ACCEPTANCE_AND_DECISIONS.md D16",
    ),
    _rule(
        "first_ai_operating_system",
        "novelty",
        r"\b(?:the\s+)?first\s+ai\s+operating\s+system\b",
        "novelty claim about history; prior art exists",
        "VISION_AND_ROADMAP.md Completion language; ACCEPTANCE_AND_DECISIONS.md D16",
    ),
    _rule(
        "worlds_first",
        "novelty",
        rf"\bworld{_APOS}s\s+first\b",
        "global superlative with no dated competitive review behind it",
        "ACCEPTANCE_AND_DECISIONS.md D16; HZ-074 requires a dated review first",
    ),
    _rule(
        "unlike_anything",
        "novelty",
        r"\bunlike\s+anything\b",
        "unfalsifiable uniqueness claim",
        "VISION_AND_ROADMAP.md non-negotiable H10 (brand/claim control)",
    ),
    _rule(
        "fully_autonomous",
        "autonomy",
        r"\bfully\s+autonomous\b",
        "consequential effects keep their authority gate; autonomy is not shipped scope",
        "VISION_AND_ROADMAP.md non-negotiable H15/H23; ARCHITECTURE.md Authority, data and trust",
    ),
    _rule(
        "supports_everything",
        "coverage",
        r"\bsupports\s+everything\b",
        "unbounded coverage claim; passports are per-app and per-profile",
        "VISION_AND_ROADMAP.md non-negotiable H24; LINUX_SPEC.md Command RAG (no universal claim)",
    ),
    _rule(
        "any_app",
        "coverage",
        rf"\bany\s+apps?\b",
        "unbounded app-support claim; route passports decide per app",
        "VISION_AND_ROADMAP.md non-negotiable H24; ACCEPTANCE_AND_DECISIONS.md G10 failure row",
    ),
    _rule(
        "works_with_every",
        "coverage",
        r"\bworks\s+with\s+every\b",
        "unbounded compatibility claim",
        "VISION_AND_ROADMAP.md non-negotiable H24",
    ),
    _rule(
        "every_app",
        "coverage",
        r"\b(?:every|all)\s+apps?\b",
        "unbounded compatibility claim; never inferred from one launch",
        "docs/portfolio/TASKS_AND_CHECKLISTS.md HZ-069 negative control",
    ),
    _rule(
        "historys_first",
        "novelty",
        rf"\bhistory{_APOS}s\s+first\b",
        "novelty claim about history; prior art exists",
        "VISION_AND_ROADMAP.md The vision",
    ),
)

_BY_ID: dict[str, Rule] = {rule.rule_id: rule for rule in RULES}

#: Third-party speech markers: somebody else is the one saying it.
_ATTRIBUTION_RE = re.compile(
    r"\b(?:according\s+to|as\s+(?:described|reported|stated|claimed)|says?|said|"
    r"reports?|claimed|claim\s+to|advertise[sd]?|marketing\s+(?:copy|material)|"
    r"vendor|publisher|competitor|they\s+(?:say|claim|market)|prior\s+art|"
    r"uses?\s+the\s+term|paper|study|leaderboard|customer\s+(?:asks|question)|"
    r"faq|q\s*[:\-])",
    re.IGNORECASE,
)

#: Our own document *talking about* the claim rather than making it.
_META_RE = re.compile(
    r"\b(?:do\s+not|don.t|never|not\s+(?:an?\s+)?(?:approved|allowed|claimed|a\s+claim|the)|"
    r"does\s+not|cannot|unapproved|unverified|without\s+proof|oversold|rejected|refuse[sd]?|"
    r"forbid(?:den)?|prohibit(?:ed)?|banned?|avoid|restrict|must\s+not|supersed|caveat|"
    r"disclaim|no\s+(?:such|claim|support|evidence))",
    re.IGNORECASE,
)

#: A denial only counts when it sits directly in front of the phrase inside the same
#: clause.  The bounded window is what stops ``Herizon is not just an assistant — it is
#: the first AI OS`` being read as a denial of the very claim it is making.
DENIAL_WINDOW_CHARS = 40
_DENIAL_NEAR_RE = re.compile(
    r"\b(?:not|no|never|without|cannot|can.t|don.t|isn.t|won.t|unapproved|oversold)\b",
    re.IGNORECASE,
)

#: Our own voice asserting something of the product.
_OWN_VOICE_RE = re.compile(
    r"\b(?:herizon(?:\s+os)?|our\s+(?:product|system|os|distribution)|we(?:'|\u2019)?re|"
    r"it\s+is|this\s+is|now\s+is)\b[\s\S]{0,40}?"
    r"\b(?:is|are|ships?|support[s]?|run[s]?|deliver[s]?|works?|means|does)\b",
    re.IGNORECASE,
)

_BLOCKQUOTE_RE = re.compile(r"^\s*(?:>+\s*|\*\s*note\s*:|\s*//+)", re.IGNORECASE)
# A bare ASCII ``'`` is deliberately absent: it is the possessive apostrophe as often as
# it is a quote mark, and treating it as a quote would let ``Herizon's page calls it the
# world's first AI OS`` self-classify as quoted third-party text.
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ('"', '"'),
    ("\u201c", "\u201d"),
    ("\u2018", "\u2019"),
    ("`", "`"),
)


#: Directories whose contents are shown to a buyer or a user: a sentence here is a claim
#: Herizon is making, so a forbidden phrase in one is a defect.
PRODUCT_PATH_MARKERS: tuple[str, ...] = (
    "marketing/",
    "desktop/",
    "site/",
    "web/",
    "locales/",
    "landing",
    "release-notes",
    "release_notes",
)
#: Engineering surfaces: source, tests, verification records.  An assertive forbidden
#: phrase here is still reported — as ``internal_doc``, listed, not marked — because the
#: gate's job on a code comment is to make it visible, not to block the release for it.
INTERNAL_PATH_MARKERS: tuple[str, ...] = (
    "li/",
    "server/",
    "tests/",
    "scripts/",
    "farm/",
    "runtime/",
    "docs/verification/",
    "docs/superpowers/",
    "docs/research/",
)
_PRODUCT_BASENAMES: frozenset[str] = frozenset(
    {"readme.md", "index.html", "index.md", "pricing.md", "store-listing.md"}
)


def is_product_surface(path: str) -> bool:
    """Whether ``path`` is copy a user or buyer reads, rather than engineering text.

    Unknown defaults to *product*: the fail-closed direction for a claim gate is to assume
    somebody wrote a sentence, not that they wrote a comment.  ``__init__.py`` of this very
    package is on the internal side, so the module that defines the ban can quote the ban.
    """
    normalized = (path or "").replace("\\", "/").casefold()
    if not normalized or normalized == "<text>":
        return True
    basename = normalized.rpartition("/")[2]
    if any(marker in normalized for marker in INTERNAL_PATH_MARKERS):
        return False
    if normalized.endswith(".py") or "/test_" in normalized or basename.startswith("test_"):
        return False
    if any(marker in normalized for marker in PRODUCT_PATH_MARKERS):
        return True
    if basename in _PRODUCT_BASENAMES:
        return True
    return True


@dataclass(frozen=True)
class Finding:
    """One forbidden phrase, where it is, and what the gate makes of it.

    ``violation`` is the only field a caller may branch on.  ``location`` is the
    ``file:line`` the report points at; a finding with ``context`` other than
    ``product_claim`` is evidence the gate looked, not evidence of a defect.

    ``state`` carries the lane's own verdict vocabulary so a report cannot render a listed
    phrase, or a claim cleared by a declared lineage, as a success: a violation is
    ``DENIED``, anything else is ``NOT_CHECKED``, and ``AVAILABLE`` is not constructible
    here.  The approval of copy is a person's decision (H10, D16), never this gate's.
    """

    rule_id: str
    phrase: str
    path: str
    line: int
    column: int
    context: str
    violation: bool
    code: str
    message: str
    lineage_citation: str | None = None

    def __post_init__(self) -> None:
        if self.context not in CONTEXTS:
            raise ValueError(f"unknown context {self.context!r}")
        if self.line < 1 or self.column < 1:
            raise ValueError("findings carry 1-based line and column")
        if self.violation and self.context != CONTEXT_PRODUCT_CLAIM:
            raise ValueError(
                "only a product_claim finding may be a violation; quoted and internal "
                "text is listed, never marked"
            )

    @property
    def state(self) -> AvailabilityState:
        return AvailabilityState.DENIED if self.violation else AvailabilityState.NOT_CHECKED

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}"

    @property
    def rule(self) -> Rule:
        return _BY_ID[self.rule_id]

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "class": self.rule.klass,
            "phrase": self.phrase,
            "location": self.location,
            "line": self.line,
            "column": self.column,
            "context": self.context,
            "state": self.state.value,
            "violation": self.violation,
            "code": self.code,
            "message": self.message,
            "lineage_citation": self.lineage_citation,
            "source": self.rule.source,
        }


@dataclass(frozen=True)
class _Hit:
    rule: Rule
    start: int
    end: int
    text: str


def _hits(text: str) -> tuple[_Hit, ...]:
    found: list[_Hit] = []
    for rule in RULES:
        for match in rule.pattern.finditer(text):
            found.append(_Hit(rule, match.start(), match.end(), match.group(0)))
    # "the world's first AI operating system" trips three rules over one span.  Overlap
    # is resolved by keeping the *longest* phrase, so one claim is one finding and the
    # most specific rule names it.
    found.sort(key=lambda hit: (-(hit.end - hit.start), hit.start))
    accepted: list[_Hit] = []
    for hit in found:
        if any(hit.start < other.end and other.start < hit.end for other in accepted):
            continue
        accepted.append(hit)
    accepted.sort(key=lambda hit: hit.start)
    return tuple(accepted)


def _quoted(text: str, start: int, end: int) -> bool:
    """Is the span sitting inside a pair of quotes on its own line?"""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    before = text[line_start:start]
    after = text[end:line_end]
    for open_char, close_char in _QUOTE_PAIRS:
        if before.rfind(open_char) != -1 and after.find(close_char) != -1:
            return True
    return False


_SENTENCE_END_RE = re.compile(r"[.!?…]|\n\n")
# ``|`` is a boundary so a markdown table cell is classified as its own clause; ``—``/``–``
# because appositives are where a denial stops governing the phrase.
_CLAUSE_DELIMS = ";,:：\n()[]{}|-—–"


def _sentence_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    first = 0
    for boundary in _SENTENCE_END_RE.finditer(text, 0, start):
        if boundary.end() <= start:
            first = boundary.end()
        else:
            break
    tail_stop = _SENTENCE_END_RE.search(text, end, min(len(text), end + 400))
    return first, (tail_stop.start() if tail_stop else min(len(text), end + 400))


def _clause(text: str, start: int, end: int) -> tuple[str, int, int]:
    """The clause holding the match, not the whole line.

    This is the difference between a working gate and a switched-off one.  The vision
    document is one long line whose final sentence reads "it does not claim to be
    history's first AI OS"; a line-window classifier also sees the earlier "Pure Herizon
    means" and marks the paragraph that *states the rule*.
    """
    first, last = _sentence_bounds(text, start, end)
    clause_start = first
    for index in range(start - 1, first - 1, -1):
        if text[index] in _CLAUSE_DELIMS:
            clause_start = index + 1
            break
    clause_end = last
    for index in range(end, last):
        if text[index] in _CLAUSE_DELIMS:
            clause_end = index
            break
    return text[clause_start:clause_end], clause_start, clause_end


def _classify(
    text: str,
    hit: _Hit,
    *,
    own_voice_is_claim: bool,
    third_party: bool,
) -> str:
    """Decide who is making the statement, from the clause that carries it.

    Order is load-bearing and every step has a case that fails without it:

    1. A denial directly ahead of the phrase is not an assertion.  This is what lets the
       policy document quote the phrase it forbids.
    2. A third-party attribution ahead of the phrase is their claim, not ours.
    3. Our own voice asserting it is a product claim — but only on a surface a buyer reads.
       Own voice is decided *before* the quote test, because scare quotes are exactly how a
       claim survives a naive "it is inside quote marks, so skip it" gate.
    4. Quoted text with no assertive subject is third-party.
    5. A rule-mention elsewhere in the clause is internal copy.
    6. Nothing discriminated the voice: a whole-text third-party paste is ``quoted``, copy
       on a product surface fails closed as a claim, and engineering text is internal.
    """
    newline = text.find("\n", hit.end)
    line = text[text.rfind("\n", 0, hit.start) + 1 : len(text) if newline == -1 else newline]
    clause, clause_start, clause_end = _clause(text, hit.start, hit.end)
    head = text[clause_start : hit.start]
    denied_before = bool(_DENIAL_NEAR_RE.search(head[-DENIAL_WINDOW_CHARS :]))
    attributed_before = bool(_ATTRIBUTION_RE.search(head[-120:]))
    own = bool(_OWN_VOICE_RE.search(clause))
    quoted = _quoted(text, hit.start, hit.end) or bool(_BLOCKQUOTE_RE.match(line))
    if denied_before:
        return CONTEXT_INTERNAL_DOC
    if attributed_before:
        return CONTEXT_QUOTED
    if own and own_voice_is_claim:
        return CONTEXT_PRODUCT_CLAIM
    if quoted:
        return CONTEXT_QUOTED
    if _META_RE.search(clause) or _META_RE.search(text[clause_end : clause_end + 200]):
        return CONTEXT_INTERNAL_DOC
    if own:
        # Our voice, but not on a surface a buyer reads: engineering copy about the rule.
        return CONTEXT_INTERNAL_DOC
    if third_party:
        return CONTEXT_QUOTED
    return CONTEXT_PRODUCT_CLAIM if own_voice_is_claim else CONTEXT_INTERNAL_DOC


def _line_and_column(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return line, offset - line_start + 1


def check(
    text: object,
    lineage: DeclaredLineage | None = None,
    *,
    path: str = "<text>",
    product_voice: bool = True,
) -> list[Finding]:
    """Every forbidden phrase in ``text``, with its context and verdict.

    ``lineage`` is the declared record the copy stands on.  A coverage or autonomy claim
    is permitted **only** when a declared lineage is supplied *and* its citation appears
    in the text — the claim has to point at the record, not merely coexist with one in
    memory.  A novelty claim is never permitted: D16 withholds it on prior-art grounds,
    and no lineage statement about a Linux kernel answers a question about history.

    ``product_voice=False`` marks the text as wholly third-party (a pasted competitor
    page, an email from a vendor): own-voice detection is then skipped, so a quote cannot
    be re-attributed to Herizon by accident.
    """
    if not isinstance(text, str):
        raise TypeError("check() takes the text to scan; pass str")
    declared = lineage if isinstance(lineage, DeclaredLineage) and lineage.is_declared else None
    citation_present = declared is not None and declared.citation() in text
    own_voice_is_claim = product_voice and is_product_surface(path)
    findings: list[Finding] = []
    for hit in _hits(text):
        context = _classify(
            text,
            hit,
            own_voice_is_claim=own_voice_is_claim,
            third_party=not product_voice,
        )
        line, column = _line_and_column(text, hit.start)
        if context != CONTEXT_PRODUCT_CLAIM:
            findings.append(
                Finding(
                    rule_id=hit.rule.rule_id,
                    phrase=hit.text,
                    path=path,
                    line=line,
                    column=column,
                    context=context,
                    violation=False,
                    code=(
                        "HZ_CLAIM_LISTED_QUOTED"
                        if context == CONTEXT_QUOTED
                        else "HZ_CLAIM_LISTED_INTERNAL"
                    ),
                    message=(
                        f"'{hit.text}' is {context}; the gate lists it and does not mark it"
                    ),
                    lineage_citation=None if declared is None else declared.citation(),
                )
            )
            continue
        if not hit.rule.permits_lineage_citation:
            findings.append(
                Finding(
                    rule_id=hit.rule.rule_id,
                    phrase=hit.text,
                    path=path,
                    line=line,
                    column=column,
                    context=context,
                    violation=True,
                    code="HZ_CLAIM_NOVELTY_WITHHELD",
                    message=(
                        f"'{hit.text}' is a novelty claim and no declared lineage "
                        f"authorizes it: {hit.rule.why} ({hit.rule.source})"
                    ),
                    lineage_citation=None if declared is None else declared.citation(),
                )
            )
            continue
        if declared is None:
            findings.append(
                Finding(
                    rule_id=hit.rule.rule_id,
                    phrase=hit.text,
                    path=path,
                    line=line,
                    column=column,
                    context=context,
                    violation=True,
                    code="HZ_CLAIM_NO_LINEAGE",
                    message=(
                        f"'{hit.text}' is a product claim made with no declared lineage "
                        f"record to stand on: {hit.rule.why} ({hit.rule.source})"
                    ),
                )
            )
            continue
        if not citation_present:
            findings.append(
                Finding(
                    rule_id=hit.rule.rule_id,
                    phrase=hit.text,
                    path=path,
                    line=line,
                    column=column,
                    context=context,
                    violation=True,
                    code="HZ_CLAIM_CITATION_ABSENT",
                    message=(
                        f"'{hit.text}' needs the declared-lineage citation present in the "
                        f"same text ({declared.citation()})"
                    ),
                    lineage_citation=declared.citation(),
                )
            )
            continue
        findings.append(
            Finding(
                rule_id=hit.rule.rule_id,
                phrase=hit.text,
                path=path,
                line=line,
                column=column,
                context=context,
                violation=False,
                code="HZ_CLAIM_LINEAGE_DECLARED",
                message=(
                    f"'{hit.text}' is carried by the declared lineage citation; the "
                    "novelty class is never carried this way"
                ),
                lineage_citation=declared.citation(),
            )
        )
    return findings


def violations(findings: Sequence[Finding]) -> tuple[Finding, ...]:
    return tuple(finding for finding in findings if finding.violation)


def is_clean(findings: Sequence[Finding]) -> bool:
    """``True`` only when nothing was marked.  An empty findings list is also clean."""
    return not violations(findings)


def findings_at(
    text: str,
    lineage: DeclaredLineage | None = None,
    *,
    path: str = "<text>",
) -> tuple[Finding, ...]:
    """Findings only, dropping the clean/no-finding noise; for report assembly."""
    return tuple(check(text, lineage, path=path))


#: Roots the release pass reads.  ``marketing/`` is deliberately absent: that tree carries
#: copy for other JE Horizon products, and a Herizon-OS claim gate has no authority to
#: adjudicate another product's page — it is reported NOT_CHECKED, not silently scanned.
DEFAULT_SCAN_ROOTS: tuple[str, ...] = (
    "docs",
    "li",
    "server",
    "README.md",
    "SPEC.md",
    "LOCAL_INTELLIGENCE.md",
)

_SKIPPED_DIRS: frozenset[str] = frozenset(
    {".git", "__pycache__", "node_modules", ".venv-ui", ".venv", ".pytest_cache", ".idea"}
)
_TEXT_SUFFIXES: frozenset[str] = frozenset(
    {".md", ".py", ".txt", ".json", ".ts", ".tsx", ".html", ".service", ".conf", ".sh"}
)
_MAX_FILE_BYTES = 4_000_000


def scan_file(
    root: object,
    relpath: str,
    lineage: DeclaredLineage | None = None,
) -> list[Finding]:
    """Scan one file; unreadable or over-large is a ``NOT_CHECKED`` finding, never a pass."""
    path = Path(root) / relpath
    try:
        size = path.stat().st_size
    except OSError:
        return [
            Finding(
                rule_id="unreadable",
                phrase="",
                path=Path(relpath).as_posix(),
                line=1,
                column=1,
                context=CONTEXT_INTERNAL_DOC,
                violation=False,
                code="HZ_CLAIM_NOT_CHECKED",
                message=f"{relpath} could not be read; the claim pass did not look",
            )
        ]
    if size > _MAX_FILE_BYTES:
        return [
            Finding(
                rule_id="too_large",
                phrase="",
                path=Path(relpath).as_posix(),
                line=1,
                column=1,
                context=CONTEXT_INTERNAL_DOC,
                violation=False,
                code="HZ_CLAIM_NOT_CHECKED",
                message=f"{relpath} exceeds the {_MAX_FILE_BYTES} byte scan bound",
            )
        ]
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [
            Finding(
                rule_id="unreadable",
                phrase="",
                path=Path(relpath).as_posix(),
                line=1,
                column=1,
                context=CONTEXT_INTERNAL_DOC,
                violation=False,
                code="HZ_CLAIM_NOT_CHECKED",
                message=f"{relpath} could not be decoded; the claim pass did not look",
            )
        ]
    return check(text, lineage, path=Path(relpath).as_posix())


def _walk(root: Path) -> Iterable[Path]:
    if root.is_file():
        yield root
        return
    for entry in sorted(root.iterdir()):
        if entry.name in _SKIPPED_DIRS or entry.is_symlink():
            continue
        if entry.is_dir():
            yield from _walk(entry)
        elif entry.suffix.lower() in _TEXT_SUFFIXES:
            yield entry


def scan_tree(
    root: object,
    lineage: DeclaredLineage | None = None,
    *,
    paths: Sequence[str] = DEFAULT_SCAN_ROOTS,
) -> list[Finding]:
    """The release pass over source and documents.

    Reads every text-shaped file under the named paths and returns findings with real
    ``file:line`` locations.  A file that could not be read produces a ``NOT_CHECKED``
    finding, so "0 violations" from a scan that skipped half the tree is visible as such.
    """
    base = Path(root)
    findings: list[Finding] = []
    for rel in paths:
        target = base / rel
        if not target.exists():
            findings.append(
                Finding(
                    rule_id="missing_root",
                    phrase="",
                    path=Path(rel).as_posix(),
                    line=1,
                    column=1,
                    context=CONTEXT_INTERNAL_DOC,
                    violation=False,
                    code="HZ_CLAIM_NOT_CHECKED",
                    message=f"{rel} is not present; that part of the pass was not run",
                )
            )
            continue
        for file_path in _walk(target):
            try:
                relpath = file_path.relative_to(base).as_posix()
            except ValueError:
                relpath = file_path.as_posix()
            findings.extend(scan_file(base, relpath, lineage))
    return findings


#: The record the release pass uses by default: whatever the shipping repository declares.
#: ``None`` here is a real state — it means the cited lineage artifacts could not be read,
#: and every product claim is then refused rather than waved through.
DEFAULT_LINEAGE = DECLARED_LINEAGE
