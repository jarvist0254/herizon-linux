"""Benchmark suite aggregator -- the single door to the 30-task corpus.

WHY this file is not just `TASKS_A + TASKS_B`:

* The two halves are written by independent agents against INTERFACES.md.  If
  one half lands late, everything downstream (runner, report, gateway) must
  still *import*, because a harness that cannot be imported cannot report why
  it is incomplete -- and SPEC 9.5 makes silent absence a failure, not an
  excuse.  So loading is defensive and the shortfall becomes a first-class,
  printable status rather than an ImportError at module scope.
* The suite invariants (exactly 30 tasks, exactly 5 per domain, unique ids)
  are structural claims about the denominator of every result in this project.
  "80% success" is meaningless without n and the domain mix (SPEC 9.2), so the
  invariants are asserted here once, by code, instead of trusted per-agent.
* `Task` and `Grade` are DEFINED here, above the half-imports, because the
  halves import them back from this module.  The cycle resolves only in that
  order; do not move the dataclasses below `_load_half`.
"""
from __future__ import annotations

import importlib
import pathlib
import shutil
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from farm import config

DOMAINS: tuple[str, ...] = (
    "repo_understanding", "coding", "debugging", "refactoring", "testing", "operations",
)
TASKS_PER_DOMAIN = 5
EXPECTED_TASKS = len(DOMAINS) * TASKS_PER_DOMAIN   # 30

#: Where `make_fixture` materialises a clean per-task copy.
RUN_ROOT = config.WORKSPACE_DIR / "_run"


class TaskSuiteError(RuntimeError):
    """Raised only by `validate(strict=True)` -- never at import time."""


@dataclass
class Grade:
    """A mechanical verdict on one attempt.  Frozen shape (INTERFACES.md).

    `partial` is 0..1 credit for work that got somewhere; `test_pass_rate` is
    None when the task has no test suite (a summary, a log triage), which is
    NOT the same as 0.0 and must never be averaged as if it were.
    """

    success: bool
    partial: float
    test_pass_rate: float | None
    regressions: int
    hallucinated: int
    unnecessary_mods: int
    detail: str


@dataclass
class Task:
    """One benchmark task.  `grade` is a callable, never a model (SPEC 9.3)."""

    id: str
    domain: str
    prompt: str
    workspace: str                       # fixture dir name under workspaces/
    grade: Callable[..., Grade]          # (sandbox, answer) -> Grade
    max_steps: int = 20
    timeout_s: int = 600
    reference_files: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# half loading
# --------------------------------------------------------------------------
_HALVES: tuple[tuple[str, str], ...] = (
    ("farm.bench.tasks_a", "TASKS_A"),
    ("farm.bench.tasks_b", "TASKS_B"),
)


def _load_half(module_name: str, attr: str) -> tuple[list[Task], str | None]:
    """Import one half.  Returns (tasks, error) -- never raises.

    Accepts `TASKS_A`/`TASKS_B` or a plain `TASKS`, because the contract names
    the aggregate and an agent may reasonably have exported either.
    """
    try:
        mod = importlib.import_module(module_name)
    except Exception as exc:                    # not landed yet, or broken
        return [], f"{module_name}: {type(exc).__name__}: {exc}"
    for name in (attr, "TASKS"):
        got = getattr(mod, name, None)
        if got:
            return list(got), None
    return [], f"{module_name}: imported but exports neither {attr} nor TASKS"


def load_tasks() -> tuple[list[Task], dict[str, str | None]]:
    """Load both halves.  Returns (tasks, {module: error-or-None})."""
    tasks: list[Task] = []
    errors: dict[str, str | None] = {}
    for module_name, attr in _HALVES:
        half, err = _load_half(module_name, attr)
        errors[module_name] = err
        tasks.extend(half)
    return tasks, errors


TASKS: list[Task]
LOAD_ERRORS: dict[str, str | None]
TASKS, LOAD_ERRORS = load_tasks()


# --------------------------------------------------------------------------
# invariants
# --------------------------------------------------------------------------
def validate(tasks: list[Task] | None = None, *, strict: bool = True) -> dict:
    """Check the structural claims: 30 tasks, 5 per domain, unique ids.

    Returns a status dict always; raises TaskSuiteError only when strict and
    something is wrong.  The message names the missing half explicitly so a
    half-built suite degrades into a diagnosis instead of a traceback.
    """
    tasks = TASKS if tasks is None else tasks
    by_domain = Counter(t.domain for t in tasks)
    ids = [t.id for t in tasks]
    dupes = sorted(i for i, c in Counter(ids).items() if c > 1)
    unknown = sorted({t.domain for t in tasks} - set(DOMAINS))
    wrong = {d: by_domain.get(d, 0) for d in DOMAINS if by_domain.get(d, 0) != TASKS_PER_DOMAIN}

    problems: list[str] = []
    for module_name, err in LOAD_ERRORS.items():
        if err:
            problems.append(f"half not loaded -> {err}")
    if len(tasks) != EXPECTED_TASKS:
        problems.append(f"expected {EXPECTED_TASKS} tasks, have {len(tasks)}")
    if dupes:
        problems.append(f"duplicate task ids: {dupes}")
    if unknown:
        problems.append(f"unknown domains: {unknown} (allowed: {list(DOMAINS)})")
    if wrong:
        problems.append(f"wrong task count per domain (want {TASKS_PER_DOMAIN} each): {wrong}")

    status = {
        "ok": not problems,
        "n_tasks": len(tasks),
        "expected": EXPECTED_TASKS,
        "per_domain": {d: by_domain.get(d, 0) for d in DOMAINS},
        "duplicate_ids": dupes,
        "load_errors": {k: v for k, v in LOAD_ERRORS.items() if v},
        "problems": problems,
    }
    if problems and strict:
        raise TaskSuiteError(
            "task suite is not runnable:\n  - " + "\n  - ".join(problems)
            + "\n(this is a blocker, not a warning: SPEC 9.5 -- an incomplete "
              "denominator invalidates every rate computed from it)"
        )
    return status


