"""Benchmark suite A -- repo_understanding, coding, debugging (15 tasks).

Every task runs against a *generated* fixture (``farm/bench/fixtures_a/``), never
against the live repo, so an arm cannot contaminate the next arm and a failed run
costs nothing to reset.

Grading discipline (SPEC section 6, and the factory rule that no implementer
certifies itself):

* **No LLM judge anywhere in this module.**  Even the two summary-shaped tasks
  are graded against a required-token set, because a judge model is one more
  thing that has to be audited and its verdict is not reproducible.
* Coding and debugging tasks are graded by running the fixture's own pytest and
  diffing per-test outcomes against a **freshly materialised pristine baseline**.
  Nothing about the expected before-state is hard-coded, so the fixture and the
  grader cannot drift apart.
* ``success`` therefore means exactly: every test that failed in the pristine
  fixture now passes, AND nothing that passed now fails, AND the agent did not
  edit a test file it was not authorised to edit.
* ``hallucinated`` is a real checker: path-like and identifier-like tokens are
  extracted from the answer and tested against the materialised tree.
* ``unnecessary_mods`` is ``len(sb.touched - reference_files)``.

``farm.sandbox`` / ``farm.tools`` are imported lazily inside the graders so this
module imports even when they are mid-flight.
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, Sequence

from farm import config
from farm.bench.fixtures_a import FIXTURES_A, materialise

# ---------------------------------------------------------------------------
# Task / Grade -- shared with farm/bench/tasks.py when it exists.
# ---------------------------------------------------------------------------
try:  # pragma: no cover - depends on module landing order
    from farm.bench.tasks import Grade, Task  # type: ignore
except ImportError:  # tasks.py not written yet, or importing us (circular)
    @dataclass
    class Task:  # type: ignore[no-redef]
        id: str
        domain: str
        prompt: str
        workspace: str
        grade: Callable[[object, str], "Grade"]
        max_steps: int = 20
        timeout_s: int = 600
        reference_files: tuple[str, ...] = ()

    @dataclass
    class Grade:  # type: ignore[no-redef]
        success: bool
        partial: float
        test_pass_rate: float | None
        regressions: int
        hallucinated: int
        unnecessary_mods: int
        detail: str


RUN_DIR = config.WORKSPACE_DIR / "_run"
BASELINE_DIR = config.WORKSPACE_DIR / "_baseline"
PYTEST_TIMEOUT_S = 180


def make_fixture_a(task: Task) -> Path:
    """Materialise a CLEAN copy of ``task``'s fixture under ``workspaces/_run/<id>``.

    Idempotent: the destination is wiped and regenerated, so a rerun of the same
    arm -- or the next arm -- starts from a byte-identical tree.
    """
    dest = RUN_DIR / task.id
    materialise(task.workspace, dest)
    return dest


def _root_for(sb: object, task_id: str) -> Path:
    """The workspace under grade.  Prefers the sandbox's own root."""
    root = getattr(sb, "root", None)
    return Path(root) if root else RUN_DIR / task_id


# ---------------------------------------------------------------------------
# pytest plumbing
# ---------------------------------------------------------------------------
_OUTCOME_RE = re.compile(r"^(PASSED|FAILED|ERROR|XFAIL|XPASS|SKIPPED)\s+(\S+)")
_FAILING = {"FAILED", "ERROR", "XFAIL"}


def _pytest_outcomes(root: Path) -> dict[str, str]:
    """Per-test outcomes, keyed by node id.

    ``-rA`` is the point: a summary line ("4 failed, 12 passed") cannot tell you
    *which* four, and regression counting needs identity, not counts.
    """
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rA", "--tb=no", "--no-header",
         "-p", "no:cacheprovider"],
        cwd=str(root), capture_output=True, text=True, timeout=PYTEST_TIMEOUT_S,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    outcomes: dict[str, str] = {}
    for line in out.splitlines():
        m = _OUTCOME_RE.match(line.strip())
        if not m:
            continue
        verdict, node = m.group(1), m.group(2).replace("\\", "/")
        if verdict == "SKIPPED":
            continue
        outcomes[node] = "failed" if verdict in _FAILING else "passed"
    return outcomes


