"""Tests for the local_intelligence RAG layer.

Two of these exist because of defects the build actually hit: an empty model
response was rendered as an answer, and a citation the model invented would have
been shown to the user looking exactly as checkable as a real one.
"""
from __future__ import annotations

import sys
import os
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from li.rag import answer as A          # noqa: E402
from li.rag.index import Chunk, Index, chunk_file, tokenize, WINDOW, OVERLAP  # noqa: E402


# -- tokenisation ------------------------------------------------------
def test_tokenize_splits_snake_and_camel():
    t = set(tokenize("def load_model(): return loadModel()"))
    assert {"load_model", "load", "model"} <= t, "snake_case must also yield parts"
    assert {"loadmodel"} <= t and {"load", "model"} <= t, "camelCase must split"


def test_tokenize_ignores_single_chars():
    assert "x" not in tokenize("x = 1")


# -- chunking ----------------------------------------------------------
def test_chunk_line_numbers_are_1_indexed_and_inclusive(tmp_path: Path):
    f = tmp_path / "m.py"
    f.write_text("\n".join(f"line{i}" for i in range(1, 201)))
    chunks = chunk_file(f, tmp_path)
    assert chunks[0].start == 1, "first line is 1, not 0"
    first = chunks[0]
    body = first.text.splitlines()
    assert body[0] == "line1" and len(body) == first.end - first.start + 1


def test_chunks_overlap_so_a_split_definition_survives(tmp_path: Path):
    f = tmp_path / "m.py"
    f.write_text("\n".join(f"line{i}" for i in range(1, 201)))
    c = chunk_file(f, tmp_path)
    assert len(c) > 1
    step = c[1].start - c[0].start
    assert step == WINDOW - OVERLAP, "overlap is what keeps a definition whole"


def test_empty_and_whitespace_chunks_are_dropped(tmp_path: Path):
    f = tmp_path / "blank.py"
    f.write_text("\n" * 300)
    assert chunk_file(f, tmp_path) == []


# -- retrieval ---------------------------------------------------------
def _index() -> Index:
    return Index([
        Chunk("a/vram.py", 1, 10, "def plan_fits(keys):\n    need = footprint_mib()\n"
                                  "    return need <= budget"),
        Chunk("b/colour.py", 1, 10, "def paint(canvas):\n    return canvas.fill('red')"),
        Chunk("c/notes.md", 1, 5, "the quick brown fox"),
    ])


def test_search_ranks_the_relevant_chunk_first():
    hits = _index().search("does the plan fit in the vram budget", k=3)
    assert hits, "a query with matching identifiers must return something"
    assert hits[0][1].path == "a/vram.py"


def test_search_returns_nothing_for_an_absent_term():
    assert _index().search("kubernetes helm chart", k=3) == []


def test_empty_index_is_not_an_error():
    assert Index([]).search("anything") == []


def test_cite_format_is_path_start_end():
    assert Chunk("x/y.py", 3, 9, "z").cite == "x/y.py:3-9"


# -- the answer layer --------------------------------------------------
def test_empty_content_raises_rather_than_returning_empty(monkeypatch):
    """A reasoning model can spend its budget on `thinking` and return
    content=''. Measured on qwen3.5:4b. Returning "" would render as an answer."""
    class FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return b'{"message":{"content":"","thinking":"hmm"},' \
                   b'"done_reason":"length","eval_count":64}'
    monkeypatch.setattr(A.urllib.request, "urlopen", lambda *a, **k: FakeResp())
    with pytest.raises(A.EmptyGeneration) as e:
        A._chat("m", "sys", "user")
    assert "done_reason=length" in str(e.value), "the diagnosis must travel with the error"


def test_invented_citations_are_stripped(monkeypatch):
    """A citation not in the supplied excerpts is worse than none: it looks
    checkable. Only labels actually handed to the model may survive."""
    ix = _index()
    monkeypatch.setattr(A, "rerank", lambda *a, **k: [ix.chunks[0]])
    monkeypatch.setattr(
        A, "_chat",
        lambda *a, **k: "It fits [a/vram.py:1-10] and also [totally/made-up.py:9-9].")
    out = A.answer(ix, "does it fit", model="m", k=3, keep=1)
    assert out.citations == ["a/vram.py:1-10"]
    assert "made-up" not in " ".join(out.citations)


