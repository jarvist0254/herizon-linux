"""Find retracted claims still asserted somewhere live.

SPEC 76 caught the report generating a sentence that SPEC 69 had retracted: the
correction reached the record and not the surface a reader sees. A retraction
that lives only where it was made is not a retraction.

Each entry pairs a retracted claim's signature with where it is legitimately
discussed (the amendment recording it) so historical mentions are not flagged as
live assertions -- the point is to find code and prose that still ASSERT it, not
to erase the history of having believed it.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: (label, regex that matches a LIVE assertion, files allowed to contain it)
RETRACTIONS = [
    ("activation is ~1970 MiB (actually ~283)",
     r"activation[^.\n]{0,40}1,?9[67]\d", {"SPEC.md", "LOOP_STATE.md"}),
    ("the 14B does not justify its footprint (true per-GB only)",
     r"14B does not justify its footprint", {"SPEC.md", "LOOP_STATE.md"}),
    ("TDR inherits the test suite's blindness (it was the model)",
     r"inherits (that|the) suite'?s blindness", {"SPEC.md", "LOOP_STATE.md"}),
    ("q4_K_M is the operating point (it is Q3_K_M)",
     r"`?q4_K_M`? is the operating point", {"SPEC.md", "LOOP_STATE.md"}),
    ("arm 10 legacy needs 16,199 MiB (it is 14,547)",
     r"16,?199", {"SPEC.md", "LOOP_STATE.md"}),
    ("an inversion shows the slates differ in competence",
     r"slates differ in competence", {"SPEC.md", "LOOP_STATE.md"}),
    ("harness and IDE cannot both have the GPU (they can, at a latency cost)",
     r"cannot both have", {"SPEC.md", "LOOP_STATE.md"}),
    ("every load-bearing number is verified (coverage is ~28%)",
     r"every load-bearing number in FINDINGS\.md verified", {"SPEC.md", "LOOP_STATE.md"}),
    # SPEC 506. §499 wrote this of all 203 cells flagged `notes.failed: true`.
    # 54 of them generated -- one 30,566 tokens at 148 tok/s -- because the flag
    # is ANY-SLOT, not "the cell produced nothing". Registered because the stale
    # sentence had already been copied into the boundary patch plan, where an
    # implementer would have built the wrong condition from it: the test is
    # `failed AND no output`, never `failed` alone.
    # SPEC 545. §541 said tail-indexing had put the earliest AMENDMENTS out of
    # reach. Measured: every `## §n` heading is inside the retained tail; what
    # is dropped is the specification proper (title, central hypothesis,
    # hardware ground truth, model slate, through §71).
    # SPEC 547/548. §542 judged option (a) from the code column alone.
    # SPEC 550. §512.1 established it is TWO metrics, not three -- wall_s is
    # charged back by charge_timeouts(). The heading kept the retracted number.
    ("timeouts cost nothing in three of the six metrics (it is two)",
     r"nothing in three of the six", {"SPEC.md", "LOOP_STATE.md"}),
    ("dropping the receipts is not the lever (it improves both measured axes)",
     r"receipts.{0,40}not the lever", {"SPEC.md", "LOOP_STATE.md"}),
    ("the earliest amendments are no longer retrievable (they all are)",
     r"earliest amendments are no longer retrievable", {"SPEC.md", "LOOP_STATE.md"}),
    ("nothing answered in any of the 203 flagged cells (54 generated)",
     r"[Nn]othing answered in any of them", {"SPEC.md", "LOOP_STATE.md"}),
    # SPEC 500/501. `require_fit` reads a footprint measured UNDER OFFLOAD, so
    # the margin never established residency -- and §500 measured 216 cells
    # admitted at negative headroom, so it does not establish refusal either.
    ("the model fits resident at every context (the table fits, the card does not)",
     r"fits resident at every context", {"SPEC.md", "LOOP_STATE.md"}),
]

SCAN = [p for p in ROOT.rglob("*") if p.is_file()
        and p.suffix in {".py", ".md", ".sh"}
        and "__pycache__" not in str(p)
        and "results" not in p.parts
        and "workspaces" not in p.parts
        # This file states every retracted claim by construction.
        and p.name != "retraction_audit.py"]

#: A match inside a NEGATION is a correction, not an assertion. Without this the
#: audit flags the very sentence that does the retracting -- and a guard with
#: false positives is one nobody reads (SPEC 64.1).
NEGATORS = re.compile(
    r"\b(not|never|no longer|NOT|retract|corrected|wrong|false|instead of|"
    r"rather than|was mistaken|does not|isn't|is not)\b", re.I)


def _is_negated(line: str, span: tuple[int, int]) -> bool:
    """True if a negator appears in the same clause, before the match.

    Clause-scoped rather than line-scoped: a line can assert one thing and deny
    another, and taking the whole line would let an unrelated 'not' excuse a live
    assertion."""
    before = line[:span[0]]
    clause = re.split(r"[.;:]", before)[-1]
    if NEGATORS.search(clause):
        return True
    # SPEC 507: A SOURCE COMMENT QUOTING A RETRACTION IS NOT ASSERTING IT.
    # Registering §506's retraction fired on three lines that were CORRECTING
    # the claim: two comments explaining why the sentence was wrong, and the
    # check that asserts the sentence is absent (`"..." not in _cc506`). This is
    # the detector-matching-its-own-documentation family the record has now hit
    # fifteen times -- and the remedy each time is the same: judge the line by
    # what it DOES, not by what it contains.
    # A `#` comment is not the artifact speaking, and `not in` is a negation the
    # clause split cannot see because it sits AFTER the match.
    if line.lstrip().startswith("#"):
        return True
    after = line[span[1]:]
    return bool(re.match(r"\s*[\"\']?\s*(not in|is not|!=)", after))


#: Retracted claims that can appear in a FILENAME. Separate from the prose
#: patterns because a name has no clause to negate in -- `_desktop_vram.jsonl`
#: asserts its cause with no room to say "not". A filename is an assertion with a
#: long half-life: it survives every reading of the document that corrected it,
#: and nothing in a directory listing carries a retraction (SPEC 83.2).
NAME_RETRACTIONS = [
    ("desktop VRAM was the cause (it was orphaned llama-server processes)",
     r"desktop_vram"),
    ("q4_K_M was the operating point (it is Q3_K_M)", r"q4_?k_?m_operating"),
]


def scan_names() -> list[str]:
    hits = []
    for f in ROOT.rglob("*"):
        if "__pycache__" in str(f) or ".git" in f.parts:
            continue
        for label, pattern in NAME_RETRACTIONS:
            if re.search(pattern, f.name, re.I):
                hits.append(f"{f.relative_to(ROOT)}  [name asserts: {label}]")
    return hits


def main() -> int:
    live: list[str] = []
    for label, pattern, allowed in RETRACTIONS:
        rx = re.compile(pattern, re.I)
        for f in SCAN:
            if f.name in allowed:
                continue
            try:
                text = f.read_text(errors="replace")
            except Exception:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                m = rx.search(line)
                if m and not _is_negated(line, m.span()):
                    rel = f.relative_to(ROOT)
                    live.append(f"{rel}:{i}  [{label}]\n      {line.strip()[:110]}")
    name_hits = scan_names()
    print(f"scanned {len(SCAN)} file bodies for {len(RETRACTIONS)} retracted claims, "
          f"and all filenames for {len(NAME_RETRACTIONS)} more")
    if name_hits:
        print(f"\n{len(name_hits)} FILENAME(S) ASSERTING A RETRACTED CLAIM:")
        for h in name_hits:
            print(f"  {h}")
        live.extend(name_hits)
    if live:
        print(f"\n{len(live)} LIVE ASSERTION(S) OF A RETRACTED CLAIM:")
        for l in live:
            print(f"  {l}")
        return 1
    print("no retracted claim is still asserted outside the records that retracted it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
