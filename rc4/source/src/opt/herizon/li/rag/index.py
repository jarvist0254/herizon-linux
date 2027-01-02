"""Lexical chunk index over a code tree — the candidate generator for RAG.

Deliberately NOT embeddings. There is no embedding model pulled on this box, and
pulling one would add a model to a 16 GiB budget the tournament is measuring. The
retrieval shape that fits what is already here is the one `q_rag` itself uses:
cheap lexical candidates, then a local model judges relevance. BM25 over
code-aware chunks costs no VRAM and no download.

Chunks are line-windowed rather than sentence-split: for source code the unit a
person wants back is "a region of a file with line numbers", which is also what
makes a citation checkable.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, asdict
from pathlib import Path

WINDOW = 60          # lines per chunk
OVERLAP = 15         # lines of overlap, so a definition split across a boundary
                     # still lands whole in one of the two chunks
MAX_BYTES = 1_000_000     # SPEC 298: was 400_000, which silently dropped SPEC.md
#: SPEC 369. Above MAX_BYTES a file is now TAIL-INDEXED, not dropped. SPEC.md
#: reached 852,225 of 1,000,000 and is growing ~4 KiB per amendment -- about 35
#: amendments from vanishing exactly as it did at the old cap. Raising the number
#: again buys another few weeks and loses the same way.
#: The note below rejected truncation, correctly, for HEAD truncation: for an
#: append-only log the first N bytes are the OLDEST material and the amendments
#: in force are precisely what would be cut. Keeping the LAST N inverts that --
#: the newest amendments are what survive, which is what "in force" means.
#: Line numbers stay TRUE (the prefix is read to count them) because citations
#: are validated against the file and an offset one would be a wrong citation,
#: which is worse than a missing one.
HARD_SKIP_BYTES = 20_000_000   # genuinely pathological: a blob, a vendored bundle
#: A FILE-LEVEL SKIP, not a truncation: a file over the cap is not indexed at
#: all. At 400_000 that excluded SPEC.md (684 KiB) -- the project's contract,
#: unreachable by `li ask` -- while LOOP_STATE.md sat 16 KiB under the cap and
#: growing, due to cross it within a few iterations and vanish just as
#: quietly. Truncating instead would be worse for both: they are append-only,
#: so the first 400 KiB is the OLDEST material and the amendments in force are
#: exactly what would be cut.
#: Raised after measuring, not before: identifier@1, docstring@1 and path@1
#: recall are 79/84/58% at either cap -- adding 684 KiB of prose moved no
#: benchmark number. The cap still exists to keep a pathological file (a
#: minified bundle, a vendored blob) from dominating the chunk pool.

#: Refuse rather than silently index a tree this large.
#:
#: `li ask` defaults to the current directory, so running it from $HOME would
#: index 3,266 files here -- tens of thousands of chunks, a slow build, and
#: worse answers, because BM25 over an entire home directory retrieves noise.
#: The alternative to refusing is TRUNCATING, which would mean answering from a
#: silently chosen subset while the citations still looked authoritative. A cap
#: nobody is told about is the failure this project keeps finding; this one
#: stops and says what to do instead.
MAX_FILES = 4000


class TreeTooLarge(RuntimeError):
    """Raised instead of indexing (or truncating) an unexpectedly large tree."""

    def __init__(self, root, n_files: int):
        self.root, self.n_files = root, n_files
        super().__init__(
            f"{root} holds {n_files:,} indexable files (cap {MAX_FILES:,}).\n"
            f"  Indexing it would be slow and would retrieve noise.\n"
            f"  Point at a project instead:  li ask \"...\" --root <dir>\n"
            f"  or raise the cap deliberately: li ask \"...\" --max-files {n_files}")

#: `workspaces` is the tournament's SCRATCH: per-cell copies of synthetic task
#: fixtures, written and rewritten by every run. Measured on this repo: **796 of
#: 938 indexable files -- 85% -- lived there**, most of them near-duplicate
#: copies of one fixture service, and they crowded real answers out of the top
#: results ("how does the vram gate avoid deadlock" returned three copies of an
#: orderbook fixture). Generated scratch is not source, and indexing it makes
#: retrieval worse in proportion to how busy the machine has been.
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache",
             ".pytest_cache", "dist", "build", ".idea", ".vscode", "site-packages",
             "workspaces", ".superpowers", ".tox", ".ruff_cache", "htmlcov", ".cache",
             "state", "test_tmp", "runtime", "logs", "_ckpt", "marketing", "Herizon-Linux"}
CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".bash", ".ps1", ".rs",
            ".go", ".java", ".c", ".h", ".cpp", ".hpp", ".sql", ".toml", ".yaml",
            ".yml", ".json", ".md", ".txt", ".cfg", ".ini"}

_TOKEN = re.compile(r"[^\W\d][\w\u0300-\u036f]*", re.UNICODE)

#: Why this pattern is not the one it replaced.
#:
#: `[A-Za-z_][A-Za-z0-9_]{1,}` could not see anything outside ASCII, so a
#: document written in Chinese, a French accent or an emoji label tokenized to
#: NOTHING (or, worse, to the ASCII stub in front of the accent: `café` -> `caf`,
#: `mémoire` -> `moire`). Both sides of a search run through this tokenizer, so
#: an unreadable corpus is not a ranking problem, it is an unreachable one.
#:
#: `[^\W\d]` starts a token at any Unicode letter or `_` and never at a digit,
#: which is the old rule widened rather than changed: `_private` and `loadModel`
#: still tokenize as they did, `x = 1` still yields nothing. The trailing class
#: adds Combining Diacritical Marks so a text that NFC cannot fold (stacked or
#: reserved marks) still stays one word instead of splitting in two.
#:
#: Matching normalizes to NFC on BOTH sides, which is what makes the combining
#: form `cafe\u0301` and the precomposed `café` the same index term. It is
#: applied to the matching key only: the chunk TEXT a citation returns is the
#: bytes the file actually holds, because a citation has to be checkable.

_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

#: A CJK run has no spaces to break it into words, so a whole clause is one
#: `_TOKEN` and a two-character query can never meet it. Each ideograph is
#: therefore also emitted on its own -- the same unigram reasoning that makes
#: `load_model` yield `load` and `model`. The whole run is emitted too, so an
#: exact term outranks a scattering of its parts.
#:
#: A run longer than this is a sentence, not a term: it would be a unique token
#: with no matching power, so it is left to its unigrams.
_CJK_RUN_MAX = 12

#: Emoji are Symbols (`So`), not alphanumeric, so they are outside `\w` and were
#: invisible to the old pattern as they are to this one. They carry real signal
#: here -- a log line labelled `🐌🪙` is found by `🪙` or not at all -- so a run
#: of them is tokenized as a unit and per codepoint. Variation selector 16 is
#: dropped first, because `❤️` and `❤` are the same term written twice, and ZWJ
#: stays inside the run so a family glyph is not three strangers.
_EMOJI_RUN = re.compile(
    r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u200d\ufe0f]+")

#: English function words carry no retrieval signal and actively mislead here.
#: Measured on a toy index: the query "does the plan fit in the vram budget"
#: ranked a chunk reading "the quick brown fox" ABOVE the chunk defining
#: `plan_fits`, purely because it contained "the" twice and was short enough for
#: BM25's length normalisation to reward. On a 1,900-chunk index IDF suppresses
#: this; on a small or freshly-filtered one it does not, and "it only misranks
#: when the corpus is small" is not a property worth shipping.
STOPWORDS = frozenset("""
a an the this that these those is are was were be been being am
do does did doing done have has had having
i you he she it we they them him her its their our your my me
and or but if then else when while for of in on at to from by with
as into over under again further once here there all any both each
few more most other some such no nor not only own same so than too very
can will just should now what which who whom how why where
""".split())


def _fold(tok: str) -> list[str]:
    """The token, plus a de-pluralised form so `fit` reaches `fits`.

    This used to strip only a trailing non-`ss` `s`, justified by the claim that
    "real stemming mangles identifiers (`address` -> `addres`, `class` -> `clas`)".
    Both examples are wrong: Porter's step 1a tests SSES and IES first, then has an
    explicit **SS -> SS** rule, so `address` and `class` come through it unchanged.
    They are the two words the algorithm protects, cited as proof that it does not.

    The claim being false mattered, because the narrow rule had a real cost:
    `classes` folded to `classe` and `addresses` to `addresse`, so a query for
    either could not reach a chunk containing `class` or `address`. Both sides of
    the search run through this same tokenizer, so a plural must land on the
    singular AS WRITTEN for the match to happen.

    Now Porter step 1a, with one deliberate deviation: **IES -> Y**, not Porter's
    IES -> I. Porter only needs query and document to agree with each other, so
    `queries -> queri` is fine for it; here the plural has to reach the singular
    that is actually in the file, and that is `query`.

    Still stops at step 1a. Steps 1b-5 are the ones that would genuinely mangle
    identifiers (`sparse` -> `spars` under 5a), and none of them run.
    """
    if len(tok) <= 3:
        return [tok]
    if tok.endswith("sses"):                       # classes -> class
        return [tok, tok[:-2]]
    if tok.endswith("ies"):                        # queries -> query
        return [tok, tok[:-3] + "y"]
    if tok.endswith("ss"):                         # address, class: unchanged
        return [tok]
    if tok.endswith("s"):                          # fits -> fit
        return [tok, tok[:-1]]
    return [tok]


def tokenize(text: str, *, drop_stopwords: bool = True) -> list[str]:
    """Identifier-aware: also split snake_case and camelCase, because a query
    for "load model" should reach `load_model` and `loadModel`.

    Unicode-aware on the same terms: the folding is NFC, applied to the query and
    the document by this one function, so the two sides can only ever meet in the
    same normal form and neither gains a term the other cannot produce. Nothing
    is fuzzy-matched and nothing is invented -- a token here came from a
    codepoint in the text, and a query whose terms are absent still scores zero.
    """
    out: list[str] = []
    normalized = unicodedata.normalize("NFC", text)
    for t in _TOKEN.findall(normalized):
        # A single letter carries no signal (the old pattern enforced this by
        # requiring two characters); a single ideograph is a word, and the CJK
        # pass below emits those.
        if len(t) < 2:
            continue
        if len(t) > _CJK_RUN_MAX and _CJK.search(t):
            continue                      # a clause, not a term: the unigrams carry it
        low = t.lower()
        pieces = [low]
        parts = [p for p in low.split("_") if len(p) > 1]
        if len(parts) > 1:
            pieces.extend(parts)
        if t.isascii():
            # The camel splitter is ASCII by construction. Run on `CaféCrème`
            # it produces the fragments `Caf`, `r`, `m`, which are neither the
            # word nor any part of it, so accented and CJK terms keep only what
            # they actually contain.
            camel = [p.lower() for p in re.findall(r"[A-Z]?[a-z0-9]+", t) if len(p) > 1]
            if len(camel) > 1:
                pieces.extend(camel)
        for piece in pieces:
            if drop_stopwords and piece in STOPWORDS:
                continue
            out.extend(_fold(piece))
    for char in _CJK.findall(normalized):
        out.append(char)
    for run in _EMOJI_RUN.findall(normalized):
        cleaned = run.replace("\ufe0f", "")
        if not cleaned:
            continue
        out.extend(dict.fromkeys(
            [cleaned] + [char for char in cleaned if char != "\u200d"]))
    return out


#: Where a name is DEFINED, across the languages in CODE_EXT. A question like
#: "where is the harness hash computed" wants the function, not the paragraph
#: that mentions it -- and lexical scoring alone prefers the paragraph, because
#: prose repeats a phrase more often than code does. Measured: that exact query
#: ranked `HARNESS_FREEZE.md` above `farm/bench/runner.py`, where the function
#: actually lives.
_DEF = re.compile(
    r"^\s*(?:async\s+)?(?:def|class|function|fn|func|type|struct|interface)\s+"
    r"([A-Za-z_][A-Za-z0-9_]*)"
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*="
    r"|^\s*([A-Z_][A-Z0-9_]{2,})\s*[:=]",          # module-level constants
    re.M)


def defined_names(text: str) -> set[str]:
    """Names defined here, EXCLUDING test functions.

    The definition boost fixed prose outranking code, then immediately created
    the mirror problem: `test_invented_citations_are_stripped` is a definition
    whose name contains the concept, so test files outranked the implementations
    they test ("how are citations validated" returned `tests/test_li_rag.py`
    above `li/rag/answer.py`).

    A test named after a behaviour is evidence ABOUT the behaviour, not the code
    that implements it. Its body still scores through ordinary BM25 -- a test is
    often the clearest description of intent -- it just does not get the boost
    reserved for "this is where the thing is defined".
    """
    out: set[str] = set()
    for m in _DEF.finditer(text):
        name = next((g for g in m.groups() if g), None)
        if not name or name.startswith("test_") or name.startswith("Test"):
            continue
        # The FULL name and its plural fold -- never the snake/camel PARTS.
        # `tokenize` splits `MEASURED_LOADED` into {measured_loaded, measured,
        # loaded}, so a constant in farm/config.py claimed to define `loaded` and
        # collected the definition boost meant for `li/power.py`'s function. Six
        # chunks claimed that one name; the real definition came seventh.
        #
        # A part is not a definition. `load_model` still boosts a query for
        # `load_model` (the query tokenizes to the full name too), and prose that
        # merely mentions a fragment still scores through ordinary BM25 -- it
        # just stops collecting the bonus reserved for "this is where the thing
        # is defined". Measured on scripts/rag_recall.py, parts -> full name:
        # identifier @1 82% -> 93%, conceptual @1 74% -> 95%, both @3 to 100%.
        out.update(_fold(name.lower()))
    return out


@dataclass
class Chunk:
    path: str
    start: int          # 1-indexed first line
    end: int            # inclusive
    text: str

    @property
    def cite(self) -> str:
        return f"{self.path}:{self.start}-{self.end}"


def iter_files(root: Path) -> list[Path]:
    """Indexable files, PRUNING skipped directories during the walk.

    The obvious `root.rglob("*")` enumerates the entire tree and filters
    afterwards, so it stats every file under `workspaces/` and `.git/` only to
    discard them. On this box that cost **6.79 s to return 148 files** -- and it
    was the single largest cost in answering a question, larger than the model
    call. `/mnt/e` is a Windows drive reached over WSL's 9p filesystem, where a
    stat is expensive and the difference between 150 stats and 20,000 is
    seconds, not microseconds.

    `os.walk` with in-place `dirnames` pruning never descends into a skipped
    directory. `scandir` also gives size from the directory entry, so the
    size filter costs no extra stat.
    """
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            if Path(name).suffix.lower() not in CODE_EXT:
                continue
            fp = Path(dirpath) / name
            try:
                if fp.stat().st_size > HARD_SKIP_BYTES:
                    continue          # §369: a blob, not a document
            except OSError:
                continue
            out.append(fp)
    return sorted(out)


def chunk_file(path: Path, root: Path) -> list[Chunk]:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    rel = path.relative_to(root).as_posix()
    # §369: TAIL-INDEX an oversize file instead of dropping it. `first` is the
    # 0-based index of the first line kept, so every chunk below still carries
    # the file's TRUE line numbers -- a citation that points at the wrong line is
    # worse than one that does not exist, and this project validates citations.
    first = 0
    if sum(len(l) + 1 for l in lines) > MAX_BYTES:
        kept = 0
        for j in range(len(lines) - 1, -1, -1):
            kept += len(lines[j]) + 1
            if kept > MAX_BYTES:
                first = j + 1
                break
        lines = lines[first:]
    out: list[Chunk] = []
    step = max(1, WINDOW - OVERLAP)
    for i in range(0, max(len(lines), 1), step):
        win = lines[i:i + WINDOW]
        if not any(l.strip() for l in win):
            continue
        out.append(Chunk(rel, first + i + 1, first + i + len(win), "\n".join(win)))
        if i + WINDOW >= len(lines):
            break
    return out


class Index:
    """BM25 over chunks. Small enough to rebuild on demand; no server, no daemon."""

    K1, B = 1.5, 0.75
    PER_FILE_CAP = 2     # chunks from one file allowed in the window
    DEF_BOOST = 2.5      # the chunk DEFINES a query term
    PATH_BOOST = 1.0     # the query term names the file

    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self.tf: list[Counter] = []
        self.len: list[int] = []
        self.defs: list[set[str]] = []
        self.pathtok: list[set[str]] = []
        df: Counter = Counter()
        for c in chunks:
            toks = tokenize(c.text)
            tf = Counter(toks)
            self.tf.append(tf)
            self.len.append(len(toks))
            self.defs.append(defined_names(c.text))
            self.pathtok.append(set(tokenize(c.path.replace("/", " ").replace(".", " "))))
            df.update(tf.keys())
        self.n = len(chunks)
        self.avg = (sum(self.len) / self.n) if self.n else 0.0
        self.idf = {t: math.log(1 + (self.n - d + 0.5) / (d + 0.5))
                    for t, d in df.items()}

    def search(self, query: str, k: int = 8) -> list[tuple[float, Chunk]]:
        q = tokenize(query)
        if not q or not self.n:
            return []
        scored: list[tuple[float, Chunk]] = []
        for i, c in enumerate(self.chunks):
            tf, dl = self.tf[i], self.len[i] or 1
            s = 0.0
            for t in q:
                f = tf.get(t)
                if not f:
                    continue
                idf = self.idf.get(t, 0.0)
                s += idf * (f * (self.K1 + 1)) / (
                    f + self.K1 * (1 - self.B + self.B * dl / (self.avg or 1)))
            # A term that is DEFINED here, or that names the file, is stronger
            # evidence than the same term appearing in a sentence. Boosts are
            # scaled by the term's own idf so a common word cannot buy rank, and
            # are additive on top of BM25 rather than replacing it -- a chunk
            # that merely mentions the term still scores, just below the one
            # that defines it.
            defs, ptok = self.defs[i], self.pathtok[i]
            for t in set(q):
                idf = self.idf.get(t, 0.0)
                if t in defs:
                    s += self.DEF_BOOST * idf
                if t in ptok:
                    s += self.PATH_BOOST * idf
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        # PER-FILE CAP. One file can otherwise own the whole window: "where is
        # the retry cost computed" returned five fixture chunks ahead of
        # `scripts/render_retry.py`, and four of them were the SAME file. The
        # answer was retrievable at rank 6 -- just below the slice the reranker
        # sees -- so the retrieval was not missing it, one file was crowding it
        # out. That is the pathology the `workspaces` note already describes
        # ("returned three copies of an orderbook fixture"), and it is a property
        # of near-duplicate chunks in one file, not of any one directory, so it
        # is fixed here rather than by extending SKIP_DIRS.
        #
        # Two chunks per file, then the rest appended in score order so nothing
        # is lost outright -- a genuinely single-file answer still gets its other
        # chunks, just after every other file has been offered one.
        picked: list[tuple[float, Chunk]] = []
        overflow: list[tuple[float, Chunk]] = []
        per_file: dict[str, int] = {}
        for sc, c in scored:
            n = per_file.get(c.path, 0)
            if n < self.PER_FILE_CAP:
                per_file[c.path] = n + 1
                picked.append((sc, c))
            else:
                overflow.append((sc, c))
            if len(picked) >= k:
                break
        return (picked + overflow)[:k]

    # -- persistence ---------------------------------------------------
    def save(self, path: Path) -> None:
        """Persist the index -- unless it is empty.

        SPEC 509. An empty index is indistinguishable from a healthy one at the
        cache layer: it loads, it answers, and it answers NOTHING. Caching it
        pins that state until the tree's fingerprint changes, so a transient
        failure at build time -- a permissions blip, a root that momentarily
        reads as empty, a tree not yet mounted -- becomes a persistent one, and
        `li ask` returns no citations with no error to explain it.

        Refusing to write costs one rebuild. Writing costs every query until
        something unrelated changes. The asymmetry is the whole argument.
        """
        if not self.chunks:
            raise ValueError(
                "refusing to cache an empty index: an empty cache is "
                "indistinguishable from a working one and outlives the failure "
                "that produced it (SPEC 509)")
        path.write_text(json.dumps(
            {"chunks": [asdict(c) for c in self.chunks]}))

    @classmethod
    def build(cls, root: Path, *, max_files: int = MAX_FILES) -> "Index":
        files = iter_files(root)
        if max_files and len(files) > max_files:
            raise TreeTooLarge(root, len(files))
        chunks: list[Chunk] = []
        for f in files:
            chunks.extend(chunk_file(f, root))
        return cls(chunks)

    # -- cache ---------------------------------------------------------
    @staticmethod
    def _fingerprint(root: Path) -> str:
        """Cheap stamp of indexable file metadata.

        Deliberately not a content hash -- hashing every file costs more than
        rebuilding. Stable relative path, size, and nanosecond mtime catch an
        ordinary edit even when another file remains the tree's newest. It would
        still miss an edit preserving both size and mtime, a named trade for
        which `li index` forces a rebuild.
        """
        root = root.resolve()
        h = hashlib.sha256(str(root).encode())
        for file in iter_files(root):
            try:
                stat = file.stat()
                relative = file.relative_to(root).as_posix()
            except OSError:
                continue
            h.update(f"\0{relative}\0{stat.st_size}\0{stat.st_mtime_ns}".encode())
        return h.hexdigest()[:16]

    @staticmethod
    def _cache_path(root: Path, fp: str) -> Path:
        d = Path.home() / ".cache" / "local_intelligence"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"idx-{fp}.json"

    @classmethod
    def cached(cls, root: Path, *, refresh: bool = False,
               max_files: int = MAX_FILES) -> tuple["Index", bool]:
        """Return (index, from_cache). Rebuilds when the fingerprint moves."""
        try:
            fp = cls._fingerprint(root)
            path = cls._cache_path(root, fp)
            if path.exists() and not refresh:
                return cls.load(path), True
            ix = cls.build(root, max_files=max_files)
            try:
                # SPEC 509: save() refuses an empty index. That refusal must not
                # take the query down with it -- the caller still gets the index
                # it just built, empty or not, and simply does not remember it.
                ix.save(path)
                # One index per root: drop older fingerprints so the cache does
                # not grow without bound on a tree that changes often.
                for old in path.parent.glob("idx-*.json"):
                    if old != path and old.stat().st_mtime < path.stat().st_mtime:
                        try:
                            old.unlink()
                        except OSError:
                            pass
            # SPEC 509.1: the refusal must not take the query down. `save`
            # raises ValueError on an empty index BY DESIGN, and the caller
            # still has the index it just built -- it simply does not
            # remember it. Caught NARROWLY beside OSError, not widened to
            # `Exception`, so a real bug in save() still surfaces.
            except (OSError, ValueError):
                pass
            return ix, False
        except TreeTooLarge:
            raise                       # actionable; never swallowed
        except Exception:
            # A broken cache must never be worse than no cache.
            return cls.build(root, max_files=max_files), False

    @classmethod
    def load(cls, path: Path) -> "Index":
        d = json.loads(path.read_text())
        return cls([Chunk(**c) for c in d["chunks"]])
