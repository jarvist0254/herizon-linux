"""One place that writes a generated block into a document.

SPEC 530. Five renderers written in this session each carried their own copy of
the same eight lines: replace between BEGIN and END if the block exists, else
splice before an anchor. That is the two-implementations family (SPEC 424) at
five copies, written while the session was busy finding it elsewhere.

It also holds the whitespace-tolerant anchor search. Four needles failed on line
wraps this session -- `flat()` exists in the audit for exactly that and the
renderers could not reach it, so the fix kept being re-typed rather than reused.
"""
from __future__ import annotations

import re
from pathlib import Path


def _flat(text: str) -> str:
    """Collapse runs of whitespace so a wrapped phrase matches an unwrapped one."""
    return re.sub(r"\s+", " ", text)


def find_anchor(hay: str, needle: str) -> int:
    """Index of `needle` in `hay`, tolerating line wraps inside the needle.

    Returns -1 when absent. The exact match is tried first so an anchor that is
    already unambiguous costs nothing; the flattened search runs only on failure
    and maps back through a cumulative offset, because the caller needs an index
    into the ORIGINAL text and not into a normalised copy of it.
    """
    i = hay.find(needle)
    if i >= 0:
        return i
    flat_needle = _flat(needle)
    # Walk the original, building the flattened form and remembering where each
    # flattened character came from.
    out, back = [], []
    prev_ws = False
    for pos, ch in enumerate(hay):
        if ch.isspace():
            if prev_ws:
                continue
            out.append(" ")
            back.append(pos)
            prev_ws = True
        else:
            out.append(ch)
            back.append(pos)
            prev_ws = False
    j = "".join(out).find(flat_needle)
    return back[j] if j >= 0 else -1


def write_block(doc: Path, begin: str, end: str, body: str,
                anchor: str = "<!-- BEGIN INFRA",
                replaces: tuple[str, str] | None = None) -> None:
    """Put `body` between `begin`/`end` in `doc`, creating the block if needed.

    `replaces` is an optional (first, last) pair of PROSE phrases the block is
    taking over from; the span between them is removed on first render. Both are
    matched through `find_anchor`, so a phrase wrapped across lines still hits.
    """
    s = doc.read_text()
    if begin in s and end in s:
        s = s[:s.index(begin)] + body + s[s.index(end) + len(end):]
    elif replaces:
        first, last = replaces
        i = find_anchor(s, first)
        j = find_anchor(s, last)
        if i >= 0 and j >= 0:
            s = s[:i] + body + s[j + len(last):]
        else:
            s = s.replace(anchor, body + "\n\n" + anchor, 1)
    else:
        if anchor not in s:
            # SPEC 547.1: A SILENT NO-OP IS THE WORST OUTCOME HERE. `str.replace`
            # with an absent needle returns the string unchanged, so this helper
            # would write the file back untouched and the renderer would print
            # "regenerated" having done nothing. That is §498's defect inside
            # the helper built to stop §530's -- fail where a reader sees it.
            raise ValueError(
                f"{doc.name}: no block {begin!r} to replace and anchor "
                f"{anchor!r} not found -- nothing would be written")
        s = s.replace(anchor, body + "\n\n" + anchor, 1)
    doc.write_text(s)