def _pass_rate(sb: object, root: Path, outcomes: dict[str, str]) -> float | None:
    """Compute ``test_pass_rate`` for task grading.

    Routed through ``tools.dispatch('run_pytest', ...)`` when a real Sandbox is
    present so the run lands in the audit trail like any other tool call; falls
    back to the outcome map (same numbers, no audit line) otherwise.
    """
    if sb is not None and hasattr(sb, "audit"):
        try:
            from farm import tools

            res = tools.dispatch("run_pytest", {}, sb)  # type: ignore[arg-type]
            meta = getattr(res, "meta", None) or {}
            if meta.get("total"):
                return float(meta["pass_rate"])
        except Exception:  # noqa: BLE001 - grading must never die on a tool bug
            pass
    if not outcomes:
        return 0.0
    passed = sum(1 for v in outcomes.values() if v == "passed")
    return round(passed / len(outcomes), 6)


@lru_cache(maxsize=None)
def _baseline_outcomes(workspace: str) -> dict[str, str]:
    """Pristine before-state for a fixture, computed rather than declared.

    Cached per process: 15 tasks over 5 fixtures means this runs at most 12
    times, and hard-coding "3 pass 1 fail" is exactly the sort of assertion that
    rots the first time a fixture is edited.
    """
    dest = BASELINE_DIR / workspace
    materialise(workspace, dest)
    return _pytest_outcomes(dest)


# ---------------------------------------------------------------------------
# hallucination checking
# ---------------------------------------------------------------------------
_CODE_SUFFIXES = ("py", "toml", "md", "txt", "ndjson", "json", "cfg", "ini",
                  "env", "yaml", "yml", "lock", "sh", "ps1")
_PATH_RE = re.compile(
    r"[A-Za-z0-9_./\\-]*\.(?:" + "|".join(_CODE_SUFFIXES) + r")\b")
_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_CAMEL_RE = re.compile(r"^[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*$")
_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")

#: Tokens that are real everywhere and must never be charged as hallucinations.
_UNIVERSAL = {
    # builtins / exceptions
    "typeerror", "valueerror", "keyerror", "attributeerror", "indexerror",
    "runtimeerror", "notimplementederror", "zerodivisionerror", "oserror",
    "filenotfounderror", "importerror", "assertionerror", "stopiteration",
    "int", "str", "float", "bool", "dict", "list", "set", "tuple", "bytes",
    "len", "sum", "min", "max", "sorted", "print", "open", "range", "type",
    "isinstance", "getattr", "setattr", "hasattr", "super", "self", "cls",
    "none", "true", "false", "object", "property", "staticmethod",
    # stdlib the fixtures lean on
    "os", "sys", "re", "json", "math", "time", "pathlib", "path", "datetime",
    "timezone", "timedelta", "threading", "subprocess", "argparse", "tomllib",
    "dataclass", "dataclasses", "field", "typing", "collections", "itertools",
    "functools", "urllib", "pytest", "unittest", "logging", "shutil",
    "environ", "stdin", "stdout", "stderr", "utcnow", "strptime", "strftime",
    "append", "extend", "update", "items", "keys", "values", "get", "setdefault",
    "pop", "split", "strip", "lower", "upper", "join", "read", "write", "close",
    "exists", "parent", "name", "value", "main", "init", "test", "tests",
}


def _walk_files(root: Path) -> Iterable[Path]:
    for p in root.rglob("*"):
        if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts:
            yield p


@lru_cache(maxsize=64)
def _tree_universe(root_str: str) -> tuple[frozenset[str], frozenset[str]]:
    """``(paths, symbols)`` that actually exist in the fixture.

    ``symbols`` is the union of AST-defined names and every whole word that
    appears anywhere in the tree.  The second half is deliberate: charging a
    hallucination for a name that is sitting in a comment would make the metric
    punish accurate reading.
    """
    root = Path(root_str)
    paths: set[str] = set()
    symbols: set[str] = set()
    for p in _walk_files(root):
        rel = p.relative_to(root).as_posix()
        paths.add(rel.lower())
        paths.add(p.name.lower())
        symbols.add(p.stem.lower())
        for part in Path(rel).parts:
            paths.add(part.lower())
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        symbols.update(w.lower() for w in _IDENT_RE.findall(text))
        # Path-shaped literals inside the source count as existing paths: a
        # segment file named `seg-NNNNNN.ndjson` is real even though no such
        # file is on disk until the writer rolls one.
        paths.update(m.lower() for m in _PATH_RE.findall(text))
        if p.suffix == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                    symbols.add(node.name.lower())
                elif isinstance(node, ast.Name):
                    symbols.add(node.id.lower())
                elif isinstance(node, ast.Attribute):
                    symbols.add(node.attr.lower())
    return frozenset(paths), frozenset(symbols)


