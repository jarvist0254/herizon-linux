"""Tests for the tournament executor and the Pareto report.

Everything here runs on SYNTHETIC rows: no GPU, no models, no network.  That is
deliberate -- the parts of this harness that can silently corrupt a whole
tournament (resume, the offload detector, the integrals, non-dominated sorting,
the n<3 label) are pure functions, and a test that needs a GPU is a test nobody
runs before the 18,000-cell grid starts.

Hand-computed expectations are written out longhand in the docstrings so a
future reader can check the arithmetic without re-deriving it.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from farm.bench import report as rep                      # noqa: E402
from farm.bench import runner as run                      # noqa: E402
from farm.telemetry import Trace, integrals, trapezoid     # noqa: E402


# ==========================================================================
# helpers
# ==========================================================================
def make_row(**kw) -> dict:
    """A complete, plausible `done` row.  Overridable field by field."""
    base = {
        "schema_version": run.SCHEMA_VERSION,
        "cell_id": "1|t01|r1|c4096|dirty",
        "config_hash": "deadbeef",
        "arm": "1", "arm_class": "C1", "sparse": False, "tdr": False,
        "task": "t01", "domain": "coding", "repeat": 1,
        "num_ctx": 4096, "vram_state": "dirty",
        "free_vram_at_admission": 8611, "residency_mode": "single",
        "models": ["coder-14b"], "ts": "2026-08-27T00:00:00Z",
        "harness_git_sha_or_hash": "sha256:abc",
        "status": run.ST_DONE, "reason": None,
        "success": True, "partial": 1.0, "test_pass_rate": 1.0,
        "regressions": 0, "hallucinated": 0, "invalid_tool_calls": 0,
        "coerced_tool_calls": 0, "unnecessary_mods": 0, "grade_detail": "ok",
        "vram_peak_mib": 10240, "vram_mean_mib": 9000, "vram_seconds": 100.0,
        "vram_gb_seconds": 0.1, "gpu_seconds_active": 60.0,
        "cpu_mean_pct": 10.0, "cpu_peak_pct": 40.0, "ram_mib": 800.0,
        "gpu_util_mean": 55.0, "power_wh": 1.0, "power_supported": True,
        "wall_s": 100.0, "ttft_ms": 300.0, "gen_tok_s": 30.0,
        "input_tokens": 4000, "output_tokens": 1000, "model_invocations": 1,
        "swap_s": 0.0,
        "ctx_requested": 4096, "ctx_effective": 4096,
        "ctx_outcome": run.OK, "ctx_rule": "no_rule_fired",
        "baseline_gen_tok_s": None, "baseline_vram_peak_mib": None,
        "cloud_used": False, "escalations": 0, "trace": None,
    }
    base.update(kw)
    return base


def write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return path


# ==========================================================================
# 1. resume
# ==========================================================================
def test_resume_skips_completed_cells_and_runs_only_the_gaps(tmp_path):
    """Write a partial tournament; assert the runner attempts exactly the gaps."""
    out = tmp_path / "tournament.jsonl"
    r = run.Runner(out=out, repeats=2, contexts=[4096, 8192], vram_states=["dirty"],
                   harness="H1", executor=lambda c, t: {"ok": True},
                   task_timeout=lambda t: 10, domain_of=lambda t: "coding")
    plan = r.plan(["25"], ["t01", "t02"])
    assert len(plan) == 1 * 2 * 2 * 2      # arms x tasks x repeats x contexts

    already = plan[0], plan[3]
    write_jsonl(out, [make_row(cell_id=c.cell_id, config_hash=r.hash_for(c),
                               arm=c.arm, task=c.task, repeat=c.repeat,
                               num_ctx=c.num_ctx, vram_state=c.vram_state)
                      for c in already])

    pending = r.pending(plan)
    assert {c.cell_id for c in pending} == {c.cell_id for c in plan} - {c.cell_id for c in already}
    assert len(pending) == 6

    ran: list[str] = []

    def exec_(cell, timeout):
        ran.append(cell.cell_id)
        return {"ok": True, "wall_s": 1.0, "telemetry": {}, "grade": {"success": True}}

    r.executor = exec_
    stats = r.run(["25"], ["t01", "t02"], progress=lambda *_: None)
    assert stats["attempted"] == 6
    assert ran == [c.cell_id for c in pending]
    # and the file grew rather than being rewritten
    assert len(list(run.ResultStore(out).rows())) == 8


def test_resume_treats_a_different_config_hash_as_not_done(tmp_path):
    """A row from another harness build is stale, not complete."""
    out = tmp_path / "t.jsonl"
    r = run.Runner(out=out, repeats=1, contexts=[4096], vram_states=["dirty"],
                   harness="H2", executor=lambda c, t: {"ok": True},
                   task_timeout=lambda t: 5, domain_of=lambda t: "coding")
    plan = r.plan(["25"], ["t01"])
    write_jsonl(out, [make_row(cell_id=plan[0].cell_id, config_hash="STALE")])
    assert [c.cell_id for c in r.pending(plan)] == [plan[0].cell_id]


def test_truncated_last_line_does_not_break_resume(tmp_path):
    out = tmp_path / "t.jsonl"
    r = run.Runner(out=out, repeats=1, contexts=[4096], vram_states=["dirty"], harness="H3",
                   task_timeout=lambda t: 5, domain_of=lambda t: "coding")
    plan = r.plan(["25"], ["t01"])
    out.write_text(json.dumps(make_row(cell_id=plan[0].cell_id,
                                       config_hash=r.hash_for(plan[0]))) + "\n{\"cell_id\": ")
    assert r.pending(plan) == []


# ==========================================================================
# 2. context-sweep classification
# ==========================================================================
def test_offload_silent_fires_on_flat_vram_with_halved_tok_s():
    """The dangerous case: tok/s halves, VRAM does not move -> layers went to RAM."""
    outcome, rule = run.classify_context(
        requested_ctx=16384, effective_ctx=16384,
        gen_tok_s=15.0, vram_peak_mib=10250,
        baseline_gen_tok_s=30.0, baseline_vram_peak_mib=10240)
    assert outcome == run.OFFLOAD_SILENT
    assert "flat_vram" in rule and "2.00x" in rule


def test_offload_silent_does_not_fire_when_vram_actually_grew():
    """Same tok/s drop, but VRAM climbed 3 GiB -> that is a bigger KV cache, not offload."""
    outcome, rule = run.classify_context(
        requested_ctx=16384, effective_ctx=16384,
        gen_tok_s=15.0, vram_peak_mib=13300,
        baseline_gen_tok_s=30.0, baseline_vram_peak_mib=10240)
    assert outcome == run.OK
    assert rule == "no_rule_fired"


def test_offload_silent_does_not_fire_below_the_2x_threshold():
    """1.9x is a slowdown, not the documented signature. The rule is >=2x."""
    outcome, _ = run.classify_context(
        requested_ctx=16384, effective_ctx=16384,
        gen_tok_s=30.0 / 1.9, vram_peak_mib=10240,
        baseline_gen_tok_s=30.0, baseline_vram_peak_mib=10240)
    assert outcome == run.OK


def test_flat_tolerance_scales_with_arm_size():
    """256 MiB is noise on a 10 GiB arm (5% = 512 MiB) and a real move on a 500 MiB one."""
    big, _ = run.classify_context(requested_ctx=8192, effective_ctx=8192, gen_tok_s=10.0,
                                  vram_peak_mib=10240 + 400, baseline_gen_tok_s=30.0,
                                  baseline_vram_peak_mib=10240)
    assert big == run.OFFLOAD_SILENT           # 400 MiB < 5% of 10240
    small, _ = run.classify_context(requested_ctx=8192, effective_ctx=8192, gen_tok_s=10.0,
                                    vram_peak_mib=500 + 400, baseline_gen_tok_s=30.0,
                                    baseline_vram_peak_mib=500)
    assert small == run.OK                     # 400 MiB > max(256, 25)


def test_ctx_truncated_when_server_shrinks_num_ctx():
    outcome, rule = run.classify_context(
        requested_ctx=32768, effective_ctx=8192, gen_tok_s=25.0, vram_peak_mib=6000,
        baseline_gen_tok_s=30.0, baseline_vram_peak_mib=6000)
    assert outcome == run.CTX_TRUNCATED
    assert rule == "effective_num_ctx_below_requested"


def test_ctx_truncated_beats_the_offload_heuristic():
    """A truncated run is slow for a reason that is not offload; misreading it as
    OFFLOAD_SILENT would disqualify an arm for the wrong fault."""
    outcome, _ = run.classify_context(
        requested_ctx=32768, effective_ctx=4096, gen_tok_s=5.0, vram_peak_mib=6000,
        baseline_gen_tok_s=30.0, baseline_vram_peak_mib=6000)
    assert outcome == run.CTX_TRUNCATED


@pytest.mark.parametrize("err", [
    "CUDA error: out of memory",
    "failed to allocate 2048 MiB on device 0",
    "ggml_backend_cuda_buffer_type_alloc_buffer: cudaMalloc failed",
])
def test_oom_hard_from_error_signature(err):
    outcome, rule = run.classify_context(requested_ctx=32768, effective_ctx=None,
                                         gen_tok_s=None, vram_peak_mib=None, error=err)
    assert outcome == run.OOM_HARD
    assert rule == "oom_error_signature"


def test_ok_when_nothing_fires():
    assert run.classify_context(requested_ctx=4096, effective_ctx=4096, gen_tok_s=30.0,
                                vram_peak_mib=10240)[0] == run.OK


def test_every_row_carries_a_classification(tmp_path):
    """Mandatory on every cell, including failures -- SPEC 3.1 is not optional."""
    out = tmp_path / "t.jsonl"
    r = run.Runner(out=out, repeats=1, contexts=[4096], vram_states=["dirty"], harness="H",
                   executor=lambda c, t: {"ok": False, "error": "boom"},
                   task_timeout=lambda t: 1, domain_of=lambda t: "coding")
    r.run(["25"], ["t01"], progress=lambda *_: None)
    rows = list(run.ResultStore(out).rows())
    assert all(x["ctx_outcome"] is not None and x["ctx_rule"] for x in rows)


# ==========================================================================
# 3. failures are rows, never absences
# ==========================================================================
def test_killed_cell_writes_a_row_with_a_reason(tmp_path):
    out = tmp_path / "t.jsonl"
    r = run.Runner(out=out, repeats=1, contexts=[4096], vram_states=["dirty"], harness="H",
                   executor=lambda c, t: {"ok": False, "killed": True, "error": "hard kill: 660s"},
                   task_timeout=lambda t: 1, domain_of=lambda t: "coding")
    r.run(["25"], ["t01"], progress=lambda *_: None)
    row = list(run.ResultStore(out).rows())[0]
    assert row["status"] == run.ST_KILLED
    assert "hard kill" in row["reason"]
    assert row["success"] is False


def test_executor_exception_becomes_an_error_row_not_a_crash(tmp_path):
    out = tmp_path / "t.jsonl"

    def boom(cell, timeout):
        raise RuntimeError("recipe exploded")

    r = run.Runner(out=out, repeats=1, contexts=[4096], vram_states=["dirty"], harness="H",
                   executor=boom, task_timeout=lambda t: 1, domain_of=lambda t: "coding")
    stats = r.run(["25"], ["t01"], progress=lambda *_: None)
    assert stats["error"] == 1
    assert "recipe exploded" in list(run.ResultStore(out).rows())[0]["reason"]


def test_successful_context_overflow_is_not_retried(tmp_path):
    """A clipped success records a context requirement; it is not a retry cost."""
    out = tmp_path / "t.jsonl"
    calls = []

    def exec_(cell, timeout):
        calls.append(cell.num_ctx)
        return {"ok": True, "wall_s": 1.0, "telemetry": {},
                "grade": {"success": True}, "ctx_effective": cell.num_ctx,
                "ctx_consumed": cell.num_ctx, "gen_tok_s": 30.0}

    r = run.Runner(out=out, repeats=1, contexts=[4096], vram_states=["dirty"],
                   harness="H", executor=exec_, retry_on_overflow=True,
                   task_timeout=lambda t: 1, domain_of=lambda t: "coding")
    r.run(["25"], ["t01"], progress=lambda *_: None)
    assert calls == [4096]
    assert len(list(run.ResultStore(out).rows())) == 1


def test_load_baselines_ignores_other_harnesses(tmp_path):
    out = tmp_path / "t.jsonl"
    cell = run.Cell("25", "t01", 1, 4096, "dirty")
    old = run.blank_row(cell, harness="OLD", cfg_hash="old", domain="coding")
    old.update({"status": run.ST_DONE, "ctx_outcome": run.OK,
                "gen_tok_s": 10.0, "vram_peak_mib": 4000})
    run.ResultStore(out).append(old)

    current = run.Runner(out=out, harness="NEW", settle_between=False)
    current.load_baselines()
    assert current._baselines == {}


def test_row_keeps_manifest_architecture_separate_from_planner_mode(tmp_path):
    out = tmp_path / "t.jsonl"
    r = run.Runner(out=out, harness="H", settle_between=False)
    cell = run.Cell("25", "t01", 1, 8192, "dirty")
    row = r.build_row(cell, {
        "ok": True, "telemetry": {}, "grade": {"success": True},
        "residency_mode": "concurrent", "planner_residency_mode": "sequential",
    })
    assert row["residency_mode"] == "single"
    assert row["planner_residency_mode"] == "sequential"


def test_empty_infrastructure_failure_is_not_a_completed_arm_result(tmp_path):
    out = tmp_path / "t.jsonl"
    r = run.Runner(out=out, harness="H", settle_between=False)
    row = r.build_row(run.Cell("25", "t01", 1, 8192, "dirty"), {
        "ok": True, "telemetry": {}, "grade": {"success": False},
        "infra_failure": True, "failure": "llama-server process has terminated",
        "model_invocations": 0, "output_tokens": 0,
    })
    assert row["status"] == run.ST_INFRA
    assert row["reason"] == "llama-server process has terminated"


def test_oom_kills_the_rest_of_the_ladder_but_still_writes_rows(tmp_path):
    """An unrun cell and a cell that cannot run are different facts (SPEC 9.5)."""
    out = tmp_path / "t.jsonl"

    def exec_(cell, timeout):
        if cell.num_ctx >= 16384:
            return {"ok": False, "error": "CUDA error: out of memory"}
        return {"ok": True, "wall_s": 1.0, "telemetry": {}, "grade": {"success": True},
                "ctx_effective": cell.num_ctx, "gen_tok_s": 30.0}

    r = run.Runner(out=out, repeats=1, contexts=[4096, 8192, 16384, 32768],
                   vram_states=["dirty"], harness="H", executor=exec_,
                   task_timeout=lambda t: 1, domain_of=lambda t: "coding")
    r.run(["25"], ["t01"], progress=lambda *_: None)
    rows = {x["num_ctx"]: x for x in run.ResultStore(out).rows()}
    assert len(rows) == 4                                  # nothing silently missing
    assert rows[16384]["ctx_outcome"] == run.OOM_HARD
    assert rows[32768]["status"] == run.ST_SKIPPED
    assert "ladder dead above 16384" in rows[32768]["reason"]


# ==========================================================================
# 4. integrals
# ==========================================================================
def test_trapezoid_hand_computed():
    """Ramp 0->10 over 2s then flat 10 for 2s.
    trapezoid = (0+10)/2*2 + (10+10)/2*2 = 10 + 20 = 30."""
    assert trapezoid([0.0, 2.0, 4.0], [0.0, 10.0, 10.0]) == pytest.approx(30.0)


def test_trapezoid_needs_two_points():
    assert trapezoid([1.0], [5.0]) == 0.0
    assert trapezoid([], []) == 0.0


def test_vram_seconds_integration_hand_computed():
    """Baseline 1000 MiB. Samples at t=0,1,2,3 of 1000, 5000, 5000, 3000 MiB.
    Attributable: 0, 4000, 4000, 2000.
    Integral = (0+4000)/2 + (4000+4000)/2 + (4000+2000)/2 = 2000 + 4000 + 3000 = 9000 MiB*s.
    In GiB*s: 9000 / 1024 = 8.7891."""
    tr = Trace(t=[0.0, 1.0, 2.0, 3.0],
               vram_used=[1000, 5000, 5000, 3000],
               gpu_util=[0, 90, 90, 3],
               power_w=[100.0, 100.0, 100.0, 100.0])
    got = integrals(tr, baseline_vram=1000)
    assert got["vram_seconds"] == pytest.approx(9000.0)
    assert got["vram_gb_seconds"] == pytest.approx(9000.0 / 1024.0, abs=1e-4)


def test_gpu_seconds_active_counts_only_busy_intervals():
    """util>5% on t=1 and t=2 -> intervals [0,1], [1,2], [2,3] all touch a busy
    sample, so 3.0s.  The last interval counts because a sample at util 3 that
    follows one at 90 still spans real work ending somewhere inside it."""
    tr = Trace(t=[0.0, 1.0, 2.0, 3.0], vram_used=[0, 0, 0, 0],
               gpu_util=[0, 90, 90, 3], power_w=[None, None, None, None])
    assert integrals(tr)["gpu_seconds_active"] == pytest.approx(3.0)

    idle = Trace(t=[0.0, 1.0, 2.0], vram_used=[0, 0, 0], gpu_util=[0, 1, 2],
                 power_w=[None, None, None])
    assert integrals(idle)["gpu_seconds_active"] == pytest.approx(0.0)


def test_power_wh_hand_computed():
    """Constant 360 W for 10 s = 3600 J = 1 Wh.  360*10/3600 = 1.0."""
    tr = Trace(t=[0.0, 5.0, 10.0], vram_used=[0, 0, 0], gpu_util=[50, 50, 50],
               power_w=[360.0, 360.0, 360.0])
    got = integrals(tr)
    assert got["power_wh"] == pytest.approx(1.0)
    assert got["power_supported"] is True


def test_power_wh_is_null_not_estimated_when_unsupported():
    tr = Trace(t=[0.0, 1.0], vram_used=[0, 0], gpu_util=[50, 50], power_w=[None, None])
    got = integrals(tr)
    assert got["power_wh"] is None
    assert got["power_supported"] is False


def test_power_wh_is_null_when_only_some_samples_report():
    """A partial series would integrate to a too-small Wh and inflate S/Wh."""
    tr = Trace(t=[0.0, 1.0, 2.0], vram_used=[0, 0, 0], gpu_util=[50, 50, 50],
               power_w=[300.0, None, 300.0])
    assert integrals(tr)["power_wh"] is None


# ==========================================================================
# 5. Pareto
# ==========================================================================
def test_dominates_hand_built():
    #             quality+  wall-  vram-  cpu-  CAR+
    a = [0.9, 100.0, 5000.0, 10.0, 0.9]
    b = [0.8, 120.0, 6000.0, 20.0, 0.8]        # worse everywhere
    c = [0.9, 100.0, 5000.0, 10.0, 0.9]        # identical -> neither dominates
    d = [0.95, 400.0, 5000.0, 10.0, 0.9]       # better quality, much slower
    assert rep.dominates(a, b)
    assert not rep.dominates(b, a)
    assert not rep.dominates(a, c) and not rep.dominates(c, a)
    assert not rep.dominates(a, d) and not rep.dominates(d, a)


def test_pareto_front_hand_built_set():
    """Known answer:
      FAST   best on wall + cpu
      TINY   best on vram
      SMART  best on quality + CAR
      MID    beaten on every axis by FAST -> dominated by FAST only
      AWFUL  beaten by everything, MID included -> dominated by all four
    """
    pts = {
        "3":  [0.80, 50.0, 6000.0, 10.0, 0.80],    # FAST
        "5":  [0.70, 60.0, 3000.0, 15.0, 0.70],    # TINY
        "1":  [0.95, 300.0, 9000.0, 20.0, 0.95],   # SMART
        "4":  [0.75, 80.0, 6500.0, 12.0, 0.75],    # MID  (FAST beats it everywhere)
        "13": [0.40, 400.0, 9500.0, 60.0, 0.40],   # AWFUL
    }
    front, dominated = rep.pareto_front(pts)
    assert set(front) == {"3", "5", "1"}
    assert dominated["4"] == ["3"]
    assert set(dominated["13"]) == {"3", "5", "1", "4"}
    assert "4" not in front and "13" not in front


def test_pareto_front_singleton_and_ties():
    assert rep.pareto_front({"1": [1.0, 1.0, 1.0, 1.0, 1.0]})[0] == ["1"]
    front, dom = rep.pareto_front({"1": [1.0, 1.0, 1.0, 1.0, 1.0],
                                   "2": [1.0, 1.0, 1.0, 1.0, 1.0]})
    assert set(front) == {"1", "2"} and dom == {}


def test_objective_vector_none_when_an_axis_is_missing():
    g = rep.Group("1", [make_row(cpu_mean_pct=None)])
    assert rep.objective_vector(g.summary()) is None


# ==========================================================================
# 6. the six derived ratios, hand computed
# ==========================================================================
def test_all_six_derived_ratios_against_hand_computed_values():
    """Three cells, two successes.
      wall_s          = 100 + 200 + 100 = 400          -> S/s   = 2/400   = 0.005
      mean vram_peak  = (10240+5120+5120)/3 = 6826.667 -> S/GB  = 2/(6826.667/1024) = 0.30
      output_tokens   = 1000 + 500 + 500 = 2000        -> S/kTok= 2/2      = 1.0
      gpu_sec_active  = 60 + 120 + 60 = 240            -> S/GPU-min = 2/(240/60) = 0.5
      power_wh        = 1 + 2 + 1 = 4                  -> S/Wh  = 2/4      = 0.5
      local successes = 2 of 3 cells                   -> CAR   = 0.6667
    """
    rows = [
        make_row(success=True,  wall_s=100.0, vram_peak_mib=10240, output_tokens=1000,
                 gpu_seconds_active=60.0,  power_wh=1.0),
        make_row(success=False, wall_s=200.0, vram_peak_mib=5120,  output_tokens=500,
                 gpu_seconds_active=120.0, power_wh=2.0),
        make_row(success=True,  wall_s=100.0, vram_peak_mib=5120,  output_tokens=500,
                 gpu_seconds_active=60.0,  power_wh=1.0),
    ]
    r = rep.Group("1", rows).ratios()
    assert r["S/s"] == pytest.approx(0.005)
    assert r["S/GB"] == pytest.approx(2 / (6826.6667 / 1024), rel=1e-4)
    assert r["S/GB"] == pytest.approx(0.3, rel=1e-3)
    assert r["S/kTok"] == pytest.approx(1.0)
    assert r["S/GPU-min"] == pytest.approx(0.5)
    assert r["S/Wh"] == pytest.approx(0.5)
    assert r["CAR"] == pytest.approx(2 / 3)


def test_ratio_names_are_exactly_the_spec_names():
    assert rep.RATIO_NAMES == ("S/s", "S/GB", "S/kTok", "S/GPU-min", "S/Wh", "CAR")
    assert set(rep.Group("1", [make_row()]).ratios()) == set(rep.RATIO_NAMES)


def test_car_excludes_cells_that_escalated_to_cloud():
    rows = [make_row(success=True, cloud_used=False),
            make_row(success=True, cloud_used=True),      # solved, but not locally
            make_row(success=False, cloud_used=False)]
    assert rep.Group("24", rows).ratios()["CAR"] == pytest.approx(1 / 3)


def test_s_per_wh_is_null_when_any_cell_lacks_power():
    """A partial denominator would flatter whichever arm ran while power was down."""
    rows = [make_row(power_wh=1.0), make_row(power_wh=None)]
    assert rep.Group("1", rows).ratios()["S/Wh"] is None


def test_only_completed_cells_feed_the_ratios():
    rows = [make_row(success=True), make_row(status=run.ST_KILLED, success=False, wall_s=None)]
    g = rep.Group("1", rows)
    assert g.n == 1 and g.n_attempted == 2
    assert g.ratios()["S/s"] == pytest.approx(1 / 100.0)


# ==========================================================================
# 7. statistical honesty, enforced by code
# ==========================================================================
@pytest.mark.parametrize("n,expected", [(1, True), (2, True), (3, False), (5, False)])
def test_provisional_label_is_automatic_at_n_below_3(n, expected):
    g = rep.Group("1", [make_row() for _ in range(n)])
    assert g.provisional is expected
    assert g.summary()["provisional"] is expected


def test_provisional_label_reaches_the_markdown(tmp_path):
    rows = [make_row(arm="1"), make_row(arm="5"), make_row(arm="5"), make_row(arm="5")]
    md, payload = rep.build_report(rows)
    assert "PROVISIONAL" in md
    assert payload["arms"]["1"]["provisional"] is True
    assert payload["arms"]["5"]["provisional"] is False


def test_every_headline_value_carries_a_spread():
    """A mean with no spread on n=3 is not acceptable output."""
    rows = [make_row(wall_s=90.0), make_row(wall_s=100.0), make_row(wall_s=110.0)]
    s = rep.Group("1", rows).summary()["wall_s"]
    assert s["mean"] == pytest.approx(100.0)
    assert (s["min"], s["max"]) == (90.0, 110.0)
    assert s["stdev"] == pytest.approx(10.0)
    text = rep.fmt_spread(s, prec=1)
    assert "90.0" in text and "110.0" in text and "sd" in text


def test_spread_counts_nulls_instead_of_zeroing_them():
    s = rep.spread([1.0, None, 3.0])
    assert s["n"] == 2 and s["n_null"] == 1 and s["mean"] == pytest.approx(2.0)


# ==========================================================================
# 8. CPU_TAX
# ==========================================================================
def test_cpu_tax_flags_above_35_percent_and_not_at_or_below():
    assert rep.Group("17", [make_row(cpu_mean_pct=35.1)]).cpu_tax is True
    assert rep.Group("17", [make_row(cpu_mean_pct=35.0)]).cpu_tax is False
    assert rep.Group("17", [make_row(cpu_mean_pct=None)]).cpu_tax is False


def test_cpu_tax_arm_is_excluded_from_the_daemon_front_even_when_it_dominates():
    """Arm 17 is better on every Pareto axis, so it holds the open front -- and is
    still barred from the daemon front by the CPU tax (SPEC 1 / 10.1)."""
    rows = []
    for _ in range(3):
        rows.append(make_row(arm="17", arm_class="C8", success=True, cpu_mean_pct=70.0,
                             wall_s=10.0, vram_peak_mib=3000, power_wh=1.0))
        rows.append(make_row(arm="23", arm_class="C10", success=True, cpu_mean_pct=8.0,
                             wall_s=100.0, vram_peak_mib=6000, power_wh=1.0))
    md, payload = rep.build_report(rows)
    assert "17" in payload["cpu_tax_arms"]
    assert "17" in payload["front"]
    assert "17" not in payload["daemon_front"]
    assert "23" in payload["daemon_front"]
    assert "CPU_TAX" in md


# ==========================================================================
# 9. sparse firewall / report structure
# ==========================================================================
def test_sparse_arms_are_never_averaged_into_the_dense_leaderboard():
    rows = [make_row(arm="19", arm_class="C11", sparse=True, success=True) for _ in range(3)]
    rows += [make_row(arm="1", success=False) for _ in range(3)]
    md, payload = rep.build_report(rows)
    assert "19" in payload["sparse_arms"] and "19" not in payload["arms"]
    assert "19" not in payload["front"]
    assert payload["arms"]["1"]["success_rate"] == 0.0     # not lifted by the sparse arm
    assert "Sparse arms" in md


def test_report_names_dominated_arms_and_the_axis_winners(tmp_path):
    rows = []
    for _ in range(3):
        rows.append(make_row(arm="3", success=True, wall_s=50.0, vram_peak_mib=6000,
                             cpu_mean_pct=10.0, output_tokens=1000, power_wh=1.0,
                             gpu_seconds_active=30.0))
        rows.append(make_row(arm="4", success=True, wall_s=80.0, vram_peak_mib=6500,
                             cpu_mean_pct=12.0, output_tokens=2000, power_wh=2.0,
                             gpu_seconds_active=60.0))
    md, payload = rep.build_report(rows)
    assert payload["dominated"]["4"] == ["3"]
    assert "Dominated arms, and by what" in md
    assert payload["axis_winners"]["speed"]["winner"] == "3"
    assert payload["axis_winners"]["token cost"]["winner"] == "3"
    assert "no arm is declared the winner" in md.lower()


def test_per_domain_success_matrix_has_a_denominator_in_every_cell():
    rows = [make_row(arm="1", domain="coding", success=True),
            make_row(arm="1", domain="coding", success=False),
            make_row(arm="1", domain="testing", success=True)]
    m = rep.domain_matrix(rows)
    assert m["1"]["coding"] == {"n": 2, "successes": 1, "rate": 0.5}
    assert m["1"]["testing"] == {"n": 1, "successes": 1, "rate": 1.0}
    md, payload = rep.build_report(rows)
    assert "50% (1/2)" in md
    assert payload["domain_matrix"]["1"]["coding"]["n"] == 2


def test_incomplete_cells_are_listed_not_dropped():
    rows = [make_row(), make_row(status=run.ST_KILLED, reason="hard kill: 660s")]
    md, payload = rep.build_report(rows)
    assert "hard kill: 660s" in md
    assert payload["completed"] == 1 and payload["rows"] == 2


def test_offload_silent_arms_are_called_out_as_disqualified():
    rows = [make_row(arm="19", sparse=True, ctx_outcome=run.OFFLOAD_SILENT)]
    md, payload = rep.build_report(rows)
    assert payload["offload_silent_arms"] == ["19"]
    assert "disqualified" in md


def test_write_report_emits_both_artifacts(tmp_path):
    src = write_jsonl(tmp_path / "tournament.jsonl", [make_row() for _ in range(3)])
    md, js = rep.write_report(src, tmp_path / "REPORT.md", tmp_path / "pareto.json")
    assert md.exists() and js.exists()
    payload = json.loads(js.read_text())
    assert payload["ratio_names"] == list(rep.RATIO_NAMES)
    assert payload["objectives"][0]["label"] == "quality"


def test_report_on_an_empty_file_does_not_crash(tmp_path):
    md, payload = rep.build_report([])
    assert "Tournament" in md and payload["rows"] == 0


# ==========================================================================
# 10. plan / schema / CLI
# ==========================================================================
def test_full_grid_cell_count_is_25x30x3x4x2():
    plan = run.build_plan(run.CORE_ARMS, [f"t{i:02d}" for i in range(30)],
                          3, run.CONTEXT_LADDER, run.VRAM_STATES)
    assert len(run.CORE_ARMS) == 25
    assert len(plan) == 25 * 30 * 3 * 4 * 2 == 18000
    assert len({c.cell_id for c in plan}) == 18000


def test_plan_orders_tdr_class_first_and_sparse_cloud_last():
    plan = run.build_plan(run.CORE_ARMS, ["t01"], 1, [4096], ["dirty"])
    order = [c.arm for c in plan]
    assert run.class_of(order[0]) == "C9"
    assert run.class_of(order[-1]) == "C11"
    assert order[-1] in run.SPARSE_ARMS or order[-1] == "24"


def test_contexts_are_ascending_and_contiguous_within_a_ladder():
    plan = run.build_plan(["25"], ["t01", "t02"], 2, [16384, 4096, 8192], ["dirty"])
    ladders: dict[tuple, list[int]] = {}
    for c in plan:
        ladders.setdefault((c.arm, c.task, c.repeat, c.vram_state), []).append(c.num_ctx)
    assert all(v == sorted(v) for v in ladders.values())
    assert all(v == [4096, 8192, 16384] for v in ladders.values())


def test_blank_row_carries_every_spec_6_field():
    row = run.blank_row(run.Cell("1", "t01", 1, 4096, "dirty"), harness="H", cfg_hash="X")
    quality = ["success", "partial", "test_pass_rate", "regressions", "hallucinated",
               "invalid_tool_calls", "coerced_tool_calls", "unnecessary_mods"]
    compute = ["vram_peak_mib", "vram_mean_mib", "vram_seconds", "cpu_mean_pct",
               "cpu_peak_pct", "ram_mib", "gpu_util_mean", "power_wh"]
    efficiency = ["wall_s", "ttft_ms", "gen_tok_s", "input_tokens", "output_tokens",
                  "model_invocations", "swap_s"]
    provenance = ["arm", "task", "repeat", "num_ctx", "vram_state", "free_vram_at_admission",
                  "residency_mode", "models", "ts", "harness_git_sha_or_hash"]
    for f in quality + compute + efficiency + provenance:
        assert f in row, f
    assert row["vram_state"] in run.VRAM_STATES


def test_arm_registry_matches_the_spec():
    assert len(run.CORE_ARMS) == 25
    assert run.SPARSE_ARMS >= {"19", "20"}
    assert run.class_of("25") == "C9"
    assert {a for a in run.ARMS if run.ARMS[a].tdr} == {"1-TDR", "5-TDR", "8-TDR",
                                                        "19-TDR", "23-TDR"}
    assert set(run.CLASS_ORDER) == set(rep.CLASS_TITLES)


def test_dry_run_cli_prints_the_plan_and_touches_nothing(tmp_path, capsys):
    out = tmp_path / "t.jsonl"
    rc = run.main(["--arms", "25,5", "--tasks", "t01,t02", "--repeats", "3",
                   "--contexts", "4096,8192", "--vram-state", "both",
                   "--out", str(out), "--dry-run"])
    text = capsys.readouterr().out
    assert rc == 0
    assert "TOTAL CELLS: 48" in text            # 2 arms x 2 tasks x 3 reps x 2 ctx x 2 states
    assert not out.exists()
    assert "estimated wall clock" in text


def test_dry_run_reports_resume_state(tmp_path, capsys):
    out = tmp_path / "t.jsonl"
    r = run.Runner(out=out, repeats=1, contexts=[4096], vram_states=["dirty"],
                   task_timeout=lambda t: 1, domain_of=lambda t: "coding")
    plan = r.plan(["25"], ["t01"])
    write_jsonl(out, [make_row(cell_id=plan[0].cell_id, config_hash=r.hash_for(plan[0]))])
    run.main(["--arms", "25", "--tasks", "t01", "--repeats", "1", "--contexts", "4096",
              "--vram-state", "dirty", "--out", str(out), "--dry-run"])
    assert "1 already on disk" in capsys.readouterr().out


def test_unknown_arm_is_rejected(capsys):
    assert run.main(["--arms", "99", "--tasks", "t01", "--dry-run"]) == 2


# ==========================================================================
# 11. task-suite aggregator
# ==========================================================================
def test_task_suite_validate_catches_a_missing_half():
    from farm.bench import tasks as tasksmod
    status = tasksmod.validate([], strict=False)
    assert status["ok"] is False
    assert any("expected 30" in p for p in status["problems"])
    with pytest.raises(tasksmod.TaskSuiteError):
        tasksmod.validate([], strict=True)


def test_task_suite_validate_catches_duplicate_ids_and_domain_skew():
    from farm.bench import tasks as tasksmod
    fake = [tasksmod.Task(id="x", domain="coding", prompt="p", workspace="w",
                          grade=lambda sb, a: None) for _ in range(30)]
    status = tasksmod.validate(fake, strict=False)
    assert status["duplicate_ids"] == ["x"]
    assert any("wrong task count per domain" in p for p in status["problems"])


def test_arm_vram_need_follows_the_runtime_admission_rule():
    """SPEC 242: peak VRAM is whatever `require_fit` would actually admit.

    Three derivations of this existed and two were wrong. A plain SUM called `22`
    ("load model per task") 20,236 MiB and therefore too large for the 16,303
    card. A topology-name heuristic fixed that arm and was still a proxy: the
    sequential fallback applies to ANY arm whose sum does not fit, whatever its
    topology is called. `peak_for_budget` is the rule the harness admits by.
    """
    import farm.config as config
    from farm.bench.runner import ARMS
    from farm.bench.report import peak_for_budget

    # `22` does not fit concurrently and must downgrade, not be refused.
    ms22 = list(getattr(ARMS["22"], "models", ()) or ())
    peak22, mode22 = peak_for_budget(ms22, config.GPU_TOTAL_MIB, ctx=16384)
    sizes22 = [config.MODELS[m].footprint_mib(16384) for m in ms22 if m in config.MODELS]
    assert mode22 == "sequential", "22 must fall back, not be refused"
    assert peak22 == max(sizes22) < sum(sizes22)
    assert peak22 <= config.GPU_TOTAL_MIB

    # The offloaded MoE is larger than the physical card. Its three historical
    # arms are retained for reporting but must be refused rather than timed out.
    refused = []
    for arm, spec in ARMS.items():
        keys = list(getattr(spec, "models", ()) or [])
        if not any(k in config.MODELS for k in keys):
            continue
        if peak_for_budget(keys, config.GPU_TOTAL_MIB, ctx=16384)[1] == "refused":
            refused.append(arm)
    assert refused == ["19", "20", "19-TDR"], f"unexpectedly unadmittable arms: {refused}"

    # ...and the rule is a rule, not a lookup: squeeze the budget and it refuses.
    assert peak_for_budget(ms22, 1024, ctx=16384)[1] == "refused"


def test_peak_for_budget_agrees_with_the_runtime_admission_gate():
    """SPEC 253: the mirror must be compared to the GATE, not to a copy of it.

    §242 replaced three derivations of the admission rule with one mirror
    (`peak_for_budget`) plus the gate (`require_fit`). The test written to hold
    them together computed the expected mode INLINE — a third copy of the rule —
    so `require_fit` was called by nothing, and a change to the gate would have
    left this green. Found by the §252 census run over `farm/`: stubbed 2x,
    called 0x.

    `plan_fits` reads free VRAM through `farm.telemetry.free_vram_mib`, so
    patching that one function makes the real gate deterministic, and this
    becomes an agreement test rather than a restatement.
    """
    import farm.config as config
    import farm.runtime as runtime
    import farm.telemetry as telemetry
    from farm.bench.report import peak_for_budget
    from farm.bench.runner import ARMS

    # each below VRAM_CEILING_MIB so `budget = min(free, ceiling)` is what we set
    for budget in (14_000, 9_000, 5_000, 1_500):
        _orig = telemetry.free_vram_mib
        _orig_loaded = runtime.loaded_models
        telemetry.free_vram_mib = lambda _b=budget: _b
        # Nothing resident: `plan_fits` credits already-loaded models back against
        # the need, so with the grid running the gate sees a smaller need than the
        # mirror ever can. Arm `21` at budget 14,000 read `concurrent` from the
        # gate and `sequential` from the mirror for exactly that reason. Agreement
        # is only defined on a clean card, and that is what this pins.
        runtime.loaded_models = lambda *a, **k: []
        try:
            for arm, spec in ARMS.items():
                keys = [k for k in (getattr(spec, "models", ()) or [])
                        if k in config.MODELS]
                if not keys:
                    continue
                try:
                    gate = runtime.require_fit(keys)["mode"]
                except runtime.VRAMError:
                    gate = "refused"
                mirror = peak_for_budget(keys, budget)[1]
                assert mirror == gate, (
                    f"{arm} at budget {budget}: mirror says {mirror}, "
                    f"the gate says {gate}")
        finally:
            telemetry.free_vram_mib = _orig
            runtime.loaded_models = _orig_loaded


def test_latest_build_is_newest_by_time_not_highest_by_hash():
    """SPEC 255: the function that decides WHICH ROWS every figure uses.

    Its docstring records the incident: `max(hash)` returns whichever hex sorts
    highest, which is unrelated to recency. On live data that picked
    `a4cbd679...` (108 rows, the OLDER build) over `6db311c2...` (the build
    actually running), so Phase 4's progress was computed over a set that
    EXCLUDED the run producing it. Three copies had to be found and fixed. The
    shared implementation exists to prevent a fourth — and had no test.
    """
    from farm.bench.report import latest_build

    # hex that sorts HIGHEST belongs to the OLDEST row: string-max and recency
    # disagree, which is the whole point.
    rows = [
        {"ts": "2026-01-01T00:00:00", "harness_git_sha_or_hash": "sha256:ffffffffffff"},
        {"ts": "2026-06-01T00:00:00", "harness_git_sha_or_hash": "sha256:000000000001"},
    ]
    assert latest_build(rows) == "sha256:000000000001", \
        "picked the highest hash instead of the newest row"
    assert latest_build(list(reversed(rows))) == "sha256:000000000001", \
        "result must not depend on input order"

    # a row with no timestamp must not win by default
    rows.append({"harness_git_sha_or_hash": "sha256:aaaaaaaaaaaa"})
    assert latest_build(rows) == "sha256:000000000001"

    assert latest_build([]) == "", "no rows is not an error, it is no build"


def test_select_canonical_keeps_one_row_per_cell_and_prefers_unclipped():
    """SPEC 255: what §B2's no-double-counting actually rests on.

    An overflow retry is the SAME task re-run, not an independent sample. Pooling
    both made arm 25 read `n=24, successes=15` for a TWELVE-task suite — every
    ratio that divides by n inflated, and the same success counted twice. The
    rule: one row per (arm, task, repeat), prefer the row that was NOT clipped,
    among equals prefer the later one, and return the superseded rows rather than
    dropping them, because "this arm needed a retry" is a property of the arm.
    """
    from farm.bench.report import select_canonical

    base = {"arm": "25", "task": "t1", "repeat": 1, "status": "done",
            "models": ["m"], "harness_git_sha_or_hash": "h"}
    clipped = {**base, "ctx_outcome": "CTX_OVERFLOW", "num_ctx": 16384,
               "success": True, "ts": "2026-01-01T00:00:00"}
    retry = {**base, "ctx_outcome": "OK", "num_ctx": 32768,
             "success": False, "ts": "2026-01-01T00:10:00"}

    kept, _sup = select_canonical([clipped, retry])
    assert len(kept) == 1, "a retry is the same task, not a second sample"
    assert kept[0]["ctx_outcome"] == "OK", "the unclipped measurement is the one that counts"

    # order must not decide it
    kept2, _ = select_canonical([retry, clipped])
    assert len(kept2) == 1 and kept2[0]["ctx_outcome"] == "OK"

    # among equals, the later row wins
    early = {**base, "ctx_outcome": "OK", "success": False, "ts": "2026-01-01T00:00:00"}
    late = {**base, "ctx_outcome": "OK", "success": True, "ts": "2026-02-01T00:00:00"}
    kept3, _ = select_canonical([early, late])
    assert len(kept3) == 1 and kept3[0]["ts"] == late["ts"]

    # different cells are never collapsed together
    other = {**base, "task": "t2", "ctx_outcome": "OK", "ts": "2026-01-01T00:00:00"}
    kept4, _ = select_canonical([clipped, retry, other])
    assert len(kept4) == 2, "distinct (arm, task, repeat) must survive as distinct rows"


def test_reclassify_context_reports_every_relabel_and_keeps_the_original():
    """SPEC 256: completing §255's set — the third analysis-backbone function.

    Context classification is a pure function of `ctx_requested`, `ctx_effective`
    and `ctx_consumed`, all recorded verbatim, which is why a sharpened detector
    can be applied to old rows instead of restarting a tournament. The detectors
    have been sharpened three times (CTX_TRUNCATED -> CTX_OVERFLOW -> exact-
    ceiling clipping), so the guarantee that matters is the one in the docstring:
    rows whose label changes are "counted and reported, never silently
    rewritten". A relabel that is not reported is a rewrite of history.
    """
    from farm.bench.report import reclassify_context
    from farm.bench.runner import classify_context

    # a row whose RAW fields decide the label, carrying a deliberately wrong one
    req, eff, con = 16384, 16384, 16384
    truth, _rule = classify_context(requested_ctx=req, effective_ctx=eff,
                                    consumed_ctx=con, gen_tok_s=None,
                                    vram_peak_mib=None, baseline_gen_tok_s=None,
                                    baseline_vram_peak_mib=None, error=None)
    wrong = "DEFINITELY_NOT_" + str(truth)
    row = {"ctx_requested": req, "ctx_effective": eff, "ctx_consumed": con,
           "ctx_outcome": wrong}
    changed = reclassify_context([row])

    assert row["ctx_outcome"] == truth, "the raw evidence must decide the label"
    assert changed.get(f"{wrong} -> {truth}") == 1, \
        "a relabel that is not counted is history rewritten silently"
    assert row["ctx_outcome_original"] == wrong, \
        "the superseded label must survive on the row"

    # re-running is a no-op: nothing left to change, nothing reported
    assert reclassify_context([row]) == {}

    # a row with no requested context is not classifiable and must be untouched
    bare = {"ctx_outcome": "OK"}
    assert reclassify_context([bare]) == {}
    assert bare == {"ctx_outcome": "OK"}, "an unclassifiable row must not be edited"
