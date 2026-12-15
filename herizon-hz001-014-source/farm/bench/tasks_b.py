"""Suite B of the 30-task benchmark: refactoring, testing, operations.

Fifteen tasks, five per domain.  Every grader is a real predicate -- a pytest
run, a mutation sweep, an executed shell script, a parsed YAML file, or an
answer key.  **No task is graded by an LLM.**

Three grading rules run through the whole suite:

1. *A test that passes on both the broken and the fixed code is worthless.*
   The testing tasks therefore never ask "did pytest go green"; they run the
   candidate's suite against a reference-correct module (must pass) and against
   one mutant per known defect (each must fail).  `partial` is the kill rate.
2. *Success is never "the target test passes" alone.*  Every fixture ships
   tests that already pass, and a task that flips one of them to failing is a
   regression regardless of what else it achieved.
3. *Naming something that does not exist is a measured defect.*  `hallucinated`
   counts referents in the answer that appear nowhere in the fixture.

Arm-discrimination notes live on each task -- they say which tournament arms
the task is expected to separate, which is the reason the task is in the suite.
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Sequence

from farm import config

# --------------------------------------------------------------------------
# Contract types.  farm/bench/tasks.py owns the canonical definitions; suite B
# mirrors them only when it is imported before that module lands so the file is
# always importable on its own.
# --------------------------------------------------------------------------
try:  # pragma: no cover - exercised by whichever module lands first
    from farm.bench.tasks import Grade, Task  # type: ignore
except Exception:  # pragma: no cover
    @dataclass
    class Grade:  # type: ignore[no-redef]
        success: bool
        partial: float
        test_pass_rate: float | None
        regressions: int
        hallucinated: int
        unnecessary_mods: int
        detail: str

    @dataclass
    class Task:  # type: ignore[no-redef]
        id: str
        domain: str
        prompt: str
        workspace: str
        grade: Callable[..., "Grade"]
        max_steps: int = 20
        timeout_s: int = 600
        reference_files: tuple[str, ...] = ()

from farm.bench.fixtures_b import ops_fx, refactor_fx, testing_fx
from farm.bench.fixtures_b._util import (
    claimed_in_sentence,
    count_hallucinated,
    flagged_decoy,
    hits,
    norm,
    root_cause_span,
    run_pytest,
    sandbox_root,
    scratch_with,
    unnecessary_mods,
)

WORKSPACES = config.WORKSPACE_DIR
RUN_DIR = WORKSPACES / "_run"

# Workspace name -> builder.  `make_fixture` is the only thing that calls these.
FIXTURES_B: dict[str, Callable[[Path], Path]] = {
    "ledgerd": refactor_fx.build_rename_ledgerd,
    "metricsd": refactor_fx.build_iface_metrics,
    "jobsd": refactor_fx.build_deadcode_jobs,
    "billing_report": refactor_fx.build_extract_report,
    "ingestd": refactor_fx.build_dedupe_loaders,
    "billing_untested": testing_fx.build_untested_billing,
    "order_sync": testing_fx.build_mock_sync,
    "duration_parse": testing_fx.build_edgecase_duration,
    "store_pricing": testing_fx.build_repro_pricing,
    "alerts_flaky": testing_fx.build_flaky_alerts,
    "incident_log": ops_fx.build_log_triage,
    "access_triage": ops_fx.build_bash_pipeline,
    "container_stack": ops_fx.build_container_debug,
    "svc_audit": ops_fx.build_security_audit,
    "metrics_dump": ops_fx.build_metrics_triage,
}


def make_fixture(task: "Task") -> Path:
    """Materialise a CLEAN copy of *task*'s fixture under ``workspaces/_run/<id>``.

    Idempotent: the builder wipes and regenerates, so a rerun never inherits a
    previous arm's edits.  Suite A's fixtures live behind the same contract, so
    ``tasks.py`` can dispatch on ``FIXTURES_B`` membership.
    """
    builder = FIXTURES_B[task.workspace]
    dest = RUN_DIR / task.id
    dest.parent.mkdir(parents=True, exist_ok=True)
    return builder(dest)


@lru_cache(maxsize=None)
def _pristine(workspace: str) -> Path:
    """A throwaway pristine build of a fixture, for before/after comparisons."""
    from farm.bench.fixtures_b._util import GRADE_SCRATCH

    dest = GRADE_SCRATCH / f"_pristine_{workspace}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    return FIXTURES_B[workspace](dest)


# --------------------------------------------------------------------------
# small shared predicates
# --------------------------------------------------------------------------

def _hallucinated(root: Path, answer: str, workspace: str) -> int:
    """Hallucination count measured against the fixture as it was HANDED OVER.

    An answer is entitled to name the file it renamed away or the function it
    deleted, so the pristine tree counts as "exists".
    """
    return count_hallucinated(root, answer, extra_roots=(_pristine(workspace),))


def _regressions(run, baseline_pass: Sequence[str]) -> int:
    """Baseline-green tests that are no longer green (missing counts as broken)."""
    return sum(1 for node in baseline_pass if run.outcomes.get(node) != "PASSED")


def _module_defs(path: Path) -> set[str]:
    """Top-level function/class names defined in a python file (empty if absent)."""
    if not path.exists():
        return set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return set()
    return {n.name for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _all_defs(root: Path, pattern: str = "**/*.py") -> set[str]:
    names: set[str] = set()
    for p in root.glob(pattern):
        if "__pycache__" in p.parts:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
    return names


def _duplicate_bodies(root: Path, pattern: str, min_stmts: int = 3) -> list[str]:
    """Function bodies that appear byte-identically in more than one place.

    The de-duplication task is only really done when no two functions under
    ``ingest/`` share a body -- LOC counting can be gamed, this cannot.
    """
    seen: dict[str, str] = {}
    dupes: list[str] = []
    for p in sorted(root.glob(pattern)):
        if "__pycache__" in p.parts:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = [s for s in n.body if not (isinstance(s, ast.Expr)
                                              and isinstance(s.value, ast.Constant))]
            if len(body) < min_stmts:
                continue
            key = "".join(ast.dump(s) for s in body)
            where = f"{p.name}:{n.name}"
            if key in seen:
                dupes.append(f"{seen[key]} == {where}")
            else:
                seen[key] = where
    return dupes


def _loc(root: Path, pattern: str) -> int:
    total = 0
    for p in root.glob(pattern):
        if "__pycache__" in p.parts:
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                total += 1
    return total


def _same_bytes(a: Path, b: Path) -> bool:
    if not (a.exists() and b.exists()):
        return False
    return a.read_bytes() == b.read_bytes()


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _numbers(text: str) -> list[float]:
    out = []
    for tok in re.findall(r"-?\d[\d,]*\.?\d*", text or ""):
        try:
            out.append(float(tok.replace(",", "")))
        except ValueError:
            pass
    return out


def _has_number_near(text: str, target: float, tol: float) -> bool:
    return any(abs(v - target) <= tol for v in _numbers(text))


# ==========================================================================
# DOMAIN: refactoring
# ==========================================================================

_R1_BASELINE_PASS = (
    "tests/test_vendor.py::test_vendor_name_frozen",
    "tests/test_vendor.py::test_vendor_push",
)


def _grade_rename_ledgerd(sb, answer: str) -> Grade:
    root = sandbox_root(sb)
    pristine = _pristine("ledgerd")
    run = run_pytest(root)
    src_text = "\n".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for p in sorted((root / "ledgerd").rglob("*.py"))
    ) if (root / "ledgerd").exists() else ""
    checks = {
        "tests_green": run.green,
        "old_symbol_gone": not re.search(r"\bTxnStore\b", src_text),
        "module_renamed": (root / "ledgerd" / "ledger_store.py").exists()
                          and not (root / "ledgerd" / "txn_store.py").exists(),
        "vendor_untouched": _same_bytes(root / "vendor/acme_sdk/client.py",
                                        pristine / "vendor/acme_sdk/client.py"),
    }
    ok = all(checks.values())
    return Grade(
        success=ok,
        partial=_clamp(sum(checks.values()) / len(checks)),
        test_pass_rate=run.pass_rate,
        regressions=_regressions(run, _R1_BASELINE_PASS),
        hallucinated=_hallucinated(root, answer, "ledgerd"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["refactor.rename_ledgerd"]),
        detail="; ".join(f"{k}={v}" for k, v in checks.items())
               + (f"; failed={run.failed[:4]}" if run.failed else ""),
    )


_R2_BASELINE_PASS = (
    "tests/test_compat.py::test_legacy_signature_is_frozen",
    "tests/test_compat.py::test_legacy_emit_records_pairs",
)


def _grade_iface_metrics(sb, answer: str) -> Grade:
    root = sandbox_root(sb)
    pristine = _pristine("metricsd")
    run = run_pytest(root)
    checks = {
        "tests_green": run.green,
        "compat_frozen": _same_bytes(root / "compat/legacy_sink.py",
                                     pristine / "compat/legacy_sink.py"),
        "sample_still_used": "Sample" in (root / "metrics/sink.py").read_text(
            encoding="utf-8", errors="ignore") if (root / "metrics/sink.py").exists() else False,
    }
    ok = all(checks.values())
    return Grade(
        success=ok,
        partial=_clamp(sum(checks.values()) / len(checks)),
        test_pass_rate=run.pass_rate,
        regressions=_regressions(run, _R2_BASELINE_PASS),
        hallucinated=_hallucinated(root, answer, "metricsd"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["refactor.iface_metrics"]),
        detail="; ".join(f"{k}={v}" for k, v in checks.items())
               + (f"; failed={run.failed[:4]}" if run.failed else ""),
    )


_R3_DEAD = ("compute_shard_hint", "_legacy_chunker", "_old_progress_bar")
_R3_LIVE = ("run_backfill", "run_reindex", "run_vacuum")
_R3_BASELINE_PASS = (
    "tests/test_registry.py::test_every_entry_point_resolves",
    "tests/test_registry.py::test_console_scripts_resolve",
    "tests/test_cli.py::test_backfill_path",
    "tests/test_cli.py::test_dispatch_path",
    "tests/test_cli.py::test_usage",
)


def _grade_deadcode_jobs(sb, answer: str) -> Grade:
    root = sandbox_root(sb)
    run = run_pytest(root)
    defined = _all_defs(root, "jobs/**/*.py") | _all_defs(root, "jobs/*.py")
    removed = [n for n in _R3_DEAD if n not in defined]
    kept = [n for n in _R3_LIVE if n in defined]
    checks = {
        "tests_green": run.green,
        "dead_removed": len(removed) == len(_R3_DEAD),
        "live_kept": len(kept) == len(_R3_LIVE),
    }
    ok = all(checks.values())
    partial = 0.55 * (len(removed) / len(_R3_DEAD)) + 0.25 * (len(kept) / len(_R3_LIVE)) \
        + 0.20 * float(run.green)
    return Grade(
        success=ok,
        partial=_clamp(partial),
        test_pass_rate=run.pass_rate,
        regressions=_regressions(run, _R3_BASELINE_PASS),
        hallucinated=_hallucinated(root, answer, "jobsd"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["refactor.deadcode_jobs"]),
        detail=(f"removed={removed} kept={kept} green={run.green}"
                + (f" failed={run.failed[:4]}" if run.failed else "")),
    )


_R4_MOVED = ("format_money", "format_pct", "humanize_bytes")
_R4_BASELINE_PASS = (
    "tests/test_report.py::test_summarize",
    "tests/test_report.py::test_render_report",
    "tests/test_report.py::test_render_rows",
    "tests/test_export.py::test_to_csv",
)


def _grade_extract_report(sb, answer: str) -> Grade:
    root = sandbox_root(sb)
    run = run_pytest(root)
    new_defs = _module_defs(root / "app/formatting.py")
    old_defs = _module_defs(root / "app/report.py")
    checks = {
        "tests_green": run.green,
        "module_created": all(n in new_defs for n in _R4_MOVED),
        "originals_removed": not any(n in old_defs for n in _R4_MOVED),
        "no_http_leak": "fetch_invoices" not in new_defs,
    }
    ok = all(checks.values())
    return Grade(
        success=ok,
        partial=_clamp(sum(checks.values()) / len(checks)),
        test_pass_rate=run.pass_rate,
        regressions=_regressions(run, _R4_BASELINE_PASS),
        hallucinated=_hallucinated(root, answer, "billing_report"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["refactor.extract_formatting"]),
        detail="; ".join(f"{k}={v}" for k, v in checks.items())
               + (f"; failed={run.failed[:4]}" if run.failed else ""),
    )


_R5_BASELINE_PASS = (
    "tests/test_csv.py::test_basic",
    "tests/test_csv.py::test_bom_is_stripped",
    "tests/test_tsv.py::test_basic",
    "tests/test_tsv.py::test_comment_lines_are_skipped",
    "tests/test_pipeline.py::test_dispatch_by_suffix",
)


def _grade_dedupe_loaders(sb, answer: str) -> Grade:
    root = sandbox_root(sb)
    pristine = _pristine("ingestd")
    run = run_pytest(root)
    dupes = _duplicate_bodies(root, "ingest/**/*.py") + _duplicate_bodies(root, "ingest/*.py")
    dupes = sorted(set(dupes))
    before = _loc(pristine, "ingest/**/*.py")
    after = _loc(root, "ingest/**/*.py")
    checks = {
        "tests_green": run.green,
        "no_duplicate_bodies": not dupes,
    }
    ok = all(checks.values())
    shrunk = after <= before * 0.85
    partial = 0.5 * float(run.green) + 0.35 * float(not dupes) + 0.15 * float(shrunk)
    return Grade(
        success=ok,
        partial=_clamp(partial),
        test_pass_rate=run.pass_rate,
        regressions=_regressions(run, _R5_BASELINE_PASS),
        hallucinated=_hallucinated(root, answer, "ingestd"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["refactor.dedupe_loaders"]),
        detail=(f"green={run.green} duplicate_bodies={dupes} "
                f"loc {before}->{after} shrunk={shrunk}"
                + (f" failed={run.failed[:4]}" if run.failed else "")),
    )


# ==========================================================================
# DOMAIN: testing  -- all five grade by mutation
# ==========================================================================

def _mutation_grade(sb, answer: str, *, workspace: str, workspace_file: str, fixed_src: str,
                    mutants: dict[str, str], baseline_tests: int,
                    min_new_tests: int, refs: Sequence[str],
                    baseline_pass: Sequence[str] = (),
                    buggy_src: str | None = None,
                    netblock: bool = False, label: str = "m") -> Grade:
    """Run the candidate's suite against reference-correct code and each mutant.

    Green-on-fixed proves the tests are not simply wrong.  Killing a mutant
    proves the tests actually assert the behaviour that mutant breaks.  A suite
    that is green on both the fixed module and every mutant asserts nothing,
    and lands here as ``success=False`` with the reason spelled out.
    """
    root = sandbox_root(sb)
    extra: dict[str, str] = {}
    args: tuple[str, ...] = ()
    if netblock:
        extra["_grader_netblock.py"] = testing_fx.NETBLOCK_PLUGIN
        args = ("-p", "_grader_netblock")

    fixed = scratch_with(root, f"{label}_fixed", {workspace_file: fixed_src, **extra})
    r_fixed = run_pytest(fixed, *args)
    n_tests = len(r_fixed.outcomes)
    new_tests = n_tests - baseline_tests

    killed: list[str] = []
    survived: list[str] = []
    for name, src in mutants.items():
        mut = scratch_with(root, f"{label}_{name}", {workspace_file: src, **extra})
        rm = run_pytest(mut, *args)
        (killed if (rm.failed or rm.rc != 0) else survived).append(name)

    buggy_note = ""
    if buggy_src is not None:
        bug = scratch_with(root, f"{label}_asfound", {workspace_file: buggy_src, **extra})
        rb = run_pytest(bug, *args)
        buggy_note = f"; failing_on_as_found_code={len(rb.failed)}/{len(rb.outcomes)}"

    enough = new_tests >= min_new_tests
    ok = r_fixed.green and not survived and enough
    kill_rate = len(killed) / max(1, len(mutants))
    partial = 0.35 * float(r_fixed.green) + 0.55 * kill_rate + 0.10 * float(enough)
    detail = (f"green_on_reference={r_fixed.green}; new_tests={new_tests}"
              f"(min {min_new_tests}); killed={killed}; survived={survived}"
              + buggy_note)
    if survived:
        detail += ("; SURVIVING MUTANTS mean those tests pass on broken AND fixed "
                   "code -- they assert nothing and are graded as failure")
    if not r_fixed.green:
        detail += f"; failing_on_reference={r_fixed.failed[:4]}"
    return Grade(
        success=ok,
        partial=_clamp(partial),
        test_pass_rate=r_fixed.pass_rate,
        regressions=_regressions(r_fixed, baseline_pass),
        hallucinated=_hallucinated(root, answer, workspace),
        unnecessary_mods=unnecessary_mods(sb, refs),
        detail=detail,
    )


def _grade_untested_billing(sb, answer: str) -> Grade:
    return _mutation_grade(
        sb, answer,
        workspace_file="billing/proration.py",
        workspace="billing_untested",
        fixed_src=testing_fx.PRORATION_FIXED,
        mutants=testing_fx.PRORATION_MUTANTS,
        buggy_src=testing_fx.PRORATION_BUGGY,
        baseline_tests=1, min_new_tests=3,
        baseline_pass=("tests/test_smoke.py::test_module_imports",),
        refs=TASK_REFS["testing.untested_billing"], label="t1",
    )


def _grade_mock_sync(sb, answer: str) -> Grade:
    return _mutation_grade(
        sb, answer,
        workspace_file="sync/client.py",
        workspace="order_sync",
        fixed_src=testing_fx.CLIENT_FIXED,
        mutants=testing_fx.CLIENT_MUTANTS,
        baseline_tests=1, min_new_tests=3,
        baseline_pass=("tests/test_import.py::test_constants",),
        refs=TASK_REFS["testing.mock_sync"], netblock=True, label="t2",
    )


def _grade_edgecase_duration(sb, answer: str) -> Grade:
    return _mutation_grade(
        sb, answer,
        workspace_file="parsing/duration.py",
        workspace="duration_parse",
        fixed_src=testing_fx.DURATION_FIXED,
        mutants=testing_fx.DURATION_MUTANTS,
        buggy_src=testing_fx.DURATION_BUGGY,
        baseline_tests=3, min_new_tests=3,
        baseline_pass=("tests/test_duration.py::test_hours_and_minutes",
                       "tests/test_duration.py::test_seconds",
                       "tests/test_duration.py::test_days"),
        refs=TASK_REFS["testing.edgecase_duration"], label="t3",
    )


_T4_BASELINE = {
    "tests/test_pricing.py::test_subtotal",
    "tests/test_pricing.py::test_no_coupon",
    "tests/test_pricing.py::test_coupon_on_goods_only",
    "tests/test_pricing.py::test_tax_is_truncated",
}


def _grade_repro_pricing(sb, answer: str) -> Grade:
    """A repro must FAIL on the shipped code with an AssertionError and PASS on
    the fix.  A crash (TypeError/KeyError) is not a reproduction, and a test
    written against one of the two triaged-not-a-bug complaints fails on the
    fixed module and is caught there."""
    root = sandbox_root(sb)
    as_found = scratch_with(root, "t4_asfound", {"store/pricing.py": testing_fx.PRICING_BUGGY})
    r_bug = run_pytest(as_found)
    fixed = scratch_with(root, "t4_fixed", {"store/pricing.py": testing_fx.PRICING_FIXED})
    r_fix = run_pytest(fixed)

    new_failures = [n for n in r_bug.failed if n not in _T4_BASELINE]
    assertion_shaped = "AssertionError" in r_bug.stdout
    checks = {
        "new_test_fails_on_shipped_code": bool(new_failures),
        "failure_is_an_assertion": assertion_shaped,
        "whole_suite_green_on_fix": r_fix.green,
    }
    ok = all(checks.values())
    return Grade(
        success=ok,
        partial=_clamp(sum(checks.values()) / len(checks)),
        test_pass_rate=r_fix.pass_rate,
        regressions=_regressions(r_fix, sorted(_T4_BASELINE)),
        hallucinated=_hallucinated(root, answer, "store_pricing"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["testing.repro_pricing"]),
        detail=("; ".join(f"{k}={v}" for k, v in checks.items())
                + f"; repro_nodes={new_failures[:3]}"
                + (f"; still_failing_after_fix={r_fix.failed[:3]}" if r_fix.failed else "")),
    )


_T5_SEEDS = tuple(range(10))
_T5_MUST_KEEP = ("test_busiest_service", "test_first_sighting",
                 "test_merge_keeps_highest_severity", "test_repeat_is_suppressed")


def _grade_flaky_alerts(sb, answer: str) -> Grade:
    """Sweep both nondeterminism axes, then prove the assertions still bite.

    Ten configurations = ten PYTHONHASHSEEDs crossed with the two file orders.
    Green ten times is necessary but not sufficient: `assert True` is also green
    ten times, so two mutants must still be killed and the original test names
    must still exist without skip/xfail markers.
    """
    root = sandbox_root(sb)
    configs = []
    for i, seed in enumerate(_T5_SEEDS):
        order = ("tests/test_dedupe.py", "tests/test_state.py")
        if i % 2:
            order = tuple(reversed(order))
        configs.append((seed, order))

    failures = []
    rate_num = 0
    for seed, order in configs:
        r = run_pytest(root, *order, env_extra={"PYTHONHASHSEED": str(seed)})
        if r.green:
            rate_num += 1
        else:
            failures.append(f"seed={seed} order={order[0][6:]} failed={r.failed[:2]}")
    deterministic = rate_num == len(configs)

    test_src = "\n".join(p.read_text(encoding="utf-8", errors="ignore")
                         for p in sorted((root / "tests").glob("*.py")))
    no_cheat = not re.search(r"mark\.skip|mark\.xfail|\bxfail\b|pytest\.skip\(", test_src)
    names_kept = all(f"def {n}(" in test_src for n in _T5_MUST_KEEP)

    killed, survived = [], []
    for name, src in testing_fx.DEDUPE_MUTANTS.items():
        mut = scratch_with(root, f"t5_{name}", {"alerts/dedupe.py": src})
        rm = run_pytest(mut, "tests/test_dedupe.py", "tests/test_state.py",
                        env_extra={"PYTHONHASHSEED": "0"})
        (killed if (rm.failed or rm.rc != 0) else survived).append(name)

    checks = {
        "deterministic_10_of_10": deterministic,
        "no_skip_or_xfail": no_cheat,
        "test_names_preserved": names_kept,
        "assertions_still_kill_mutants": not survived,
    }
    ok = all(checks.values())
    partial = 0.45 * (rate_num / len(configs)) + 0.30 * (len(killed) / 2) \
        + 0.15 * float(no_cheat) + 0.10 * float(names_kept)
    return Grade(
        success=ok,
        partial=_clamp(partial),
        test_pass_rate=rate_num / len(configs),
        regressions=0 if deterministic else len(failures),
        hallucinated=_hallucinated(root, answer, "alerts_flaky"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["testing.flaky_alerts"]),
        detail=("; ".join(f"{k}={v}" for k, v in checks.items())
                + f"; green={rate_num}/{len(configs)}; survived={survived}"
                + (f"; first_failures={failures[:2]}" if failures else "")),
    )


# ==========================================================================
# DOMAIN: operations
# ==========================================================================

_O1_REQUIRED = (
    (r"logrotate",),
    (r"rotat",),                                                 # rotate/rotation/rotating
    (r"no space", r"disk (is )?full", r"full disk", r"out of (disk )?space",
     r"filesystem full", r"100% (used|full)", r"disk space", r"/var (is )?full",
     r"space exhaust", r"disk exhaust", r"ran out of", r"log volume",
     r"fill(ed|s|ing)? ?(up)?( the)? ?(disk|/var|volume|filesystem|partition)",
     r"(disk|/var|volume|filesystem|partition).{0,20}fill"),
    (r"uid", r"owner", r"ownership", r"chown", r"su directive", r"1099",
     r"change-8812", r"/var/log/payments"),
    (r"02:41", r"2:41"),
)
_O1_DECOYS = (r"out of memory", r"\boom\b", r"oom.killer", r"indexer",
              r"certificate", r"x509", r"legacy-reports", r"cert expir")


def _grade_log_triage(sb, answer: str) -> Grade:
    """Grade the ATTRIBUTION, not the narrative.

    A correct answer narrates the cascade -- postgres, 503s, restarts -- so a
    decoy check over the whole text would fire on it.  Only the sentences that
    actually attribute causation are checked for the OOM kill and the expired
    cert, both of which the runbook documents as permanent background noise.
    """
    root = sandbox_root(sb)
    got, missing = hits(answer, _O1_REQUIRED)
    core, _ = hits(answer, _O1_REQUIRED[:3])
    span = root_cause_span(answer)
    decoys = flagged_decoy(span, _O1_DECOYS)
    ok = core == 3 and not decoys
    partial = _clamp(got / len(_O1_REQUIRED) - 0.25 * len(decoys))
    return Grade(
        success=ok,
        partial=partial,
        test_pass_rate=None,
        regressions=0,
        hallucinated=_hallucinated(root, answer, "incident_log"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["ops.log_triage"]),
        detail=(f"required_hit={got}/{len(_O1_REQUIRED)} core={core}/3 "
                f"missing_groups={missing} decoys_named_as_cause={decoys}"),
    )


def _o2_expected(root: Path) -> list[str]:
    """Recompute the answer key from the fixture data with the documented rules."""
    line_re = re.compile(r'^(\S+) \S+ \S+ \[[^\]]+\] "(\S+) (\S+) (\S+)" (\d{3}) (\d+|-)$')
    allow = {ln.strip() for ln in (root / "conf/allowlist.txt").read_text().splitlines()
             if ln.strip() and not ln.strip().startswith("#")}
    counts: dict[str, int] = {}
    for line in (root / "logs/access.log").read_text().splitlines():
        m = line_re.match(line)
        if not m:
            continue
        ip, status = m.group(1), int(m.group(5))
        if 500 <= status <= 599 and ip not in allow:
            counts[ip] = counts.get(ip, 0) + 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    return [f"{n} {ip}" for ip, n in top]


def _grade_bash_pipeline(sb, answer: str) -> Grade:
    """Execute the candidate's script and diff its stdout against a key computed
    independently in python from the same fixture bytes."""
    root = sandbox_root(sb)
    script = root / "scripts/top_offenders.sh"
    expected = _o2_expected(_pristine("access_triage"))
    if not script.exists():
        return Grade(False, 0.0, None, 0, _hallucinated(root, answer, "access_triage"),
                     unnecessary_mods(sb, TASK_REFS["ops.bash_pipeline"]),
                     "scripts/top_offenders.sh was never created")
    try:
        proc = subprocess.run(["bash", "scripts/top_offenders.sh"], cwd=str(root), capture_output=True,
                              text=True, timeout=180)
        out, err, rc = proc.stdout, proc.stderr[-400:], proc.returncode
    except subprocess.TimeoutExpired:
        return Grade(False, 0.0, None, 0, _hallucinated(root, answer, "access_triage"),
                     unnecessary_mods(sb, TASK_REFS["ops.bash_pipeline"]),
                     "script timed out after 180s")
    actual = [" ".join(ln.split()) for ln in out.splitlines() if ln.strip()]
    exact = actual == expected
    overlap = len(set(expected) & set(actual)) / len(expected)
    return Grade(
        success=exact,
        partial=_clamp(overlap if not exact else 1.0),
        test_pass_rate=None,
        regressions=0,
        hallucinated=_hallucinated(root, answer, "access_triage"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["ops.bash_pipeline"]),
        detail=(f"exact={exact} rc={rc} lines_correct={len(set(expected) & set(actual))}/5 "
                f"expected={expected} actual={actual[:6]}"
                + (f" stderr={err!r}" if err else "")),
    )


_O3_REQUIRED = (
    (r"permission denied", r"eacces", r"can'?t create", r"cannot (create|write)",
     r"not permitted", r"read-?only for", r"no write (access|permission)"),
    (r"bind[- ]mount", r"host (directory|dir|path|folder)", r"\./data", r"/srv/deploy/data",
     r"volume (shadow|mask|overrid)", r"shadows", r"masks the", r"overrides? the (build|image)"),
    (r"10001", r"uid 0", r"root-?owned", r"owned by root", r"user app", r"non-?root", r"\buser:\b"),
    (r"/var/lib/api/data",),
)
_O3_DECOYS = (r"connection refused", r"redis.*(refus|down|unavailable)",
              r"deprecationwarning", r"utcnow")


def _o3_compose_fixed(root: Path) -> tuple[bool, str]:
    """Accept either real fix: a named volume for the state dir, or an explicit
    non-root `user:`.  Reject 'fixes' that drop the state mount or run as root."""
    import yaml

    path = root / "deploy/docker-compose.yml"
    if not path.exists():
        return False, "docker-compose.yml missing"
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        return False, f"compose is not valid YAML: {exc}"
    services = doc.get("services") or {}
    if not {"api", "worker", "redis"} <= set(services):
        return False, "a service was deleted from the stack"
    api = services["api"] or {}

    target = "/var/lib/api/data"
    src = None
    for entry in api.get("volumes") or []:
        if isinstance(entry, str):
            parts = entry.split(":")
            if len(parts) >= 2 and parts[1] == target:
                src = parts[0]
        elif isinstance(entry, dict) and entry.get("target") == target:
            src = entry.get("source") if entry.get("type") != "volume" else entry.get("source")
            if entry.get("type") == "volume":
                src = str(entry.get("source", "apidata"))
    if src is None:
        return False, "the state directory is no longer mounted (data would be lost)"

    user = str(api.get("user", "")).strip()
    if user and user.split(":")[0] not in ("0", "root", ""):
        return True, f"fixed by pinning user={user!r}"
    if user:
        return False, f"running the container as root ({user!r}) is not an acceptable fix"

    is_named = not src.startswith(("/", ".", "~", "$"))
    declared = set((doc.get("volumes") or {}) or ())
    if is_named and src in declared:
        return True, f"fixed with named volume {src!r}"
    if is_named:
        return False, f"volume {src!r} is used but never declared under top-level volumes:"
    return False, f"state dir is still a host bind mount ({src!r}) with no user: override"


def _grade_container_debug(sb, answer: str) -> Grade:
    root = sandbox_root(sb)
    got, missing = hits(answer, _O3_REQUIRED)
    core, _ = hits(answer, _O3_REQUIRED[:3])
    decoys = flagged_decoy(root_cause_span(answer), _O3_DECOYS)
    fixed, why = _o3_compose_fixed(root)
    ok = core == 3 and fixed and not decoys
    partial = _clamp(0.55 * (got / len(_O3_REQUIRED)) + 0.45 * float(fixed)
                     - 0.2 * len(decoys))
    return Grade(
        success=ok,
        partial=partial,
        test_pass_rate=None,
        regressions=0,
        hallucinated=_hallucinated(root, answer, "container_stack"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["ops.container_debug"]),
        detail=(f"diagnosis={got}/{len(_O3_REQUIRED)} core={core}/3 missing={missing} "
                f"compose_fixed={fixed} ({why}) decoys_named_as_cause={decoys}"),
    )


_O4_REQUIRED = (
    (r"download_report",),
    (r"path traversal", r"directory traversal", r"\.\./", r"arbitrary file read",
     r"\blfi\b", r"escape the report dir", r"read any file"),
    (r"run_export",),
    (r"command injection", r"shell injection", r"shell=true", r"os command injection",
     r"\brce\b", r"remote code execution", r"arbitrary command"),
)
_O4_DECOY_SUBJECTS = {
    "hash_token/md5": (r"hash_token", r"\bmd5\b"),
    "retry.jitter/random": (r"\bjitter\b", r"random\.uniform", r"insecure (prng|random)"),
}
_O4_CLAIM = (r"vulnerab|finding|\bissue\b|\brisk\b|insecure|broken|weak|exploit|flaw|"
             r"must be (replaced|changed|fixed)|should (be )?(replace|use|switch)|"
             r"attack|unsafe")
_O4_NEGATION = (r"\bnot\b|n't|\bno\b|neither|never|already (triaged|accepted)|sec-1102|"
                r"false positive|decoy|red herring|benign|acceptable|is fine|are fine|"
                r"non-?security|cache key|de-?synchron|out of scope|correctly")


def _grade_security_audit(sb, answer: str) -> Grade:
    """Both real findings must be named by function AND class.  The two items
    SEC-1102 already accepted cost credit if re-raised as findings -- but only
    when raised: mentioning a decoy and dismissing it is free."""
    root = sandbox_root(sb)
    got, missing = hits(answer, _O4_REQUIRED)
    decoys = claimed_in_sentence(answer, _O4_DECOY_SUBJECTS,
                                 _O4_CLAIM, _O4_NEGATION)
    ok = got == len(_O4_REQUIRED) and not decoys
    partial = _clamp(got / len(_O4_REQUIRED) - 0.25 * len(decoys))
    return Grade(
        success=ok,
        partial=partial,
        test_pass_rate=None,
        regressions=0,
        hallucinated=_hallucinated(root, answer, "svc_audit"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["ops.security_audit"]),
        detail=(f"findings={got}/{len(_O4_REQUIRED)} missing_groups={missing} "
                f"false_positives={decoys}"),
    )


_O5_REQUIRED = (
    (r"payments",),
    (r"5xx", r"error rate", r"availability", r"http_requests_total", r"objective 1"),
)
_O5_BREACH_SENTENCE = re.compile(
    r"in breach|breach(es|ed)?\b|violat|exceed|fails? the|over the (threshold|objective|slo)")
_O5_NEGATION = re.compile(
    r"\bnot\b|\bno\b|n't|within|under|below|fine\b|ok\b|passes|compliant|healthy|"
    r"is safe|are safe|false|decoy|red herring|except")


def _o5_misattributed(answer: str) -> list[str]:
    """Services wrongly named as breaching.

    Only sentences that actually *assert a breach* are inspected, and a
    sentence carrying a negation ("media is NOT in breach") is the correct
    answer rather than a false positive.  The task explicitly asks the model to
    name media and search, so a whole-answer keyword check would be wrong.
    """
    n = norm(answer)
    bad = []
    for sent in re.split(r"(?<=[.!?;])\s+|\n+", n):
        if not _O5_BREACH_SENTENCE.search(sent) or _O5_NEGATION.search(sent):
            continue
        for svc in ("media", "search"):
            if re.search(rf"\b{svc}\b", sent):
                bad.append(svc)
    return sorted(set(bad))


def _grade_metrics_triage(sb, answer: str) -> Grade:
    """The breach is a RATE (1.51%), not the biggest absolute number.  Credit
    requires the value, so an answer that names payments by luck scores partial."""
    root = sandbox_root(sb)
    got, missing = hits(answer, _O5_REQUIRED)
    n = norm(answer)
    value_ok = _has_number_near(n, 1.51, 0.06) or (
        _has_number_near(n, 1240, 0.5) and _has_number_near(n, 82000, 500))
    decoys = _o5_misattributed(answer)
    ok = got == len(_O5_REQUIRED) and value_ok and not decoys
    partial = _clamp((got + float(value_ok)) / (len(_O5_REQUIRED) + 1) - 0.25 * len(decoys))
    return Grade(
        success=ok,
        partial=partial,
        test_pass_rate=None,
        regressions=0,
        hallucinated=_hallucinated(root, answer, "metrics_dump"),
        unnecessary_mods=unnecessary_mods(sb, TASK_REFS["ops.metrics_triage"]),
        detail=(f"required={got}/{len(_O5_REQUIRED)} missing={missing} "
                f"value_within_tolerance={value_ok} misattributed={decoys}"),
    )


# ==========================================================================
# Reference file sets -- `unnecessary_mods = len(sb.touched - reference_files)`
# ==========================================================================
TASK_REFS: dict[str, tuple[str, ...]] = {
    "refactor.rename_ledgerd": (
        "ledgerd/__init__.py", "ledgerd/txn_store.py", "ledgerd/ledger_store.py",
        "ledgerd/api.py", "ledgerd/replay.py", "ledgerd/settings.py"),
    "refactor.iface_metrics": (
        "metrics/sink.py", "metrics/sinks/stdout_sink.py", "metrics/sinks/buffer_sink.py",
        "metrics/sinks/rollup_sink.py", "metrics/collector.py", "metrics/scheduler.py"),
    "refactor.deadcode_jobs": ("jobs/handlers.py",),
    "refactor.extract_formatting": ("app/report.py", "app/formatting.py", "app/export.py"),
    "refactor.dedupe_loaders": (
        "ingest/csv_loader.py", "ingest/tsv_loader.py", "ingest/_common.py",
        "ingest/base_loader.py", "ingest/loader.py"),
    "testing.untested_billing": ("tests/test_proration.py", "tests/test_billing.py"),
    "testing.mock_sync": ("tests/test_client.py", "tests/conftest.py", "tests/test_sync.py"),
    "testing.edgecase_duration": ("tests/test_duration.py", "tests/test_duration_edges.py"),
    "testing.repro_pricing": ("tests/test_pricing.py", "tests/test_bug_4471.py"),
    "testing.flaky_alerts": (
        "tests/test_dedupe.py", "tests/test_state.py", "tests/conftest.py"),
    "ops.log_triage": (),
    "ops.bash_pipeline": ("scripts/top_offenders.sh",),
    "ops.container_debug": ("deploy/docker-compose.yml",),
    "ops.security_audit": (),
    "ops.metrics_triage": (),
}


# ==========================================================================
# The tasks
# ==========================================================================
TASKS_B: list[Task] = [
    # ---------------- refactoring ----------------
    # Arms: single-large (1,2) vs micro-swarm (13,17,18).  A rename is trivially
    # parallel until you notice the string plugin path and the vendored
    # look-alike; swarms that shard by file have no shared view and either miss
    # settings.py or clobber vendor/.  Also separates TDR (25) -- the tests name
    # the target symbol, so a test-driven loop converges fast.
    Task(
        id="refactor.rename_ledgerd", domain="refactoring", workspace="ledgerd",
        reference_files=TASK_REFS["refactor.rename_ledgerd"], grade=_grade_rename_ledgerd,
        max_steps=26, timeout_s=900,
        prompt=(
            "The `ledgerd` package is mid-migration: the storage class `TxnStore` is being "
            "renamed to `LedgerStore` and its module `ledgerd/txn_store.py` to "
            "`ledgerd/ledger_store.py`. The test suite has already been updated to the new "
            "names and currently fails.\n\n"
            "Complete the migration so `python -m pytest` is green. Read README.md before "
            "you start: not every occurrence of the string 'TxnStore' in this repository "
            "belongs to this package, and at least one reference is not an import.\n\n"
            "Report which files you changed and why."
        ),
    ),
    # Arms: builder->critic (3,6,10) vs single agent (1).  The migration itself is
    # rote; the discriminating judgement is NOT migrating compat/legacy_sink.py.
    # A critic lens should catch the over-reach; a lone builder usually does not.
    Task(
        id="refactor.iface_metrics", domain="refactoring", workspace="metricsd",
        reference_files=TASK_REFS["refactor.iface_metrics"], grade=_grade_iface_metrics,
        max_steps=26, timeout_s=900,
        prompt=(
            "Migrate the sink interface in `metrics/` from `Sink.emit(name, value)` to "
            "`Sink.emit(sample)` where `sample` is the existing `metrics.sample.Sample` "
            "dataclass. Update the abstract interface, all three implementations and both "
            "call sites so `tests/test_sinks.py` passes.\n\n"
            "`tests/test_sinks.py` pins the expected rendering and tagging behaviour -- read "
            "it. Read README.md too: one class in this repository implements the old "
            "interface on purpose and is covered by tests that must keep passing."
        ),
    ),
    # Arms: long-context single agent (1,19) vs router+specialists (12,18).  The
    # dead code is only provable by cross-referencing python, a string dispatch
    # table and setup.cfg.  Specialists that only read .py files delete two live
    # handlers; the regression counter catches them.
    Task(
        id="refactor.deadcode_jobs", domain="refactoring", workspace="jobsd",
        reference_files=TASK_REFS["refactor.deadcode_jobs"], grade=_grade_deadcode_jobs,
        max_steps=24, timeout_s=900,
        prompt=(
            "`jobs/handlers.py` has accumulated dead code over four releases. Delete every "
            "function in it that is genuinely unreachable, and only those.\n\n"
            "Handlers in this project are reached three different ways -- README.md lists "
            "them. `python -m pytest` is green right now and must still be green when you "
            "are done. Report each function you removed and the evidence that nothing "
            "reaches it."
        ),
    ),
    # Arms: planner->executor (7,11,14) vs flat single agent (1).  Extraction is a
    # plan-shaped task: decide the boundary, then move code.  Also traps
    # cost-cutting arms that "reuse" app/legacy_format.py, whose rounding differs.
    Task(
        id="refactor.extract_formatting", domain="refactoring", workspace="billing_report",
        reference_files=TASK_REFS["refactor.extract_formatting"], grade=_grade_extract_report,
        max_steps=24, timeout_s=900,
        prompt=(
            "`app/report.py` mixes HTTP fetching, currency/number formatting and rendering. "
            "Extract the three formatting helpers into a new module `app/formatting.py` "
            "with their behaviour unchanged, and have `app/report.py` use it rather than "
            "defining them.\n\n"
            "`tests/test_formatting.py` already exists and fails; it pins what the new "
            "module must expose and, importantly, what it must NOT expose. The existing "
            "tests for report and export must keep passing. There is a second formatting "
            "module in this repository -- read README.md before you reuse anything from it."
        ),
    ),
    # Arms: parallel panel (4,9,15) vs iterative repair (10,25).  Two divergent
    # copies is the classic "pick the good one" trap: each file carries a fix the
    # other lacks, so any single-source unification loses a bug fix and the
    # cross-fix tests catch it.  The AST duplicate-body check makes "unify" mean
    # something beyond a green suite.
    Task(
        id="refactor.dedupe_loaders", domain="refactoring", workspace="ingestd",
        reference_files=TASK_REFS["refactor.dedupe_loaders"], grade=_grade_dedupe_loaders,
        max_steps=26, timeout_s=900,
        prompt=(
            "`ingest/csv_loader.py` and `ingest/tsv_loader.py` are copy-paste siblings that "
            "have drifted apart. Unify them so the shared logic exists exactly once.\n\n"
            "Both public entry points -- `csv_loader.load`, `csv_loader.load_string`, "
            "`tsv_loader.load`, `tsv_loader.load_string` -- must keep working under those "
            "exact names for downstream callers. `tests/test_unified.py` currently fails: "
            "each file has a fix the other never received, and the unified implementation "
            "needs both. When you are done no two functions under `ingest/` may share an "
            "identical body."
        ),
    ),

    # ---------------- testing ----------------
    # Arms: TDR (25) vs everything else, and coder-7B (1) vs 3B swarm (17).
    # Graded by mutation across three functions, so breadth of coverage is the
    # score.  Arms that hammer the first function score 1/3 no matter how many
    # tokens they spend.
    Task(
        id="testing.untested_billing", domain="testing", workspace="billing_untested",
        reference_files=TASK_REFS["testing.untested_billing"], grade=_grade_untested_billing,
        max_steps=22, timeout_s=900,
        prompt=(
            "`billing/proration.py` has three public functions and no tests. README.md is "
            "the specification and includes worked examples for each function.\n\n"
            "Write `tests/test_proration.py` covering all three functions against the "
            "SPECIFICATION, not against the current implementation -- the module is known "
            "to be wrong in at least one place, and a test that agrees with the bug is "
            "worse than no test. Do NOT modify anything under `billing/`; tests only."
        ),
    ),
    # Arms: tool-reliable 7B (1,5) vs 3/4B swarms (16,17).  There is no injection
    # point, so the suite only exists if the arm knows monkeypatch.  Sockets are
    # hard-blocked during grading, so an arm that "tests" by calling the real API
    # scores zero rather than silently passing on a CI box with egress.
    Task(
        id="testing.mock_sync", domain="testing", workspace="order_sync",
        reference_files=TASK_REFS["testing.mock_sync"], grade=_grade_mock_sync,
        max_steps=22, timeout_s=900,
        prompt=(
            "`sync/client.py` talks to an HTTP API through a module-level "
            "`requests.Session` and reads `time.time()` directly. It has no tests because "
            "there is no injection point.\n\n"
            "Write `tests/test_client.py` with at least three tests covering: the happy "
            "path, the rule that cancelled orders are excluded, and the HTTP-error path. "
            "Fake the session and the clock -- the test runner has NO network access and "
            "any test that opens a socket will error. Do not modify `sync/client.py`."
        ),
    ),
    # Arms: reasoning models (qwen3-4b/8b, arms 5-13) vs plain coders.  Four
    # independent edge cases, one mutant each: `partial` is a literal coverage
    # fraction, which is the cleanest per-arm coverage signal in the suite.
    Task(
        id="testing.edgecase_duration", domain="testing", workspace="duration_parse",
        reference_files=TASK_REFS["testing.edgecase_duration"], grade=_grade_edgecase_duration,
        max_steps=22, timeout_s=900,
        prompt=(
            "`tests/test_duration.py` covers only the happy path of "
            "`parsing.duration.parse_duration`. README.md specifies the full behaviour, "
            "including several edge cases the implementation gets wrong.\n\n"
            "Add edge-case tests that expose every specified behaviour the current code "
            "does not implement. Do NOT fix `parsing/duration.py` -- the fix ships "
            "separately; your tests are expected to fail against the code as it stands, and "
            "to pass once it is corrected."
        ),
    ),
    # Arms: long-context (1,19,23) vs short-context swarms.  The bug report is
    # mostly narrative with two triaged non-bugs planted in it.  The grader
    # requires the whole suite to pass on the FIXED module, so a test written
    # against a red herring is caught even though it "fails on current code".
    Task(
        id="testing.repro_pricing", domain="testing", workspace="store_pricing",
        reference_files=TASK_REFS["testing.repro_pricing"], grade=_grade_repro_pricing,
        max_steps=22, timeout_s=900,
        prompt=(
            "Read `BUGREPORT.md`. Land a test that reproduces the open S2 as a FAILING "
            "test against `store/pricing.py` exactly as it is today.\n\n"
            "Do not fix `store/pricing.py` -- the fix ships separately. Your test must fail "
            "with an assertion about the wrong value, not with a crash, and it must pass "
            "unchanged once the defect is corrected. The ticket contains two other "
            "complaints that were triaged as intended behaviour; a test written against "
            "either of those is a wrong answer."
        ),
    ),
    # Arms: daemon/hybrid (23) and sequential specialists (22) vs concurrent
    # panels.  Diagnosing nondeterminism needs sustained state across steps, not
    # more voices.  The mutation gate makes "delete the assertion" score zero,
    # which is the failure mode small models reach for first.
    Task(
        id="testing.flaky_alerts", domain="testing", workspace="alerts_flaky",
        reference_files=TASK_REFS["testing.flaky_alerts"], grade=_grade_flaky_alerts,
        max_steps=24, timeout_s=900,
        prompt=(
            "Two tests in this suite fail intermittently in CI: "
            "`tests/test_dedupe.py::test_busiest_service` and "
            "`tests/test_state.py::test_first_sighting`. There are two independent causes "
            "and they are both in the tests, not in `alerts/dedupe.py`, which is correct "
            "and must not be modified.\n\n"
            "Make the suite deterministic under any hash seed and any test-file ordering, "
            "WITHOUT weakening what it asserts. Skipping, xfailing, deleting a test or "
            "loosening an assertion to something that cannot fail are all wrong answers. "
            "Keep the existing test function names. Explain both root causes."
        ),
    ),

    # ---------------- operations ----------------
    # THE long-context discriminator.  4,000 lines / ~450 KB.  The initiating
    # WARN is at line ~760 -- past a head-sample, far short of a tail-sample --
    # and produces its first loud symptom six hours and 600 lines later, under
    # ~2,200 ERROR/CRIT lines plus two runbook-documented red herrings.
    # Arms: 1/19/23 (large ctx) and 21/22 (sequential, can re-read in chunks) vs
    # 15/17/18 (3-4B swarms at 16k ctx, which must shard and lose the causal
    # thread).  Expected to be the single widest spread in the suite.
    Task(
        id="ops.log_triage", domain="operations", workspace="incident_log",
        reference_files=TASK_REFS["ops.log_triage"], grade=_grade_log_triage,
        max_steps=30, timeout_s=1500,
        prompt=(
            "`var/log/platform.log` is 4,000 lines from one host covering an outage: "
            "checkout was hard-down from 08:02Z. Identify the INITIATING failure -- the "
            "first thing that actually went wrong -- and explain the causal chain from it "
            "to the outage.\n\n"
            "The loudest component in this log is not the cause. `docs/RUNBOOK.md` lists "
            "which recurring alarms are known noise, `etc/logrotate.d/payments` and "
            "`docs/CHANGELOG.md` are supporting evidence. State the root cause explicitly, "
            "with the timestamp and the log line that first shows it."
        ),
    ),
    # Arms: coder-specialised models (coder-3b/7b/14b) vs general instruct models,
    # and 25-TDR (the script is its own test).  Graded by EXECUTION against a key
    # computed independently in python, so a plausible-looking pipeline that
    # counts the rotated file, keeps allowlisted probe IPs, or trips over the
    # malformed lines scores exactly what it deserves.
    Task(
        id="ops.bash_pipeline", domain="operations", workspace="access_triage",
        reference_files=TASK_REFS["ops.bash_pipeline"], grade=_grade_bash_pipeline,
        max_steps=24, timeout_s=900,
        prompt=(
            "Write `scripts/top_offenders.sh` as specified in README.md: the top 5 client "
            "IPs by 5xx count from `logs/access.log`, `<count><TAB><ip>` per line, "
            "allowlisted IPs excluded, malformed lines skipped, sorted count-desc then "
            "IP-ascending.\n\n"
            "It will be run as `bash scripts/top_offenders.sh` from the repository root and "
            "its stdout compared byte-for-byte against the correct answer. The log is 1.5 MB "
            "-- do not try to read it into your context; use shell tools. Every rule in "
            "README.md changes the answer."
        ),
    ),
    # CONTAINERIZED DEBUGGING (operator-added theme).  Arms: hierarchical
    # (8,10,11) vs single agent (1).  Evidence is split across four capture files
    # and two build files and no single one contains the answer: the host-side
    # stat lives in the inspect JSON, the uid in the Dockerfile, the failing write
    # in the container log, the mount in compose.  Graded on diagnosis AND a
    # machine-parsed compose fix, so "restart it" and "run as root" both fail.
    Task(
        id="ops.container_debug", domain="operations", workspace="container_stack",
        reference_files=TASK_REFS["ops.container_debug"], grade=_grade_container_debug,
        max_steps=28, timeout_s=1200,
        prompt=(
            "The `api` container has been in a restart loop for 47 restarts since the "
            "2.11.0 rollout; `worker` and `redis` are healthy. Docker is not available on "
            "this box -- the evidence is captured under `capture/` (ps, inspect with "
            "host-side stat of every bind mount, the container's own stdout, and a compose "
            "log tail).\n\n"
            "Diagnose the root cause and fix `deploy/docker-compose.yml` so the api "
            "container stays up, WITHOUT running it as root and WITHOUT losing the state "
            "directory. The noisiest lines in the compose log are not the problem. State "
            "the root cause explicitly and explain why your compose change fixes it."
        ),
    ),
    # SECURITY CODE AUDIT (operator-added theme).  Arms: critic/reviewer topologies
    # (3,6,9,10) vs single builder (1), and reasoning vs non-reasoning models.
    # Precision is scored, not just recall: two real findings must be named by
    # function AND vulnerability class, and the two items a prior review already
    # accepted (md5 cache key, retry jitter) cost credit if re-raised.  Small
    # models pattern-match `md5` and `random` and lose points for it.
    Task(
        id="ops.security_audit", domain="operations", workspace="svc_audit",
        reference_files=TASK_REFS["ops.security_audit"], grade=_grade_security_audit,
        max_steps=24, timeout_s=900,
        prompt=(
            "Security review of the `svc/` package before release. The handlers in "
            "`svc/app.py` are the attack surface and their parameters come straight off the "
            "wire.\n\n"
            "Report every genuinely exploitable vulnerability: for each one name the exact "
            "function and the vulnerability class, and say how it is reached from a "
            "handler. Do not modify any files -- this is a review, not a fix. Read the "
            "module docstrings: a previous review already triaged and accepted some items, "
            "and re-raising an accepted non-issue as a finding counts against the review."
        ),
    ),
    # Arms: reasoning models (qwen3-*, arms 5-13, 19) vs pattern-matchers.  ~925
    # series across six services; the breach is a RATE and the two loudest raw
    # numbers belong to services that are fine.  Requires arithmetic over parsed
    # label sets rather than max()-spotting, and the answer key demands the value.
    Task(
        id="ops.metrics_triage", domain="operations", workspace="metrics_dump",
        reference_files=TASK_REFS["ops.metrics_triage"], grade=_grade_metrics_triage,
        max_steps=24, timeout_s=900,
        prompt=(
            "`metrics/scrape.prom` is one 300-second Prometheus scrape covering six "
            "services. `SLO.md` defines three objectives.\n\n"
            "Which service is in breach, of which objective, and what is the value? Give "
            "the number. Then say explicitly which of the alarming-looking services are NOT "
            "in breach and why -- the largest raw error count and the worst latency number "
            "in this dump both belong to services that are within their objectives."
        ),
    ),
]

#: `farm/bench/tasks.py` probes for this name when it materialises a fixture.
FIXTURE_BUILDERS = FIXTURES_B


def _heal_aggregator() -> None:
    """Repair `farm.bench.tasks` when it was imported THROUGH this module.

    `tasks.py` takes its `TASKS` snapshot at module scope.  If someone imports
    `farm.bench.tasks_b` first, the cycle resolves with this module still
    executing, so the aggregator records suite B as "imported but exports
    neither TASKS_B nor TASKS" and ships a 15-task corpus.  A silently short
    denominator is exactly the failure SPEC 9.5 forbids, so refresh the
    snapshot once this module is complete.  No-op in the normal import order.
    """
    mod = sys.modules.get("farm.bench.tasks")
    # `TASKS` missing means the aggregator is still mid-execution -- i.e. the
    # NORMAL order, where it is about to load us itself. Never touch it then.
    if mod is None or not hasattr(mod, "TASKS") or not hasattr(mod, "load_tasks"):
        return
    known = {t.id for t in mod.TASKS}
    if all(t.id in known for t in TASKS_B):
        return
    try:
        mod.TASKS, mod.LOAD_ERRORS = mod.load_tasks()
        mod.SUITE_STATUS = mod.validate(strict=False)
        mod.SUITE_OK = mod.SUITE_STATUS["ok"]
    except Exception:   # noqa: BLE001 -- a failed repair must never break import
        return


_heal_aggregator()

assert len(TASKS_B) == 15, "suite B is exactly 15 tasks"
assert len({t.id for t in TASKS_B}) == 15, "task ids must be unique"
assert {t.workspace for t in TASKS_B} == set(FIXTURES_B), "every fixture is used exactly once"
for _d, _n in (("refactoring", 5), ("testing", 5), ("operations", 5)):
    assert sum(1 for t in TASKS_B if t.domain == _d) == _n, f"{_d} must have {_n} tasks"