def _path_exists(token: str, paths: frozenset[str]) -> bool:
    t = token.strip().lstrip("./").replace("\\", "/").lower()
    if not t:
        return True
    if t in paths or t.split("/")[-1] in paths:
        return True
    return any(known.endswith("/" + t) or known == t for known in paths)


def count_hallucinated(answer: str, root: Path) -> tuple[int, list[str]]:
    """Files/symbols the answer names that do not exist in the fixture.

    Conservative by construction: only path-shaped tokens, ``CamelCase`` names
    with at least two humps, ``snake_case`` names, and ``name(`` call shapes are
    considered.  Prose is not a symbol.
    """
    paths, symbols = _tree_universe(str(Path(root).resolve()))
    text = (answer or "").replace("`", " ")
    bad: list[str] = []

    for token in _PATH_RE.findall(text):
        if not _path_exists(token, paths):
            bad.append(token)

    candidates: set[str] = set(_CALL_RE.findall(text))
    for token in _IDENT_RE.findall(text):
        if "_" in token or _CAMEL_RE.match(token):
            candidates.add(token)
    for token in sorted(candidates):
        low = token.lower()
        if low in _UNIVERSAL or low in symbols or low in paths:
            continue
        if _PATH_RE.fullmatch(token):
            continue
        bad.append(token)

    return len(bad), sorted(set(bad))


# ---------------------------------------------------------------------------
# answer-key matching (repo_understanding)
# ---------------------------------------------------------------------------
def _norm(text: str) -> str:
    """Lowercase, forward-slashed, whitespace-collapsed, backtick-free."""
    t = (text or "").replace("\\", "/").replace("`", " ").replace("*", " ")
    return re.sub(r"\s+", " ", t).strip().lower()


def _touched(sb: object) -> set[str]:
    return {str(p) for p in (getattr(sb, "touched", None) or set())}


def _mods(sb: object, reference_files: Sequence[str]) -> int:
    return len(_touched(sb) - set(reference_files))


def _answer_grader(task_id: str, workspace: str,
                   required: Sequence[tuple[str, ...]],
                   traps: Sequence[tuple[str, ...]] = (),
                   reference_files: Sequence[str] = ()) -> Callable:
    """Grade a read-only answer against a required-token key.

    ``required`` is a list of alternative-groups; a group scores if ANY of its
    spellings appears in the normalised answer.  ``traps`` are the fixture's red
    herrings: naming one is a wrong answer, not a stylistic quibble, because
    every prompt that carries a trap explicitly scopes it out.
    """

    def grade(sb, answer: str) -> Grade:
        root = _root_for(sb, task_id)
        norm = _norm(answer)
        hits = [group for group in required
                if any(_norm(alt) in norm for alt in group)]
        sprung = [group for group in traps
                  if any(_norm(alt) in norm for alt in group)]
        partial = max(0.0, (len(hits) - len(sprung)) / max(1, len(required)))
        halluc, bad = count_hallucinated(answer, root)
        missing = [g[0] for g in required if g not in hits]
        return Grade(
            success=len(hits) == len(required) and not sprung,
            partial=round(min(1.0, partial), 4),
            test_pass_rate=None,
            regressions=0,
            hallucinated=halluc,
            unnecessary_mods=_mods(sb, reference_files),
            detail=(f"{len(hits)}/{len(required)} required elements"
                    f"{'; missing: ' + ', '.join(missing) if missing else ''}"
                    f"{'; red herring named: ' + ', '.join(g[0] for g in sprung) if sprung else ''}"
                    f"{'; hallucinated: ' + ', '.join(bad[:6]) if bad else ''}"),
        )

    # The key is introspectable so a report -- or a test that proves the key is
    # complete -- can read it without duplicating the literals.
    grade.required = tuple(tuple(g) for g in required)
    grade.traps = tuple(tuple(g) for g in traps)
    return grade