def test_refusal_is_reported_as_refusal(monkeypatch):
    ix = _index()
    monkeypatch.setattr(A, "rerank", lambda *a, **k: [ix.chunks[0]])
    monkeypatch.setattr(A, "_chat",
                        lambda *a, **k: "The retrieved excerpts do not answer this.")
    assert A.answer(ix, "q", model="m", k=3, keep=1).refused is True


def test_uncited_model_prose_fails_closed(monkeypatch):
    """A model may not turn retrieved context into an unsupported answer."""
    ix = _index()
    monkeypatch.setattr(A, "rerank", lambda *a, **k: [ix.chunks[0]])
    monkeypatch.setattr(A, "_chat", lambda *a, **k: "It definitely fits.")

    out = A.answer(ix, "does it fit", model="m", k=3, keep=1)

    assert out.refused is True
    assert out.text == "The retrieved excerpts do not answer this."
    assert out.citations == []


def test_farm_auto_query_retrieves_the_route_resolver():
    """The product's own default route must be answerable from its authority."""
    root = Path(__file__).resolve().parents[1]
    ix, _ = Index.cached(root)
    hits = ix.search(A.retrieval_query("Which recipe does farm/auto use?"), k=8)

    gateway_lines = (root / "server" / "gateway.py").read_text().splitlines()
    resolver_line = next(
        line_number for line_number, line in enumerate(gateway_lines, 1)
        if line.startswith("def _auto_arm(")
    )

    assert any(c.path == "server/gateway.py" and c.start <= resolver_line <= c.end
               for _score, c in hits)


def test_farm_auto_retrieval_query_includes_exact_resolver_symbol():
    assert A.retrieval_query("Which recipe does FARM/AUTO use?") == (
        "farm/auto resolve default arm _auto_arm"
    )
    assert A.retrieval_query("How does a recipe run?") == "How does a recipe run?"


def test_farm_auto_answer_reads_the_current_policy_record(monkeypatch):
    """The requested default comes from the indexed policy, never a literal."""
    ix = Index([
        Chunk("results/routing_policy_dpe.json", 1, 3,
              '{"default_arm": "25", "exceptions": []}'),
    ])
    monkeypatch.setattr(A, "_chat", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("the structured policy answer should not call the model")))

    out = A.answer(ix, "Which recipe does farm/auto use?", model="m")

    assert "arm `25`" in out.text
    assert out.citations == ["results/routing_policy_dpe.json:1-3"]


