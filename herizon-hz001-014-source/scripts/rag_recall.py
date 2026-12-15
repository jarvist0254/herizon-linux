#!/usr/bin/env python3
"""Measure `li ask`'s RETRIEVAL on queries derived from the codebase itself.

The RAG layer had no quality number. §230 fixed a crowding defect found from a
single question I happened to ask, which is exactly the sample size this project
convicts elsewhere -- so the queries here are generated MECHANICALLY from real
function definitions rather than chosen by hand. A benchmark whose questions the
author picked is a benchmark the author can flatter.

For each sampled `def NAME`, ask "where is NAME defined" and record the rank of
the file that actually defines it. Reports recall@1/3/5/8 and the misses, which
are the useful part.
"""
import argparse
import ast
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from li.rag.index import Index, SKIP_DIRS

ROOT = pathlib.Path(__file__).resolve().parent.parent
STRIDE = 7          # deterministic sample, no RNG (scripts cannot use random here)
MIN_NAME = 6        # one- and two-word names are ambiguous by nature


def defs() -> list[tuple[str, str]]:
    out = []
    for p in sorted(ROOT.rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if rel.startswith("tests/") or "/fixtures" in rel:
            continue
        try:
            tree = ast.parse(p.read_text(errors="ignore"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and len(node.name) >= MIN_NAME \
                    and not node.name.startswith("_"):
                out.append((node.name, rel))
    return out


def doc_queries() -> list[tuple[str, str, str]]:
    """The harder half: describe the thing in English, never name it.

    "where is NAME defined" is close to tautological -- the query carries the
    identifier and the index has a DEF_BOOST built for exactly that. It measures
    the easy case. The query that actually failed in §230 was conceptual, so this
    uses each function's own first docstring sentence as the query and STRIPS the
    function name out of it, leaving only the description. No hand-written
    questions, and nothing the retriever can win on a literal match.
    """
    out = []
    for p in sorted(ROOT.rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if rel.startswith("tests/") or "/fixtures" in rel:
            continue
        try:
            tree = ast.parse(p.read_text(errors="ignore"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
                continue
            doc = ast.get_docstring(node) or ""
            first = doc.strip().split("\n")[0].strip()
            if len(first.split()) < 5:
                continue
            # strip the name and its parts so the query cannot leak the answer
            bad = {node.name.lower(), *[w for w in node.name.lower().split("_") if len(w) > 2]}
            words = [w for w in first.split() if w.strip(".,`:()").lower() not in bad]
            q = " ".join(words)
            if len(q.split()) >= 5:
                out.append((node.name, rel, q))
    return out


def judge_retention(ix, sample, dq, limit: int = 10) -> None:
    """Does the judge KEEP a target retrieval already found?

    §232 watched a resident 3B judge return one wrong chunk out of eight and
    concluded the judge was the weak stage. That was one query. This asks the
    same question over the mechanical set: of the queries where retrieval put the
    target in the top 8, how many survive into the four the answerer sees.

    Opt-in (`--judge`) because it costs one model call per query and would both
    slow every audit and compete with a running tournament for the card.
    """
    from li.rag.answer import rerank
    from li import power

    # `power.loaded()` now windows an empty reading itself while a runner is
    # live (§235), so this no longer loops here. Two mechanisms for one problem
    # is how they drift apart.
    live = power.loaded()
    if not live:
        print("\n-- judge retention: SKIPPED, nothing resident --")
        return
    model = max(live, key=lambda m: m.get("size_vram") or m.get("size") or 0).get("name")
    qs = [(f"where is {n} defined", f) for n, f in sample][:limit]
    qs += [(q, rel) for _n, rel, q in dq][:limit]
    kept = elig = 0
    lost = []
    for q, want in qs:
        hits = ix.search(q, k=8)
        paths = [(h[0] if not isinstance(h[0], float) else h[1]).path for h in hits]
        if want not in paths:
            continue
        elig += 1
        picks = rerank(model, q, hits, keep=4, batch=True)
        if any(c.path == want for c in picks):
            kept += 1
        else:
            lost.append((want, paths.index(want) + 1))
    print(f"\n-- judge retention (model: {model}) --")
    print(f"  retrievable in top-8: {elig}/{len(qs)}")
    print(f"  kept in the 4 the answerer sees: {kept}/{elig} = "
          f"{100 * kept / max(elig, 1):.0f}%")
    for want, r in lost[:5]:
        print(f"  dropped: rank {r}  {want}")
    print("  NOTE: the judge is whatever model the tournament has resident, so this")
    print("  number moves with the grid. §232 saw 1-of-4 with a 3B judge on ONE")
    print("  query; that is variance across model AND query set, not evidence that")
    print("  a larger judge is better -- the two were never compared on one set.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", action="store_true",
                    help="also measure judge retention (costs one model call per query)")
    args = ap.parse_args()
    alld = defs()
    # a name defined in more than one file has no single right answer
    seen: dict[str, set] = {}
    for n, f in alld:
        seen.setdefault(n, set()).add(f)
    uniq = [(n, f) for n, f in alld if len(seen[n]) == 1]
    sample = uniq[::STRIDE]
    ix = Index.build(ROOT)
    ranks, misses = [], []
    for name, rel in sample:
        hits = ix.search(f"where is {name} defined", k=8)
        paths = [(h[0] if not isinstance(h[0], float) else h[1]).path for h in hits]
        r = next((i for i, p in enumerate(paths, 1) if p == rel), None)
        ranks.append(r)
        if r is None or r > 3:
            misses.append((name, rel, r, paths[:3]))
    n = len(ranks)
    for k in (1, 3, 5, 8):
        hit = sum(1 for r in ranks if r and r <= k)
        print(f"  recall@{k}: {hit}/{n} = {100*hit/n:.0f}%")
    print(f"\n{len(misses)} query(ies) outside the top 3:")
    for name, rel, r, top in misses[:12]:
        print(f"  {name:<28} want {rel:<34} got rank {r}")

    print("\n-- conceptual: the docstring as the query, name stripped --")
    dq = doc_queries()[::STRIDE]
    dranks, dmiss = [], []
    for name, rel, q in dq:
        hits = ix.search(q, k=8)
        paths = [(h[0] if not isinstance(h[0], float) else h[1]).path for h in hits]
        r = next((i for i, p in enumerate(paths, 1) if p == rel), None)
        dranks.append(r)
        if r is None or r > 3:
            dmiss.append((name, rel, r, paths[:2]))
    dn = len(dranks)
    for k in (1, 3, 5, 8):
        hit = sum(1 for r in dranks if r and r <= k)
        print(f"  recall@{k}: {hit}/{dn} = {100*hit/dn:.0f}%")
    print(f"\n{len(dmiss)} conceptual query(ies) outside the top 3 (first 10):")
    for name, rel, r, top in dmiss[:10]:
        print(f"  {name:<26} want {rel:<30} rank {str(r):<5} got {top[0] if top else '-'}")

    # -- path-shaped queries ---------------------------------------------
    # The two modes above never mention a path, so they cannot see PATH_BOOST at
    # all: switching it between full-path, filename-only and OFF moved nothing.
    # That is a hole in the benchmark, not proof the boost is inert -- "my test
    # did not notice" is the weakest possible reason to delete a feature. A user
    # asking about `routing_policy` is asking a path-shaped question, so here is
    # one query per sampled file: its own basename, which names no symbol.
    print("\n-- path-shaped: the file's basename as the query --")
    files = []
    for _n, rel in sample:
        if rel not in files:
            files.append(rel)
    pranks = []
    for rel in files:
        stem = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        hits = ix.search(stem, k=8)
        paths = [(h[0] if not isinstance(h[0], float) else h[1]).path for h in hits]
        pranks.append(next((i for i, p_ in enumerate(paths, 1) if p_ == rel), None))
    pn = len(pranks)
    for k in (1, 3, 8):
        hit = sum(1 for r in pranks if r and r <= k)
        print(f"  recall@{k}: {hit}/{pn} = {100 * hit / max(pn, 1):.0f}%")

    # -- who occupies the answerer's four slots ---------------------------
    # `li ask` shows the answerer keep=4 excerpts. Test and fixture content had
    # displaced the real answer in two separate failures (§230, §232), which
    # looked like grounds for excluding them from the index. Measured instead:
    # share of slots against share of the index. A ratio near 1.0 means present
    # in proportion, not crowding -- and that is a reason NOT to make the change.
    import collections as _c
    def _kind(p_):
        if "/fixtures" in p_:
            return "fixture"
        return "test" if p_.startswith("tests/") else "source"
    _idx = _c.Counter(_kind(c.path) for c in ix.chunks)
    _itot = sum(_idx.values()) or 1
    _slots = _c.Counter()
    _allq = [(f"where is {n} defined", f) for n, f in sample]
    _allq += [(q, rel) for _n, rel, q in dq]
    for _q, _want in _allq:
        for _h in ix.search(_q, k=4):
            _ch = _h[0] if not isinstance(_h[0], float) else _h[1]
            _slots[_kind(_ch.path)] += 1
    _stot = sum(_slots.values()) or 1
    print("\n-- composition of the answerer's top-4 slots --")
    print(f"  {'kind':<9}{'index':>9}{'slots':>9}{'ratio':>8}")
    for _k in ("source", "test", "fixture"):
        _a, _b = 100 * _idx[_k] / _itot, 100 * _slots[_k] / _stot
        print(f"  {_k:<9}{_a:>8.1f}%{_b:>8.1f}%{(_b / _a if _a else 0):>8.2f}")
    print("  ratio ~1.0 = proportional, not crowding. Targets here are all source")
    print("  files, so `source` is high by construction; the informative rows are")
    print("  test and fixture against their OWN index share.")
    if args.judge:
        judge_retention(ix, sample, dq)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