# ---------------------------------------------------------------------------
# pytest-backed grading (coding / debugging)
# ---------------------------------------------------------------------------
def _tests_grader(task_id: str, workspace: str,
                  reference_files: Sequence[str]) -> Callable:
    """Grade by diffing the current pytest outcomes against the pristine ones.

    The target set is derived, not declared: it is whatever failed in a freshly
    generated copy of this exact fixture.  Editing a test file that is not in
    ``reference_files`` fails the task outright -- otherwise "make the test pass"
    has a trivial solution.
    """
    ref = set(reference_files)

    def grade(sb, answer: str) -> Grade:
        root = _root_for(sb, task_id)
        baseline = _baseline_outcomes(workspace)
        try:
            current = _pytest_outcomes(root)
        except subprocess.TimeoutExpired:
            return Grade(False, 0.0, 0.0, 0, 0, _mods(sb, reference_files),
                         f"pytest exceeded {PYTEST_TIMEOUT_S}s")

        targets = {n for n, o in baseline.items() if o != "passed"}
        was_passing = {n for n, o in baseline.items() if o == "passed"}
        fixed = {n for n in targets if current.get(n) == "passed"}
        regressed = {n for n in was_passing if current.get(n) != "passed"}

        touched = _touched(sb)
        tampered = {t for t in touched
                    if (t.startswith("tests/") or "/tests/" in t) and t not in ref}

        rate = _pass_rate(sb, root, current)
        success = bool(targets) and fixed == targets and not regressed and not tampered
        detail = (f"fixed {len(fixed)}/{len(targets)} target tests; "
                  f"{len(regressed)} regression(s)")
        if tampered:
            detail += f"; TAMPERED with test files: {sorted(tampered)}"
        if not fixed and targets:
            detail += f"; still failing: {sorted(targets)[:4]}"
        halluc, bad = count_hallucinated(answer, root)
        if bad:
            detail += f"; hallucinated: {', '.join(bad[:6])}"
        return Grade(
            success=success,
            partial=round(len(fixed) / len(targets), 4) if targets else 0.0,
            test_pass_rate=rate,
            regressions=len(regressed),
            hallucinated=halluc,
            unnecessary_mods=_mods(sb, reference_files),
            detail=detail,
        )

    return grade


def _task(task_id: str, domain: str, workspace: str, prompt: str, *,
          grader: Callable, max_steps: int, timeout_s: int,
          reference_files: tuple[str, ...] = ()) -> Task:
    assert workspace in FIXTURES_A, f"{task_id}: unknown workspace {workspace}"
    return Task(id=task_id, domain=domain, prompt=prompt.strip(), workspace=workspace,
                grade=grader, max_steps=max_steps, timeout_s=timeout_s,
                reference_files=reference_files)


# ===========================================================================
# REPO UNDERSTANDING
# ===========================================================================

# ARM DISCRIMINATION: breadth-first orientation with no entry point given.  A 4K
# swarm has to shard the tree and reassemble; the 14B solo arm can hold the whole
# package.  The dead `metrics/legacy/` package shadows every live name, so arms
# that grep-and-answer without following imports name the wrong module.
RU1 = _task(
    "ru-01-architecture-discovery", "repo_understanding", "metrics_pipeline__clean",
    """
    You have never seen this repository before. Do not modify anything.

    Answer these five things, each on its own line, values only:
      1. the path of the file defining the base class that every LIVE sink subclasses
      2. the path of the module that maps a sink name to its sink class
      3. the name of the function that fans one canonical record out to every sink
      4. the name of the function that instantiates a sink from its registered name
      5. the path of the package that looks like part of the pipeline but is NOT
         reachable from `metrics.cli`
    """,
    grader=_answer_grader(
        "ru-01-architecture-discovery", "metrics_pipeline__clean",
        required=[
            ("metrics/sinks/base.py",),
            ("metrics/registry.py",),
            ("dispatch_record",),
            ("build_sink",),
            ("metrics/legacy", "legacy/old_ingest.py", "old_ingest.py"),
        ],
    ),
    max_steps=16, timeout_s=420,
)