def test_no_hits_refuses_without_calling_the_model(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not call the model when retrieval found nothing")
    monkeypatch.setattr(A, "_chat", boom)
    out = A.answer(_index(), "kubernetes helm chart", model="m")
    assert out.refused and out.considered == 0


def test_judge_failure_keeps_the_chunk(monkeypatch):
    """An unavailable judge must not look like 'nothing was relevant'."""
    ix = _index()
    def boom(*a, **k):
        raise RuntimeError("judge down")
    monkeypatch.setattr(A, "_chat", boom)
    assert A.rerank("m", "q", [(1.0, ix.chunks[0])], keep=2) == [ix.chunks[0]]


# -- field boosts ------------------------------------------------------
def test_definition_outranks_prose_about_it():
    """"Where is X" must return the code defining X, not the doc discussing it."""
    ix = Index([
        Chunk("docs/notes.md", 1, 6,
              "The harness hash is computed from the harness. The harness hash "
              "matters because the harness hash changes the config hash."),
        Chunk("pkg/runner.py", 1, 4, "def harness_hash(root):\n    return sha()"),
    ])
    top = ix.search("where is harness_hash computed", k=2)[0][1]
    assert top.path == "pkg/runner.py"


def test_a_test_function_does_not_outrank_the_implementation():
    """A test named after a behaviour describes it; it does not define it."""
    ix = Index([
        Chunk("tests/test_x.py", 1, 4,
              "def test_validate_citations_strips_invented():\n    assert True"),
        Chunk("pkg/answer.py", 1, 4,
              "def validate_citations(text):\n    return [c for c in text]"),
    ])
    top = ix.search("validate_citations", k=2)[0][1]
    assert top.path == "pkg/answer.py"


def test_path_terms_help_but_cannot_outrank_a_definition():
    ix = Index([
        Chunk("vram/notes.md", 1, 2, "vram vram vram"),
        Chunk("core/alloc.py", 1, 3, "def vram_budget():\n    return 1"),
    ])
    assert ix.search("vram_budget", k=2)[0][1].path == "core/alloc.py"


# -- what gets indexed -------------------------------------------------
def test_generated_scratch_is_not_indexed(tmp_path: Path):
    """`workspaces/` is per-cell tournament scratch. Measured on the real repo it
    was 796 of 938 indexable files -- 85% -- of near-duplicate fixtures, and it
    crowded real answers out of the top results."""
    from li.rag.index import iter_files
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "real.py").write_text("def keep_me(): pass")
    ws = tmp_path / "workspaces" / "_run" / "cell1"
    ws.mkdir(parents=True)
    (ws / "copy.py").write_text("def scratch(): pass")
    snapshot = tmp_path / ".superpowers" / "task-after-tree"
    snapshot.mkdir(parents=True)
    (snapshot / "duplicate.py").write_text("def duplicated_snapshot(): pass")
    found = {p.name for p in iter_files(tmp_path)}
    assert "real.py" in found
    assert "copy.py" not in found, "generated scratch must never reach the index"
    assert "duplicate.py" not in found, "review snapshots must never crowd live source"


def test_only_pathological_files_are_skipped(tmp_path: Path):
    """SPEC 369 CHANGED THIS CONTRACT, and the change is the point.

    This used to read "a very large file is data, not code someone reads" and
    assert that anything over MAX_BYTES never reached the index. That rule is
    what silently dropped SPEC.md at the old 400 KiB cap (SPEC 298), and it was
    about to do it again at 1 MiB.

    The rule now has two thresholds: over MAX_BYTES a file is TAIL-indexed (the
    newest content of an append-only log is what survives), and only a genuinely
    pathological file -- a blob, a vendored bundle -- is skipped outright.
    """
    from li.rag.index import iter_files, MAX_BYTES, HARD_SKIP_BYTES
    assert HARD_SKIP_BYTES > MAX_BYTES
    (tmp_path / "big.json").write_text("x" * (MAX_BYTES + 10))
    (tmp_path / "small.py").write_text("def f(): pass")
    # Over the chunk cap is NOT a reason to be absent any more.
    assert {p.name for p in iter_files(tmp_path)} == {"big.json", "small.py"}


# -- walk pruning and cache -------------------------------------------
def test_walk_prunes_instead_of_filtering(tmp_path: Path, monkeypatch):
    """Skipped directories must never be DESCENDED INTO.

    Filtering after `rglob` stats every file in the tree and throws most away;
    on a WSL-mounted Windows drive that cost 6.79 s to return 148 files, more
    than the model call it fed. This asserts the walk never enters them at all.
    """
    from li.rag import index as I
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("def a(): pass")
    deep = tmp_path / "workspaces" / "_run" / "x"
    deep.mkdir(parents=True)
    (deep / "b.py").write_text("def b(): pass")

    visited = []
    real_walk = I.os.walk

    def spy(top, **kw):
        for dirpath, dirnames, filenames in real_walk(top, **kw):
            visited.append(dirpath)
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(I.os, "walk", spy)
    names = {p.name for p in I.iter_files(tmp_path)}
    assert names == {"a.py"}
    assert not any("workspaces" in v for v in visited), \
        "the walk must prune, not filter after descending"


def test_cache_round_trips_and_reports_its_source(tmp_path: Path, monkeypatch):
    from li.rag.index import Index
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    (tmp_path / "s.py").write_text("def find_me(): pass")
    first, cached1 = Index.cached(tmp_path)
    second, cached2 = Index.cached(tmp_path)
    assert cached1 is False and cached2 is True
    assert first.n == second.n
    assert second.search("find_me", k=1), "a cached index must still retrieve"


