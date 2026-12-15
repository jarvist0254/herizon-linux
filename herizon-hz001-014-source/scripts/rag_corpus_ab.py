#!/usr/bin/env python3
"""Measure what each corpus option costs, on BOTH query kinds.

SPEC 547. The option matrix for the index (drop receipts / drop the records /
raise MAX_BYTES) was decided across four amendments, each measuring one cell,
and twice I published a verdict the evidence did not carry -- because a corpus
change helps one query kind and hurts the other, and pricing one side always
looks conclusive.

So both kinds are measured together, here, and written to a receipt:

  CODE   docstring queries over the repo's own functions, name stripped
  RECORD one query per heading in the prefix MAX_BYTES currently drops

Read-only and GPU-free -- retrieval is lexical. Slow enough (it rebuilds the
index once per arm) that it is a deliberate run, not an audit step.
"""
import ast
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import li.rag.index as IX                                          # noqa: E402
from li.rag.index import Index, SKIP_DIRS                          # noqa: E402

RECEIPT = ROOT / "results/rag_corpus_ab.json"


def code_queries() -> list[tuple[str, str]]:
    """One query per public function docstring, with the name stripped out."""
    out = []
    for p in sorted(ROOT.rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if any(x in SKIP_DIRS for x in p.parts):
            continue
        if rel.startswith("tests/") or "/fixtures" in rel:
            continue
        try:
            tree = ast.parse(p.read_text(errors="ignore"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, ast.FunctionDef) or n.name.startswith("_"):
                continue
            doc = (ast.get_docstring(n) or "").strip().split("\n")[0].strip()
            if len(doc.split()) < 5:
                continue
            bad = {n.name.lower(), *[w for w in n.name.lower().split("_") if len(w) > 2]}
            q = " ".join(w for w in doc.split() if w.strip(".,`:()").lower() not in bad)
            if len(q.split()) >= 5:
                out.append((rel, q))
    return out


def record_queries() -> list[tuple[str, str]]:
    """One query per heading inside the prefix the cap currently drops."""
    s = (ROOT / "SPEC.md").read_text()
    cut = len(s) - IX.MAX_BYTES
    if cut <= 0:
        return []
    out = []
    for m in re.finditer(r"(?m)^#{2,3} ([0-9.]+)\.? (.+)$", s[:cut]):
        title = m.group(2).strip()
        if len(title.split()) >= 4:
            out.append(("SPEC.md", title))
    return out


def _hit(ix, want: str, q: str, k: int) -> bool:
    return any(want in str(getattr(c, "path", getattr(c, "file", "")))
               for _s, c in ix.search(q, k=k))


def score(ix, qs, k) -> tuple[int, int]:
    return sum(1 for want, q in qs if _hit(ix, want, q, k)), len(qs)


def main() -> int:
    base = IX.MAX_BYTES
    code, rec = code_queries(), record_queries()
    full = Index.build(ROOT)

    def path_of(c):
        return str(getattr(c, "path", getattr(c, "file", "")))

    #: LIST-KIND: definition -- the corpus options, each a filter over chunks.
    ARMS = [
        ("status quo", lambda c: True, base),
        ("(a) drop receipts", lambda c: not path_of(c).startswith("results/"), base),
        ("(b) drop SPEC+LOOP_STATE",
         lambda c: pathlib.Path(path_of(c)).name not in ("SPEC.md", "LOOP_STATE.md"), base),
        ("(c) raise MAX_BYTES", None, 3_000_000),
    ]
    rows = []
    for label, keep, mb in ARMS:
        if keep is None:
            IX.MAX_BYTES = mb
            ix = Index.build(ROOT)
            IX.MAX_BYTES = base
        else:
            ix = Index(chunks=[c for c in full.chunks if keep(c)])
        ch, cn = score(ix, code, 1)
        rh, rn = score(ix, rec, 3)
        rows.append({"arm": label, "max_bytes": mb, "chunks": len(ix.chunks),
                     "code_at1": ch, "code_n": cn,
                     "record_at3": rh, "record_n": rn})
        print(f"  {label:<26} {len(ix.chunks):>5} chunks  "
              f"code@1 {ch}/{cn} ({ch/cn:.0%})  record@3 {rh}/{rn} "
              f"({(rh/rn) if rn else 0:.0%})")
    RECEIPT.write_text(json.dumps({"rows": rows, "max_bytes_default": base},
                                  indent=2) + "\n")
    print(f"  wrote {RECEIPT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