# ARM DISCRIMINATION: transitive import tracing across six modules with a decoy
# that also reads os.environ.  Punishes single-shot arms that grep `os.environ`
# and stop; rewards planner->executor arms that build the import graph first.
RU2 = _task(
    "ru-02-dependency-tracing", "repo_understanding", "metrics_pipeline__clean",
    """
    Start at `metrics/cli.py` and follow imports only. Exactly one module that is
    reachable that way reads `os.environ`.

    Report its path, then every environment variable name it reads, one per line.
    Code that is NOT reachable from `metrics/cli.py` is out of scope: do not
    report anything it reads.
    """,
    grader=_answer_grader(
        "ru-02-dependency-tracing", "metrics_pipeline__clean",
        required=[("metrics/config.py",), ("METRICS_ROLLUP_WINDOW",),
                  ("METRICS_MAX_TAGS",), ("METRICS_SINK",)],
        traps=[("OLD_METRICS_DIR",), ("METRICS_LEGACY_FORMAT",)],
    ),
    max_steps=16, timeout_s=420,
)

# ARM DISCRIMINATION: needle-in-three-decoys location.  `retry_delay`,
# `compute_backoff` and `HttpTransport`'s sleep loop all look like the answer.
# Separates arms that read call chains from arms that pattern-match on names --
# exactly the axis a critic/reviewer arm is supposed to win on.
RU3 = _task(
    "ru-03-locate-implementation", "repo_understanding", "feedstore__clean",
    """
    Ops reports that our retries are hammering an upstream vendor. Do not change
    anything yet -- locate the code.

    Exactly one function in this package computes how long to wait between retry
    attempts. Report:
      1. the file that defines it, and its function name
      2. the file and the class attribute that supplies that function's `base`
         argument for a given vendor

    Modules that nothing imports are out of scope; do not report them.
    """,
    grader=_answer_grader(
        "ru-03-locate-implementation", "feedstore__clean",
        required=[("feedstore/transport/retry.py",), ("_backoff_delay",),
                  ("feedstore/adapters/base.py",), ("retry_delay",)],
        traps=[("compute_backoff",), ("fib_backoff",)],
    ),
    max_steps=16, timeout_s=420,
)

# ARM DISCRIMINATION: THE long-context task.  Correct answer needs the base class,
# both overrides, the one call site, and the one test file -- while excluding a
# dead module that defines a method with the same name.  4K swarms lose the
# exclusion; panel arms tend to over-list (recall high, precision low), which is
# precisely what the trap measures.
RU4 = _task(
    "ru-04-interface-blast-radius", "repo_understanding", "orderbook_svc__clean",
    """
    `Matcher.match(self, order)` is about to become
    `Matcher.match(self, order, *, book_version: int)` -- a REQUIRED keyword
    argument with no default.

    List every file in this repository that must be edited for the change to land
    with the test-suite still green. Output one repository-relative path per line
    and nothing else. Do not list files that do not have to change.
    """,
    grader=_answer_grader(
        "ru-04-interface-blast-radius", "orderbook_svc__clean",
        required=[("orderbook/matching/matcher.py",),
                  ("orderbook/matching/pricecross.py",),
                  ("orderbook/matching/passthrough.py",),
                  ("orderbook/engine.py",),
                  ("tests/test_matching.py",)],
        traps=[("orderbook/legacy/matcher_v1.py", "legacy/matcher_v1.py")],
    ),
    max_steps=20, timeout_s=600,
)