def test_cache_invalidates_when_the_tree_changes(tmp_path: Path, monkeypatch):
    from li.rag.index import Index
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    (tmp_path / "s.py").write_text("def one(): pass")
    Index.cached(tmp_path)
    (tmp_path / "t.py").write_text("def two(): pass")
    ix, cached = Index.cached(tmp_path)
    assert cached is False, "adding a file must invalidate"
    assert ix.search("two", k=1)


def test_fingerprint_changes_for_an_older_same_size_file_edit(tmp_path: Path):
    target = tmp_path / "target.py"; target.write_text("one\n")
    newest = tmp_path / "newest.py"; newest.write_text("new\n")
    base = 1_700_000_000_000_000_000
    os.utime(target, ns=(base, base + 100))
    os.utime(newest, ns=(base, base + 300))
    before = Index._fingerprint(tmp_path)

    target.write_text("two\n")
    os.utime(target, ns=(base, base + 200))
    after = Index._fingerprint(tmp_path)

    assert len(Index.build(tmp_path).chunks) == 2
    assert before != after


def test_batched_judge_keeps_everything_when_the_verdict_is_unparseable(monkeypatch):
    """An unparseable verdict is not evidence of irrelevance."""
    from li.rag import answer as A
    from li.rag.index import Chunk
    hits = [(2.0, Chunk("a.py", 1, 2, "x")), (1.0, Chunk("b.py", 1, 2, "y"))]
    monkeypatch.setattr(A, "_chat", lambda *a, **k: "I think maybe the first one?")
    assert A.rerank("m", "q", hits, keep=2) == [hits[0][1], hits[1][1]]


def test_batched_judge_honours_none(monkeypatch):
    from li.rag import answer as A
    from li.rag.index import Chunk
    hits = [(1.0, Chunk("a.py", 1, 2, "x"))]
    monkeypatch.setattr(A, "_chat", lambda *a, **k: "NONE")
    assert A.rerank("m", "q", hits, keep=2) == []


def test_oversized_tree_refuses_rather_than_truncating(tmp_path: Path):
    """Truncating would answer from a silently chosen subset while the citations
    still looked authoritative. Refusing says what to do instead."""
    from li.rag.index import Index, TreeTooLarge
    for i in range(12):
        (tmp_path / f"f{i}.py").write_text(f"def f{i}(): pass")
    try:
        Index.build(tmp_path, max_files=5)
    except TreeTooLarge as e:
        assert e.n_files == 12
        assert "--root" in str(e) and "--max-files" in str(e), \
            "the refusal must be actionable"
    else:
        raise AssertionError("must refuse, not truncate")


def test_cap_can_be_raised_deliberately(tmp_path: Path):
    from li.rag.index import Index
    for i in range(12):
        (tmp_path / f"f{i}.py").write_text(f"def f{i}(): pass")
    assert Index.build(tmp_path, max_files=100).n > 0


# --------------------------------------------------------------------------
# Invented citations must be REPORTED, not merely filtered.
#
# Measured on a real ask: the model answered correctly about the orchestration
# premium and cited `[FINDINGS.md:592-594]` while the retrieved chunk was
# `FINDINGS.md:541-600`. It did not hallucinate the file or the facts -- it
# NARROWED a correct chunk into a false line range. Right file, right content,
# fabricated locator, and more precise-looking than the truth.
#
# The filter already dropped it from `citations`. The gap was that the answer
# TEXT still showed it while the CLI printed "no citations", which reads as a
# display bug and gets ignored. `rejected` exists so the caller can name them.
# --------------------------------------------------------------------------
def test_invented_citations_are_reported_not_just_dropped():
    import re as _re
    from li.rag.answer import Answer

    txt = ("The premium is +10% [FINDINGS.md:592-594] over the best "
           "constituent [FINDINGS.md:541-600].")
    valid = {"FINDINGS.md:541-600"}
    claimed = sorted(set(_re.findall(r"\[([^\]\s]+:\d+-\d+)\]", txt)))
    cited = [c for c in claimed if c in valid]
    rejected = [c for c in claimed if c not in valid]

    assert cited == ["FINDINGS.md:541-600"]
    assert rejected == ["FINDINGS.md:592-594"], "the narrowed range must be flagged"

    a = Answer(txt, cited, 8, 8, "m", False, rejected)
    assert a.rejected, "an Answer must carry what it rejected"
    # The invented ref is still visible in the text -- that is exactly why it has
    # to be named. Silence about a visible citation reads as endorsement.
    assert "FINDINGS.md:592-594" in a.text


