"""Regression guards for the safe, non-GPU run-boundary repairs.

These checks distinguish a retired or unbuildable arm from a runnable one.  The
historical records remain available to reports, but a new ``--arms every`` run
must never spend a cell discovering either condition.
"""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_every_selection_contains_only_runnable_nonretired_arms():
    from farm.bench import runner

    selected = runner.every_arms()
    assert "Q-SWEEP" not in selected
    assert "base-iquest" not in selected
    assert "19" not in selected and "20" not in selected and "19-TDR" not in selected
    assert selected
    for arm in selected:
        assert runner.resolve_recipe(arm) is not None


def test_offloaded_measurement_never_makes_an_unservable_model_admissible():
    from farm import config

    assert config.MODELS["moe-30b-a3b"].footprint_mib() > config.GPU_TOTAL_MIB


def test_escalation_writes_the_row_contract_fields():
    source = (ROOT / "farm" / "recipes" / "escalation.py").read_text(encoding="utf-8")

    assert 'ctx.note("escalations", 1)' in source
    assert 'ctx.note("cloud_used", True)' in source


def test_test_pass_rate_is_not_described_as_a_headline_quality_metric():
    for path in (ROOT / "farm" / "tools.py", ROOT / "farm" / "bench" / "tasks_a.py"):
        assert "headline quality metric" not in path.read_text(encoding="utf-8")


def test_iquest_retirement_is_explicit_and_excludes_future_runs():
    spec = (ROOT / "SPEC.md").read_text(encoding="utf-8")
    assert "RETIRED: base-iquest" in spec


def test_car_reporting_distinguishes_wired_code_from_pre_fix_rows():
    report = (ROOT / "farm" / "bench" / "report.py").read_text(encoding="utf-8")
    status = (ROOT / "scripts" / "render_status.py").read_text(encoding="utf-8")
    findings = (ROOT / "FINDINGS.md").read_text(encoding="utf-8")

    assert "current harness writes `cloud_used`" in report
    assert "no post-fix row" in status
    assert "now writes `cloud_used`" in findings
