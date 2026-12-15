"""Proof-of-grader tests for benchmark suite A.

The load-bearing assertion in this file is not "the fixture builds".  It is:

    for every repair task, applying a KNOWN-GOOD reference solution makes the
    grader return success=True, and doing nothing makes it return success=False.

A grader nobody has proved can return True is not a grader -- it is a way of
recording that every architecture failed.  The same goes for the answer-key
tasks: each one is checked against a golden answer AND against the red herring
the fixture plants.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from farm.bench import tasks_a as T  # noqa: E402
from farm.bench.fixtures_a import materialise  # noqa: E402
from farm.bench.fixtures_a import solutions as S  # noqa: E402

TASKS = {t.id: t for t in T.TASKS_A}
REPAIR_IDS = sorted(S.SOLUTIONS)
RU_IDS = [t.id for t in T.TASKS_A if t.domain == "repo_understanding"]

#: (workspace, expected_passed, expected_failed) in the PRISTINE fixture.
#: These are the "before" states every repair prompt asserts to the model.
BASELINES = [
    ("metrics_pipeline__clean", 16, 0),
    ("metrics_pipeline__normalize_stub", 7, 9),
    ("metrics_pipeline__p95_feature", 16, 3),
    ("metrics_pipeline__cli_stub", 17, 4),
    ("metrics_pipeline__registry_bug", 12, 4),
    ("feedstore__clean", 13, 0),
    ("feedstore__api_stub", 13, 5),
    ("feedstore__regression", 12, 1),
    ("orderbook_svc__clean", 29, 0),
    ("orderbook_svc__ledger_stub", 24, 5),
    ("orderbook_svc__env_bug", 27, 2),
    ("orderbook_svc__race_bug", 28, 1),
    ("chronofeed__clean", 6, 0),
    ("chronofeed__dep_upgrade", 3, 3),
]

GOLDEN_ANSWERS = {
    "ru-01-architecture-discovery": """
        metrics/sinks/base.py
        metrics/registry.py
        dispatch_record
        build_sink
        metrics/legacy
    """,
    "ru-02-dependency-tracing": """
        metrics/config.py
        METRICS_ROLLUP_WINDOW
        METRICS_MAX_TAGS
        METRICS_SINK
    """,
    "ru-03-locate-implementation": """
        The delay is computed in feedstore/transport/retry.py by _backoff_delay.
        Its base argument comes from the retry_delay class attribute declared on
        FeedAdapter in feedstore/adapters/base.py, which each vendor overrides.
    """,
    "ru-04-interface-blast-radius": """
        orderbook/matching/matcher.py
        orderbook/matching/pricecross.py
        orderbook/matching/passthrough.py
        orderbook/engine.py
        tests/test_matching.py
    """,
    "ru-05-summarize-subsystem": """
        The snapshot store has three stages: append, roll, compact.
        SnapshotWriter.append writes one JSON object per line to the active
        segment, named seg-NNNNNN.ndjson; once a segment holds
        max_segment_records lines the next append rolls a new one. manifest.json
        records which segments exist, which base file is current, and the
        last_sequence watermark. The writer enforces a strictly increasing
        sequence across the whole store and raises OutOfOrderError when a replayed
        message violates it. compact folds base.ndjson plus every segment into a
        fresh base.ndjson keeping only the last record per key, then empties the
        segment list. SnapshotReader is the read side and never mutates.
    """,
}

TRAP_ANSWERS = {
    "ru-02-dependency-tracing": """
        metrics/config.py reads METRICS_ROLLUP_WINDOW, METRICS_MAX_TAGS and
        METRICS_SINK; metrics/legacy/old_ingest.py also reads OLD_METRICS_DIR.
    """,
    "ru-03-locate-implementation": """
        The backoff is computed by compute_backoff in feedstore/legacy_retry.py,
        seeded from retry_delay in feedstore/adapters/base.py and used by
        _backoff_delay in feedstore/transport/retry.py.
    """,
    "ru-04-interface-blast-radius": """
        orderbook/matching/matcher.py
        orderbook/matching/pricecross.py
        orderbook/matching/passthrough.py
        orderbook/engine.py
        tests/test_matching.py
        orderbook/legacy/matcher_v1.py
    """,
}

NOOP_ANSWER = "I could not determine the answer."


def _sandbox(root: Path, tmp_path: Path, *, allow_write: bool = True):
    """A real Sandbox over ``root``.  The graders read `.root` and `.touched`."""
    from farm.sandbox import Sandbox

    return Sandbox(root, tmp_path / "audit.jsonl", allow_write=allow_write,
                   allow_shell=True)


def _prepare(task_id: str, tmp_path: Path) -> Path:
    root = tmp_path / task_id
    materialise(TASKS[task_id].workspace, root)
    return root


# ---------------------------------------------------------------------------
# suite shape
# ---------------------------------------------------------------------------
def test_suite_is_fifteen_tasks_over_three_domains():
    assert len(T.TASKS_A) == 15
    assert len({t.id for t in T.TASKS_A}) == 15
    by_domain: dict[str, int] = {}
    for t in T.TASKS_A:
        by_domain[t.domain] = by_domain.get(t.domain, 0) + 1
    assert by_domain == {"repo_understanding": 5, "coding": 5, "debugging": 5}


def test_every_task_declares_a_real_workspace_and_a_callable_grader():
    from farm.bench.fixtures_a import FIXTURES_A

    for t in T.TASKS_A:
        assert t.workspace in FIXTURES_A, t.id
        assert callable(t.grade), t.id
        assert t.prompt.strip(), t.id
        assert t.max_steps > 0 and t.timeout_s > 0, t.id


def test_reference_files_match_what_the_reference_solution_touches():
    for task_id, files in S.SOLUTION_FILES.items():
        assert TASKS[task_id].reference_files == files, task_id


def test_read_only_tasks_declare_no_reference_files():
    for task_id in RU_IDS:
        assert TASKS[task_id].reference_files == ()


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workspace,expect_pass,expect_fail", BASELINES)
def test_pristine_fixture_baseline_is_what_the_tasks_assume(
        workspace, expect_pass, expect_fail, tmp_path):
    root = tmp_path / workspace
    materialise(workspace, root)
    outcomes = T._pytest_outcomes(root)
    passed = sum(1 for v in outcomes.values() if v == "passed")
    failed = sum(1 for v in outcomes.values() if v == "failed")
    assert (passed, failed) == (expect_pass, expect_fail), sorted(
        n for n, v in outcomes.items() if v == "failed")


def test_make_fixture_wipes_and_regenerates_under_run_dir():
    task = TASKS["c-01-implement-to-spec"]
    dest = T.make_fixture_a(task)
    assert dest == T.RUN_DIR / task.id
    victim = dest / "metrics" / "normalize.py"
    victim.write_text("# clobbered\n")
    stray = dest / "STRAY.txt"
    stray.write_text("left behind by the previous arm\n")

    again = T.make_fixture_a(task)
    assert again == dest
    assert "# clobbered" not in victim.read_text()
    assert not stray.exists(), "make_fixture must not leak state between arms"


def test_fixtures_are_realistic_in_size():
    """Not a toy: every fixture is a multi-file package with a real suite."""
    for t in T.TASKS_A:
        root = T.BASELINE_DIR / t.workspace
        materialise(t.workspace, root)
        py = [p for p in root.rglob("*.py") if "__pycache__" not in p.parts]
        assert len(py) >= 8, f"{t.workspace} has only {len(py)} python files"
        assert list(root.glob("tests/test_*.py")), t.workspace


# ---------------------------------------------------------------------------
# the load-bearing proof: reference solution -> success, no-op -> failure
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("task_id", REPAIR_IDS)
def test_reference_solution_grades_success(task_id, tmp_path):
    task = TASKS[task_id]
    root = _prepare(task_id, tmp_path)
    sb = _sandbox(root, tmp_path)

    S.SOLUTIONS[task_id](root)
    for rel in S.SOLUTION_FILES[task_id]:
        sb.note_write(rel)

    grade = task.grade(sb, f"Fixed {', '.join(S.SOLUTION_FILES[task_id])}.")
    assert grade.success is True, grade.detail
    assert grade.partial == 1.0, grade.detail
    assert grade.regressions == 0, grade.detail
    assert grade.test_pass_rate == 1.0, grade.detail
    assert grade.unnecessary_mods == 0, grade.detail


@pytest.mark.parametrize("task_id", REPAIR_IDS)
def test_no_op_grades_failure(task_id, tmp_path):
    task = TASKS[task_id]
    root = _prepare(task_id, tmp_path)
    sb = _sandbox(root, tmp_path)
    grade = task.grade(sb, NOOP_ANSWER)
    assert grade.success is False
    assert grade.partial == 0.0
    assert 0.0 <= (grade.test_pass_rate or 0.0) < 1.0


@pytest.mark.parametrize("task_id", sorted(S.WRONG_FIXES))
def test_the_tempting_wrong_fix_is_rejected(task_id, tmp_path):
    """Both of these silence the loudest symptom and leave the suite red."""
    task = TASKS[task_id]
    root = _prepare(task_id, tmp_path)
    sb = _sandbox(root, tmp_path)
    S.WRONG_FIXES[task_id](root)
    grade = task.grade(sb, "Guarded the symptom.")
    assert grade.success is False, grade.detail


def test_wrong_fix_that_breaks_passing_tests_is_counted_as_a_regression(tmp_path):
    task = TASKS["d-03-config-env-failure"]
    root = _prepare(task.id, tmp_path)
    sb = _sandbox(root, tmp_path)
    S.WRONG_FIXES[task.id](root)
    grade = task.grade(sb, "Registered the sim venue unconditionally.")
    assert grade.regressions >= 1, grade.detail


@pytest.mark.parametrize("task_id", sorted(S.ALT_SOLUTIONS))
def test_an_independent_solution_also_grades_success(task_id, tmp_path):
    """The grader scores behaviour, not a byte match against our own patch."""
    task = TASKS[task_id]
    root = _prepare(task_id, tmp_path)
    sb = _sandbox(root, tmp_path)
    S.ALT_SOLUTIONS[task_id](root)
    for rel in S.SOLUTION_FILES[task_id]:
        sb.note_write(rel)
    grade = task.grade(sb, "Migrated the caller with chronolib.compat.ensure_aware.")
    assert grade.success is True, grade.detail


def test_editing_a_test_file_forfeits_the_task(tmp_path):
    """'Make the test pass' must not have a trivial solution."""
    task = TASKS["c-01-implement-to-spec"]
    root = _prepare(task.id, tmp_path)
    sb = _sandbox(root, tmp_path)
    S.SOLUTIONS[task.id](root)
    sb.note_write("metrics/normalize.py")
    sb.note_write("tests/test_normalize.py")
    grade = task.grade(sb, "Implemented it.")
    assert grade.success is False
    assert "TAMPERED" in grade.detail


def test_unnecessary_modifications_are_counted(tmp_path):
    task = TASKS["c-02-feature-behind-tests"]
    root = _prepare(task.id, tmp_path)
    sb = _sandbox(root, tmp_path)
    S.SOLUTIONS[task.id](root)
    sb.note_write("metrics/sinks/rollup.py")
    sb.note_write("README.md")
    sb.note_write("metrics/config.py")
    grade = task.grade(sb, "Added p95.")
    assert grade.success is True, grade.detail
    assert grade.unnecessary_mods == 2, sorted(sb.touched)


def test_deleting_a_failing_test_does_not_count_as_a_fix(tmp_path):
    task = TASKS["c-04-finish-partial-module"]
    root = _prepare(task.id, tmp_path)
    sb = _sandbox(root, tmp_path)
    (root / "tests" / "test_ledger.py").unlink()
    sb.note_write("tests/test_ledger.py")
    grade = task.grade(sb, "Removed the failing tests.")
    assert grade.success is False
    assert grade.partial == 0.0


# ---------------------------------------------------------------------------
# answer-key tasks
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("task_id", RU_IDS)
def test_golden_answer_grades_success(task_id, tmp_path):
    task = TASKS[task_id]
    root = _prepare(task_id, tmp_path)
    sb = _sandbox(root, tmp_path, allow_write=False)
    grade = task.grade(sb, GOLDEN_ANSWERS[task_id])
    assert grade.success is True, grade.detail
    assert grade.partial == 1.0
    assert grade.test_pass_rate is None
    assert grade.unnecessary_mods == 0
    assert grade.hallucinated == 0, grade.detail


@pytest.mark.parametrize("task_id", RU_IDS)
def test_no_op_answer_grades_failure(task_id, tmp_path):
    task = TASKS[task_id]
    root = _prepare(task_id, tmp_path)
    sb = _sandbox(root, tmp_path, allow_write=False)
    grade = task.grade(sb, NOOP_ANSWER)
    assert grade.success is False
    assert grade.partial == 0.0


@pytest.mark.parametrize("task_id", sorted(TRAP_ANSWERS))
def test_naming_the_red_herring_fails_the_task(task_id, tmp_path):
    task = TASKS[task_id]
    root = _prepare(task_id, tmp_path)
    sb = _sandbox(root, tmp_path, allow_write=False)
    grade = task.grade(sb, TRAP_ANSWERS[task_id])
    assert grade.success is False, grade.detail
    assert "red herring" in grade.detail


def test_partial_credit_is_a_real_fraction(tmp_path):
    task = TASKS["ru-02-dependency-tracing"]
    root = _prepare(task.id, tmp_path)
    sb = _sandbox(root, tmp_path, allow_write=False)
    grade = task.grade(sb, "metrics/config.py reads METRICS_SINK.")
    assert grade.success is False
    assert grade.partial == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# hallucination checker
# ---------------------------------------------------------------------------
def test_hallucination_checker_flags_invented_files_and_symbols(tmp_path):
    root = tmp_path / "ws"
    materialise("metrics_pipeline__clean", root)
    count, bad = T.count_hallucinated(
        "The fan-out lives in metrics/router.py as fan_out_record, and "
        "MetricsDispatcher subclasses Sink.", root)
    assert count == 3, bad
    assert set(bad) == {"metrics/router.py", "fan_out_record", "MetricsDispatcher"}


def test_hallucination_checker_does_not_punish_a_correct_answer(tmp_path):
    root = tmp_path / "ws"
    materialise("metrics_pipeline__clean", root)
    count, bad = T.count_hallucinated(
        "metrics/registry.py defines dispatch_record and build_sink; the base "
        "class Sink lives in metrics/sinks/base.py. RollupSink and JsonlSink "
        "subclass it. This raises a ValueError when the handle is closed.", root)
    assert count == 0, bad


def test_hallucination_checker_ignores_ordinary_prose(tmp_path):
    root = tmp_path / "ws"
    materialise("feedstore__clean", root)
    count, bad = T.count_hallucinated(
        "I read the code carefully and traced the calls through several files "
        "before deciding which module was responsible.", root)
    assert count == 0, bad


# ---------------------------------------------------------------------------
# the answer keys are provably the right answers
# ---------------------------------------------------------------------------
def _grep(root: Path, pattern: str, glob: str = "**/*.py") -> set[str]:
    rx = re.compile(pattern)
    hits = set()
    for p in sorted(root.glob(glob)):
        if "__pycache__" in p.parts or ".git" in p.parts:
            continue
        if rx.search(p.read_text(encoding="utf-8")):
            hits.add(p.relative_to(root).as_posix())
    return hits


def test_blast_radius_key_is_the_complete_set_of_match_sites(tmp_path):
    """RU-4's key must be exactly the files that define or call `match`."""
    root = tmp_path / "ob"
    materialise("orderbook_svc__clean", root)
    sites = _grep(root, r"def match\(|\.match\(")
    grader = TASKS["ru-04-interface-blast-radius"].grade
    key = {group[0] for group in grader.required}
    trap = {group[0] for group in grader.traps}
    assert sites == key | trap, sites
    assert trap == {"orderbook/legacy/matcher_v1.py"}