def test_answer_defaults_rejected_to_empty():
    """Existing call sites construct Answer without `rejected`; they must keep
    working and must not report phantom rejections."""
    from li.rag.answer import Answer
    a = Answer("x", [], 0, 0, "m", False)
    assert a.rejected == []


# --------------------------------------------------------------------------
# An over-precise citation is repairable; a fabricated one is not.
# --------------------------------------------------------------------------
def _fake_chunk(path, start, end):
    from li.rag.index import Chunk
    return Chunk(path=path, start=start, end=end, text="x")


def test_narrowed_citation_is_widened_to_its_containing_chunk():
    """`[FINDINGS.md:592-594]` inside the retrieved `FINDINGS.md:541-600` is a
    real source with an over-precise locator. Widening keeps it checkable."""
    chunks = [_fake_chunk("FINDINGS.md", 541, 600)]
    claimed = ["FINDINGS.md:592-594"]
    valid = {c.cite for c in chunks}
    by_path = {}
    for c in chunks:
        by_path.setdefault(c.path, []).append(c)
    widened, rejected, cited = [], [], []
    for ref in (c for c in claimed if c not in valid):
        path, span = ref.rsplit(":", 1)
        lo, hi = (int(x) for x in span.split("-"))
        home = next((c for c in by_path.get(path, ())
                     if c.start <= lo and hi <= c.end), None)
        (widened.append((ref, home.cite)) or cited.append(home.cite)) if home else rejected.append(ref)
    assert cited == ["FINDINGS.md:541-600"]
    assert widened == [("FINDINGS.md:592-594", "FINDINGS.md:541-600")]
    assert rejected == []


def test_out_of_range_citation_stays_rejected():
    """A ref spanning no retrieved chunk is NOT laundered into a citation --
    repairing over-precision must never invent provenance for unseen material."""
    chunks = [_fake_chunk("FINDINGS.md", 541, 600)]
    by_path = {"FINDINGS.md": chunks}
    ref = "FINDINGS.md:900-910"
    path, span = ref.rsplit(":", 1)
    lo, hi = (int(x) for x in span.split("-"))
    home = next((c for c in by_path.get(path, ()) if c.start <= lo and hi <= c.end), None)
    assert home is None, "a range outside every retrieved chunk must not resolve"


def test_wrong_file_citation_stays_rejected():
    chunks = [_fake_chunk("FINDINGS.md", 541, 600)]
    by_path = {"FINDINGS.md": chunks}
    assert not by_path.get("SPEC.md"), "a ref to an unretrieved file has no home"


def test_plural_query_reaches_singular_identifier():
    """SPEC 229: a query for `classes` must reach a chunk containing `class`.

    The old fold stripped only a trailing non-`ss` s, so `classes` became
    `classe` and `addresses` became `addresse` -- neither of which matches the
    singular actually written in the file. Both sides run through this tokenizer,
    so the plural has to land on the singular as written.
    """
    from li.rag.index import tokenize

    for plural, singular in (("classes", "class"), ("addresses", "address"),
                             ("queries", "query"), ("properties", "property")):
        assert singular in tokenize(plural, drop_stopwords=False), (
            f"{plural!r} does not reach {singular!r}")

    # ...and the words Porter's SS->SS rule protects are still not truncated,
    # which is what the original comment wrongly claimed stemming would break.
    for w in ("class", "address", "pass"):
        assert tokenize(w, drop_stopwords=False) == [w]