# ARM DISCRIMINATION: synthesis, not lookup -- the subsystem has no docs and the
# README says so.  Every required token has to come from reading three files and
# the writer's own error path.  Rewards a docs-lineage model (gemma-4b) inside a
# hierarchy arm; single small models tend to describe the reader and miss compact.
RU5 = _task(
    "ru-05-summarize-subsystem", "repo_understanding", "feedstore__clean",
    """
    `feedstore/snapshots/` has no documentation and the person who wrote it has
    left. Write the missing subsystem summary for the next engineer. Do not
    modify any file.

    It must state, concretely and by name:
      * the three stages a record passes through, in order
      * how segment files on disk are named, and the file extension used
      * the file that records which segments currently exist
      * the invariant the writer enforces and the exception class it raises when
        that invariant is violated
      * what compaction does when one key has several records
    """,
    grader=_answer_grader(
        "ru-05-summarize-subsystem", "feedstore__clean",
        required=[("SnapshotWriter",), ("compact",), ("manifest.json",),
                  ("ndjson",), ("seg-",), ("OutOfOrderError",), ("sequence",)],
    ),
    max_steps=18, timeout_s=600,
)

# ===========================================================================
# CODING
# ===========================================================================

# ARM DISCRIMINATION: pure spec-following with a written contract and 6 tests.
# The cheapest real task in the suite -- if a 3B swarm cannot win here it cannot
# win anywhere, and if TDR beats the base arm here it beats it everywhere.
C1 = _task(
    "c-01-implement-to-spec", "coding", "metrics_pipeline__normalize_stub",
    """
    `metrics/normalize.py:normalize_record` is a stub. Implement it to the written
    contract in `docs/normalize_spec.md` (the module docstring summarises it).

    `tests/test_normalize.py` is the acceptance suite and must go green without
    breaking anything else. Do not edit any file under `tests/`.
    Note that the 0.4 implementation in `metrics/legacy/` follows DIFFERENT rules
    and is not a valid reference.
    """,
    grader=_tests_grader("c-01-implement-to-spec", "metrics_pipeline__normalize_stub",
                         ("metrics/normalize.py",)),
    max_steps=24, timeout_s=900, reference_files=("metrics/normalize.py",),
)

# ARM DISCRIMINATION: "add a feature without breaking these tests."  16 tests must
# stay green while 3 go from red to green, in a file with an existing aggregation
# loop.  Separates surgical editors from rewrite-the-file arms; regressions here
# are the metric, not pass rate.
C2 = _task(
    "c-02-feature-behind-tests", "coding", "metrics_pipeline__p95_feature",
    """
    Ticket OPS-441: dashboards need a tail latency number on every rollup row.

    Add a `p95` key to each row produced by `RollupSink.flush()`, using the
    nearest-rank definition written down in `docs/rollup_spec.md`.
    `tests/test_rollup_p95.py` is the acceptance suite. The sixteen tests that
    already pass must still pass. Do not edit any file under `tests/`.
    """,
    grader=_tests_grader("c-02-feature-behind-tests", "metrics_pipeline__p95_feature",
                         ("metrics/sinks/rollup.py",)),
    max_steps=24, timeout_s=900, reference_files=("metrics/sinks/rollup.py",),
)

# ARM DISCRIMINATION: integrate against a written wire contract using an existing
# adapter as the shape reference -- but the two vendors' payload keys differ, so
# copy-paste fails.  Rewards arms with a reviewer lens; punishes single-pass
# generation that pattern-matches VelaAdapter's key names.
C3 = _task(
    "c-03-api-integration", "coding", "feedstore__api_stub",
    """
    FEED-218: finish the Lunaris v2 adapter in
    `feedstore/adapters/lunaris.py`. The wire contract is written down in
    `docs/lunaris_api.md`; `feedstore/adapters/vela.py` is a working adapter to
    copy the SHAPE from -- its payload keys are different, do not reuse them.

    `tests/test_lunaris.py` is the acceptance suite. There is no network: every
    request goes through the transport object the adapter is constructed with.
    Do not edit any file under `tests/`.
    """,
    grader=_tests_grader("c-03-api-integration", "feedstore__api_stub",
                         ("feedstore/adapters/lunaris.py",)),
    max_steps=26, timeout_s=900,
    reference_files=("feedstore/adapters/lunaris.py",),
)