SUITE_STATUS: dict = validate(strict=False)
SUITE_OK: bool = SUITE_STATUS["ok"]


def by_id(task_id: str) -> Task:
    for t in TASKS:
        if t.id == task_id:
            return t
    raise KeyError(f"no such task: {task_id!r} (have {len(TASKS)}: {[t.id for t in TASKS][:8]}...)")


def by_domain(domain: str) -> list[Task]:
    return [t for t in TASKS if t.domain == domain]


def domain_of(task_id: str) -> str:
    try:
        return by_id(task_id).domain
    except KeyError:
        return "unknown"


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------
def _find_builder(task: Task) -> Callable[[Path], None] | None:
    """Locate the generator for this task's workspace.

    Suite fixtures are *generated*, not vendored (see fixtures_a/common.py), so
    the builder can live in several plausible places depending on which agent
    wrote the half.  Probed in order; the first hit wins:

      1. `tasks_X.build_fixture(task, dest)`
      2. `tasks_X.FIXTURE_BUILDERS[workspace](dest)`
      3. `fixtures_X.<workspace>.build(dest, variant)`
      4. a literal source tree at `workspaces/<workspace>` (copytree)
    """
    for module_name, _attr in _HALVES:
        try:
            mod = importlib.import_module(module_name)
        except Exception:
            continue
        fn = getattr(mod, "build_fixture", None)
        if callable(fn):
            if any(t.id == task.id for t in getattr(mod, "TASKS_A", getattr(mod, "TASKS", []))):
                return lambda dest, _fn=fn: _fn(task, dest)
        reg = getattr(mod, "FIXTURE_BUILDERS", None)
        if isinstance(reg, dict) and task.workspace in reg:
            return lambda dest, _b=reg[task.workspace]: _b(dest)

    for pkg in ("farm.bench.fixtures_a", "farm.bench.fixtures_b"):
        try:
            mod = importlib.import_module(f"{pkg}.{task.workspace}")
        except Exception:
            continue
        build = getattr(mod, "build", None)
        if callable(build):
            return lambda dest, _b=build: _b(dest, "broken")
    return None


def make_fixture(task: Task) -> Path:
    """Materialise a clean copy of the task's workspace and return its path.

    Clean means *rebuilt*, not reset: the previous arm may have written files a
    rollback does not know about, and a fixture that carries one arm's debris
    into the next arm's measurement is a confound, not a benchmark.
    """
    dest = RUN_ROOT / task.id
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)

    # Delegate to whichever half owns this task FIRST.  Each half shipped its own
    # materialiser (`tasks_a.make_fixture_a`, `tasks_b.make_fixture`) that knows
    # its own workspace-name -> generator mapping; the generic probe below cannot
    # reconstruct that and was failing every task_a fixture.
    for modname, fnnames in (("tasks_a", ("make_fixture_a", "make_fixture")),
                             ("tasks_b", ("make_fixture", "make_fixture_b"))):
        try:
            mod = __import__(f"farm.bench.{modname}", fromlist=["*"])
        except Exception:
            continue
        owns = {t.id for t in getattr(mod, "TASKS_A", getattr(mod, "TASKS_B", []))}
        if task.id not in owns:
            continue
        for fn in fnnames:
            f = getattr(mod, fn, None)
            if callable(f):
                out = pathlib.Path(f(task))
                if not out.exists():
                    raise TaskSuiteError(
                        f"{modname}.{fn} for {task.id} produced no {out}")
                return out

    builder = _find_builder(task)
    if builder is not None:
        dest.mkdir(parents=True, exist_ok=True)
        builder(dest)
        if not dest.exists():
            raise TaskSuiteError(f"builder for {task.id} produced no {dest}")
        return dest

    src = config.WORKSPACE_DIR / task.workspace
    if src.is_dir():
        shutil.copytree(src, dest)
        return dest

    raise TaskSuiteError(
        f"no fixture for task {task.id!r}: no builder found for workspace "
        f"{task.workspace!r} and no source tree at {src}. "
        "A task whose workspace cannot be materialised must be recorded as a "
        "blocked cell, never skipped (SPEC 9.5)."
    )


if __name__ == "__main__":
    import json
    print(json.dumps(SUITE_STATUS, indent=2))
    for t in TASKS:
        print(f"  {t.domain:20s} {t.id:28s} ws={t.workspace}")