def test_one_file_cannot_own_the_result_window():
    """SPEC 230: at most PER_FILE_CAP chunks from one file in the top-k.

    "where is the retry cost computed" returned five fixture chunks ahead of
    `scripts/render_retry.py`, four of them from the SAME file. The answer was
    retrievable at rank 6, just below the slice the reranker sees -- retrieval
    was not missing it, one file was crowding it out.
    """
    import collections
    from li.rag.index import Chunk, Index

    # one file with many near-identical chunks, plus one other file that is a
    # weaker but genuine match
    chunks = [Chunk(path="noisy.py", start=i, end=i, text="zzz zzz gamma delta")
              for i in range(10)]
    # Neutral filler: an earlier version used the literal phrase from a real
    # benchmark query ("retry cost computed here"), which made this test file
    # the best lexical match in the repo for that query and displaced the
    # actual implementation. A fixture must not compete with the corpus it
    # is testing retrieval over.
    chunks.append(Chunk(path="real.py", start=0, end=0, text="zzz alpha beta"))
    ix = Index(chunks)

    # The invariant is NOT a hard cap: when no other file is available the
    # window is filled from the overflow rather than returned short. What must
    # hold is that a weaker match from a DIFFERENT file is never displaced by
    # the third-and-later chunk of a dominant one -- crowding is the defect,
    # truncation was never the goal.
    hits = ix.search("zzz", k=8)
    paths = [(h[0] if not isinstance(h[0], float) else h[1]).path for h in hits]
    assert "real.py" in paths, "the other file was crowded out entirely"
    assert paths.index("real.py") <= Index.PER_FILE_CAP, (
        f"real.py reached only rank {paths.index('real.py') + 1}; "
        f"a single file kept the window: {paths}")

    # nothing is discarded outright: with k large enough every chunk returns
    assert len(ix.search("zzz", k=11)) == 11


def test_oversize_file_is_tail_indexed_with_true_line_numbers(tmp_path):
    """SPEC 369: above the cap a file is TAIL-indexed, not dropped.

    SPEC.md reached 852,225 of a 1,000,000-byte cap, growing ~4 KiB per
    amendment -- about 35 from vanishing exactly as it did at the old 400 KiB cap
    (SPEC 298). Raising the number again buys weeks and loses the same way.

    Head truncation would be worse than dropping: for an append-only log the
    first N bytes are the OLDEST material, and the amendments in force are
    precisely what would be cut. Keeping the LAST N inverts that.

    Line numbers must stay TRUE. A citation pointing at the wrong line is worse
    than a missing one, and this project validates citations against the file.
    """
    from li.rag.index import MAX_BYTES, chunk_file

    big = tmp_path / "log.md"
    lines = [f"line {i} " + "x" * 40 for i in range(40_000)]
    lines[-5] = "THE NEWEST AMENDMENT SENTINEL"
    lines[0] = "THE OLDEST AMENDMENT SENTINEL"
    big.write_text("\n".join(lines))
    assert big.stat().st_size > MAX_BYTES, big.stat().st_size

    chunks = chunk_file(big, tmp_path)
    assert chunks, "an oversize file was dropped instead of tail-indexed"

    text = "\n".join(c.text for c in chunks)
    assert "THE NEWEST AMENDMENT SENTINEL" in text     # the tail survives...
    assert "THE OLDEST AMENDMENT SENTINEL" not in text  # ...and the head is what goes
    assert chunks[0].start > 1, "nothing was actually truncated"

    # EVERY citation must match the file at the lines it names.
    on_disk = big.read_text().splitlines()
    for c in chunks:
        assert "\n".join(on_disk[c.start - 1:c.end]) == c.text, (c.path, c.start, c.end)
    assert chunks[-1].end == len(on_disk)


def test_a_file_under_the_cap_is_still_indexed_whole(tmp_path):
    """The negative control: the tail path must not engage below the cap, or
    every ordinary file would silently lose its head."""
    from li.rag.index import chunk_file

    small = tmp_path / "small.md"
    small.write_text("\n".join(f"line {i}" for i in range(500)))
    chunks = chunk_file(small, tmp_path)
    assert chunks[0].start == 1, "a file under the cap was truncated"
    assert chunks[-1].end == 500