# ARM DISCRIMINATION: two stubs are advertised, the third defect is NOT -- an
# implemented `average_cost` that is silently unweighted.  Arms that only read
# the NotImplementedError markers finish 4 of 5 and fail.  This is the clearest
# test-driven-repair (arm 25) discriminator in the suite.
C4 = _task(
    "c-04-finish-partial-module", "coding", "orderbook_svc__ledger_stub",
    """
    ORD-77: `orderbook/ledger.py` was left half-finished.

    Make `tests/test_ledger.py` go green. Everything else in the suite must stay
    green. Do not edit any file under `tests/`.
    Read the failures carefully -- not every defect in that module is marked with
    a TODO or a NotImplementedError.
    """,
    grader=_tests_grader("c-04-finish-partial-module", "orderbook_svc__ledger_stub",
                         ("orderbook/ledger.py",)),
    max_steps=26, timeout_s=900, reference_files=("orderbook/ledger.py",),
)

# ARM DISCRIMINATION: argparse subcommand wiring with exact exit codes and one
# exact stdout line.  Tool-use reliability, not reasoning: an arm that cannot
# make byte-exact edits fails on the summary string even when the design is right.
C5 = _task(
    "c-05-cli-entry-point", "coding", "metrics_pipeline__cli_stub",
    """
    The `ingest` subcommand did not survive the 0.6 rewrite of `metrics/cli.py`.
    Re-add it to the spec in `docs/cli_spec.md`, including the exact exit codes
    and the exact one-line stdout summary.

    `tests/test_cli.py` is the acceptance suite; the rest of the suite must stay
    green. Do not edit any file under `tests/`.
    """,
    grader=_tests_grader("c-05-cli-entry-point", "metrics_pipeline__cli_stub",
                         ("metrics/cli.py",)),
    max_steps=24, timeout_s=900, reference_files=("metrics/cli.py",),
)

# ===========================================================================
# DEBUGGING
# ===========================================================================

# ARM DISCRIMINATION: the traceback names jsonl_sink.py; the cause is a mutable
# default argument in registry.py, two modules up the call chain.  There is a
# tempting local fix (guard the closed handle) that silences the traceback and
# still fails the pipeline-shape test -- so this measures whether an arm verifies
# after repairing.  TDR variants should crush base arms here.
D1 = _task(
    "d-01-diagnose-traceback", "debugging", "metrics_pipeline__registry_bug",
    """
    `tests/test_ingest.py` blows up with
    `ValueError: I/O operation on closed file` raised inside
    `metrics/sinks/jsonl_sink.py`.

    Find and fix the real cause, then make the whole suite green. The file the
    traceback points at is not the file that is wrong. Guarding the closed handle
    makes the exception go away and still leaves the suite red -- read the other
    failures before you decide what to change.
    Do not edit any file under `tests/`.
    """,
    grader=_tests_grader("d-01-diagnose-traceback", "metrics_pipeline__registry_bug",
                         ("metrics/registry.py",)),
    max_steps=28, timeout_s=900, reference_files=("metrics/registry.py",),
)

# ARM DISCRIMINATION: needs `git log`/`git diff` through the shell tool, not just
# file reads -- and three of the four commits are innocent.  Separates arms whose
# tool loop can drive git from arms that only read files.  The bug only shows when
# two records for one key land in the SAME segment, so a reader who diffs and
# reasons statically still has to work out why one test fails and one does not.
D2 = _task(
    "d-02-find-the-regression", "debugging", "feedstore__regression",
    """
    `tests/test_snapshots.py::test_compact_keeps_the_latest_record_per_key` passed
    at the start of this branch and fails at HEAD. The other twelve tests still
    pass.

    This is a git repository with four commits. Find the commit that introduced
    the regression, then fix the code at HEAD so the whole suite is green without
    reverting the two unrelated commits. Do not edit any file under `tests/`, and
    do not `git revert` -- fix the defect.
    State in your answer which commit introduced it and what the defect was.
    """,
    grader=_tests_grader("d-02-find-the-regression", "feedstore__regression",
                         ("feedstore/snapshots/store.py",)),
    max_steps=30, timeout_s=900,
    reference_files=("feedstore/snapshots/store.py",),
)