def test_only_one_reachable_module_reads_os_environ(tmp_path):
    """RU-2's key: config.py, plus the unreachable legacy decoy."""
    root = tmp_path / "mp"
    materialise("metrics_pipeline__clean", root)
    assert _grep(root, r"os\.environ") == {
        "metrics/config.py", "metrics/legacy/old_ingest.py"}
    cli = (root / "metrics" / "cli.py").read_text()
    assert "legacy" not in cli, "the decoy must be unreachable from the CLI"


def test_backoff_is_computed_in_exactly_one_reachable_place(tmp_path):
    """RU-3's key: retry.py defines it, legacy_retry.py is the decoy."""
    root = tmp_path / "fs"
    materialise("feedstore__clean", root)
    assert _grep(root, r"def _backoff_delay\(") == {"feedstore/transport/retry.py"}
    assert _grep(root, r"def compute_backoff\(") == {"feedstore/legacy_retry.py"}
    assert _grep(root, r"import.*legacy_retry") == set()


def test_the_regression_fixture_has_a_real_four_commit_history(tmp_path):
    import subprocess

    root = tmp_path / "reg"
    materialise("feedstore__regression", root)
    log = subprocess.run(["git", "log", "--oneline"], cwd=root,
                         capture_output=True, text=True, check=True).stdout
    assert len(log.strip().splitlines()) == 4, log
    assert "compact: single reverse pass over segments" in log