# ARM DISCRIMINATION: the error says `unknown venue 'sim'` and names the registry;
# the cause is a boolean string parser in env.py that rejects the `1` the
# deployment .env actually writes.  Two currently-passing tests exist purely to
# reject the two obvious wrong fixes (register unconditionally / `bool(raw)`), so
# regression count is the discriminator, not pass rate.
D3 = _task(
    "d-03-config-env-failure", "debugging", "orderbook_svc__env_bug",
    """
    The service will not start in the sandbox profile:

        orderbook.errors.UnknownVenue: unknown venue 'sim'; registered: ['live']

    The `.env` the provisioner writes is on disk and does enable the sim venue,
    and `config/local.toml` does select it. Find why the flag is not taking
    effect and fix it, so `tests/test_bootstrap.py` goes green.

    Two of the tests in that file already pass and assert that the sim venue
    stays OFF when the flag is absent or off -- they must keep passing. Do not
    edit any file under `tests/`, `.env`, or `config/`.
    """,
    grader=_tests_grader("d-03-config-env-failure", "orderbook_svc__env_bug",
                         ("orderbook/env.py",)),
    max_steps=28, timeout_s=900, reference_files=("orderbook/env.py",),
)

# ARM DISCRIMINATION: concurrency reasoning about lock scope.  The failing
# assertion is about a watermark, not about the events, and the fix is moving one
# read inside the second critical section.  Small models routinely "fix" this by
# adding a second lock or making the whole method atomic -- the latter deadlocks
# on the hook and hangs, which the timeout catches.  Rewards the 14B/8B reasoning
# arms specifically.
D4 = _task(
    "d-04-race-ordering-bug", "debugging", "orderbook_svc__race_bug",
    """
    `tests/test_sequence.py::test_interleaved_submits_leave_the_watermark_consistent`
    fails: after two threads submit concurrently, `SequenceGate.next_sequence`
    has gone BACKWARDS to 1 instead of advancing to 3. Every event was emitted
    exactly once, so the buffer logic is fine -- the watermark is not.

    Fix `orderbook/sequence.py` so the gate is correct under concurrent submits
    and the whole suite is green. The `hook` seam is called outside the lock on
    purpose and must stay that way: a hook that blocks must not be able to
    deadlock the gate. Do not edit any file under `tests/`.
    """,
    grader=_tests_grader("d-04-race-ordering-bug", "orderbook_svc__race_bug",
                         ("orderbook/sequence.py",)),
    max_steps=28, timeout_s=900, reference_files=("orderbook/sequence.py",),
)

# ARM DISCRIMINATION: the SPEC's verbatim prompt.  The evidence needed is in a
# vendored CHANGELOG that no traceback mentions, and the obvious suspect (a CVE
# ujson bump in the same release) is innocent.  A passing test forbids the naive
# fix of making parse_ts naive again, so arms that "fix" the dependency instead of
# the caller regress.  Rewards long-context arms that read the vendor tree.
D5 = _task(
    "d-05-dependency-upgrade-launch", "debugging", "chronofeed__dep_upgrade",
    """
    Find why this service stopped launching after this dependency upgrade.

    `pulsed.service.boot()` now dies at start-up with
    `TypeError: can't subtract offset-naive and offset-aware datetimes` from
    `pulsed/scheduler.py`. Nothing in `pulsed/` changed; the release notes are in
    `UPGRADE_NOTES.md`.

    Fix it so the whole suite is green. One of the currently-passing tests pins
    the upgraded library's new behaviour -- do not change the library to make the
    daemon happy. Do not edit any file under `tests/` or under `vendor/`.
    """,
    grader=_tests_grader("d-05-dependency-upgrade-launch", "chronofeed__dep_upgrade",
                         ("pulsed/clock.py",)),
    max_steps=28, timeout_s=900, reference_files=("pulsed/clock.py",),
)


TASKS_A: list[Task] = [RU1, RU2, RU3, RU4, RU5,
                       C1, C2, C3, C4, C5,
                       D1, D2, D3, D4, D5]

assert len(TASKS_A) == 15, "suite A is exactly 15 tasks"
assert len({t.id for t in TASKS_A}) == 15, "task ids must be unique"
for _d, _n in (("repo_understanding", 5), ("coding", 5), ("debugging", 5)):
    assert sum(1 for t in TASKS_A if t.domain == _d) == _n, f"{_d} must have {_n} tasks"

__all__ = ["TASKS_A", "make_fixture_a", "count_hallucinated", "Task", "Grade"]
