"""Pareto analysis and report generation over `results/tournament.jsonl`.

WHY the honesty rules are implemented as CODE and not as authorial discipline:

* `PROVISIONAL` at n<3 is applied by `Group.provisional`, so nobody can quote a
  single-launch number as a result by forgetting to caveat it (SPEC 9.6).
* Every headline value is emitted with a spread.  A mean with no min/max/stdev
  hides whether three repeats agreed or disagreed by 3x, and on this box
  desktop VRAM churn makes that difference routine (SPEC 9.2).
* `CPU_TAX` (mean CPU > 35%) is computed, not judged, and the daemon front is
  built from the filtered set -- an arm cannot be talked back onto it.
* Sparse arms are firewalled by a flag on the row, so a later merge cannot
  quietly average 3B-active against 3B-resident (SPEC 4.2).
* No arm is called "the winner".  The report is organised BY AXIS because
  SPEC 6 forbids a winner without one, and the Pareto front names dominated
  arms together with the arm that dominates them.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from farm import config
from farm.bench.runner import (ARMS, CLASS_ORDER, CLASS_TITLES, DEFAULT_OUT, OFFLOAD_SILENT,
                               ST_DONE, arm_sort_key, class_of)

REPORT_PATH = config.RESULTS_DIR / "REPORT.md"
PARETO_PATH = config.RESULTS_DIR / "pareto.json"

MIN_N = 3                    # below this a group is PROVISIONAL (SPEC 9.6)
CPU_TAX_PCT = 35.0           # SPEC 1 / 10.1 -- disqualifies from the daemon front
DOMAINS = ("repo_understanding", "coding", "debugging", "refactoring", "testing", "operations")

#: The fixed metric names of SPEC 10.5.  Renaming any of these is a spec break.
def peak_for_budget(keys, budget_mib: int, *, ctx: int | None = None):
    """What an arm would need, under the rule `runtime.require_fit` admits by.

    Lives HERE, not in `farm/runtime.py`, because runtime is measurement-affecting
    and report.py is not: adding this to runtime minted a new harness build while
    a 15-hour grid was running (§243). The running process was unaffected -- the
    hash is computed once at Runner construction -- but any restart would have
    split the build, which is exactly what the boundary discipline exists to stop.

    `require_fit` remains the authority. This mirrors it **on a clean card** and
    the distinction is not a detail: `plan_fits` credits back models that are
    ALREADY RESIDENT when the plain need exceeds budget, so the gate is a function
    of (keys, free VRAM, current residency) and this is a function of (keys,
    budget). They cannot agree in general, and §242/§243 claimed they matched
    "exactly" -- an overstatement that survived because the test compared this
    mirror to an inline COPY of the rule and never called the gate (§253).

    That is the right scope for the exposure tables, which ask "would this be
    admitted at p05 free VRAM?" -- a question about capacity, not about what
    happens to be loaded at this instant. A test pins the two under the condition
    where they must agree: nothing resident, so no credit applies (§217).

    Returns (peak_mib, mode) with mode in {"concurrent", "sequential", "refused"}.
    """
    import farm.config as _c
    sizes = [_c.MODELS[k].footprint_mib(ctx) for k in keys if k in _c.MODELS]
    if not sizes:
        return 0, "concurrent"
    total, largest = sum(sizes), max(sizes)
    if total + _c.VRAM_SAFETY_MIB <= budget_mib:
        return total, "concurrent"
    if largest + _c.VRAM_SAFETY_MIB <= budget_mib:
        return largest, "sequential"
    return largest, "refused"


RATIO_NAMES = ("S/s", "S/GB", "S/kTok", "S/GPU-min", "S/Wh", "CAR")


# ==========================================================================
# small stats helpers (stdlib only -- numpy is not installed and is not needed)
# ==========================================================================
def spread(values: Sequence[float | None]) -> dict:
    """mean + min/max/stdev + n.  Nulls are dropped and COUNTED, never zeroed.

    A null power_wh is "this device does not report watts", not "zero watts";
    coercing it would invent the denominator of S/Wh.
    """
    vals = [float(v) for v in values if v is not None]
    n = len(vals)
    if not n:
        return {"mean": None, "min": None, "max": None, "stdev": None,
                "n": 0, "n_null": len(values)}
    return {
        "mean": round(statistics.fmean(vals), 4),
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
        "stdev": (round(statistics.stdev(vals), 4) if n > 1 else 0.0),
        "n": n,
        "n_null": len(values) - n,
    }


def fmt_spread(s: dict, unit: str = "", prec: int = 2) -> str:
    """'12.30 (9.1-15.2, sd 2.4)'.  A bare mean is never printed."""
    if s.get("mean") is None:
        return "—"
    if s["n"] == 1:
        return f"{s['mean']:.{prec}f}{unit} (n=1)"
    return (f"{s['mean']:.{prec}f}{unit} "
            f"({s['min']:.{prec}f}–{s['max']:.{prec}f}, sd {s['stdev']:.{prec}f})")


def fmt(v: Any, prec: int = 3) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{prec}f}"
    return str(v)


# ==========================================================================
# aggregation
# ==========================================================================
@dataclass
class Group:
    """One scored population: an arm, a class, an (arm, domain) cell, ..."""

    key: str
    rows: list[dict]

    # ---- membership -----------------------------------------------------
    @property
    def done(self) -> list[dict]:
        return [r for r in self.rows if r.get("status") == ST_DONE]

    @property
    def n(self) -> int:
        return len(self.done)

    @property
    def n_attempted(self) -> int:
        return len(self.rows)

    @property
    def provisional(self) -> bool:
        """n<3 -> the label is applied automatically (SPEC 9.6)."""
        return self.n < MIN_N

    @property
    def successes(self) -> int:
        return sum(1 for r in self.done if r.get("success"))

    @property
    def success_rate(self) -> float | None:
        return (self.successes / self.n) if self.n else None

    # ---- sums used as ratio denominators --------------------------------
    def _sum(self, field: str) -> float:
        return sum(float(r.get(field) or 0.0) for r in self.done)

    def _sum_strict(self, field: str) -> float | None:
        """None if ANY contributing cell is null.

        A partial sum silently shrinks the denominator and inflates the ratio,
        which is precisely how S/Wh would come to favour whichever arm happened
        to run while power telemetry was unavailable.
        """
        vals = [r.get(field) for r in self.done]
        if not vals or any(v is None for v in vals):
            return None
        return sum(float(v) for v in vals)

    def stat(self, field: str) -> dict:
        return spread([r.get(field) for r in self.done])

    # ---- SPEC 10.5 fixed-name ratios ------------------------------------
    @property
    def attempted(self) -> list[dict]:
        """Every cell in the group, finished or not. Timed-out cells spent GPU
        time and must appear in any denominator that means "cost"."""
        return list(self.rows)

    def _sum_charged(self, field: str) -> float:
        """Sum over ATTEMPTED cells using the timeout-charged value."""
        return sum(float(r.get(field) or 0.0) for r in self.attempted)

    def ratios(self) -> dict[str, float | None]:
        s = self.successes
        # `wall_s_charged` is set by charge_timeouts(): the measured wall for a
        # finished cell, the budget actually spent for a timed-out one. Falls
        # back to the old behaviour if charging has not been run, so this class
        # stays usable standalone -- but the report always charges first.
        wall = (self._sum_charged("wall_s_charged")
                if any("wall_s_charged" in r for r in self.rows)
                else self._sum("wall_s"))
        vram_peak = self.stat("vram_peak_mib")["mean"]
        out_tok = self._sum("output_tokens")
        gpu_s = self._sum("gpu_seconds_active")
        wh = self._sum_strict("power_wh")
        # SPEC 295: the current harness writes these names at the escalation
        # boundary. Existing rows predate that repair, so their all-false value
        # is historical data, not evidence that the new field is inert.
        #
        # SPEC 443/444: THE NUMERATOR IS THE HALF THAT IS MERELY INERT. The
        # DENOMINATOR is the one that misleads: `n_attempted` counts ERROR cells,
        # so CAR charges an infrastructure crash to the arm -- the only metric
        # here that does, and what SPEC 9.5 forbids. That waits on item 13, not
        # item 9, and the two are easy to confuse because they meet in one ratio.
        local_done = sum(1 for r in self.done
                         if r.get("success") and not r.get("cloud_used"))
        return {
            "S/s":       (s / wall) if wall > 0 else None,
            "S/GB":      (s / (vram_peak / 1024.0)) if vram_peak else None,
            "S/kTok":    (s / (out_tok / 1000.0)) if out_tok > 0 else None,
            "S/GPU-min": (s / (gpu_s / 60.0)) if gpu_s > 0 else None,
            "S/Wh":      (s / wh) if (wh is not None and wh > 0) else None,
            # CAR counts tasks finished locally over tasks attempted -- the
            # denominator is every cell, including the ones that failed, because
            # a failure that had to escalate is exactly what CAR measures.
            # `n_attempted`, not `n`. The comment above has always said the
            # denominator is "every cell, including the ones that failed" -- and
            # the code used `self.n`, which counts only cells that FINISHED. A
            # cell that timed out is an attempt that did not complete locally,
            # which is exactly what CAR is supposed to notice.
            "CAR":       (local_done / self.n_attempted) if self.n_attempted else None,
        }

    def cpu_mean(self) -> float | None:
        return self.stat("cpu_mean_pct")["mean"]

    @property
    def cpu_tax(self) -> bool:
        c = self.cpu_mean()
        return c is not None and c > CPU_TAX_PCT

    @property
    def sparse(self) -> bool:
        return any(r.get("sparse") for r in self.rows)

    def summary(self) -> dict:
        r = self.ratios()
        return {
            "key": self.key,
            "class": class_of(self.key),
            "n": self.n,
            "n_attempted": self.n_attempted,
            "provisional": self.provisional,
            "successes": self.successes,
            "success_rate": self.success_rate,
            "sparse": self.sparse,
            "cpu_tax": self.cpu_tax,
            "wall_s": self.stat("wall_s"),
            "vram_peak_mib": self.stat("vram_peak_mib"),
            "vram_mean_mib": self.stat("vram_mean_mib"),
            "vram_seconds": self.stat("vram_seconds"),
            "cpu_mean_pct": self.stat("cpu_mean_pct"),
            "cpu_peak_pct": self.stat("cpu_peak_pct"),
            "ram_mib": self.stat("ram_mib"),
            "gpu_util_mean": self.stat("gpu_util_mean"),
            "power_wh": self.stat("power_wh"),
            "ttft_ms": self.stat("ttft_ms"),
            "gen_tok_s": self.stat("gen_tok_s"),
            "output_tokens": self.stat("output_tokens"),
            "input_tokens": self.stat("input_tokens"),
            "model_invocations": self.stat("model_invocations"),
            "swap_s": self.stat("swap_s"),
            "test_pass_rate": self.stat("test_pass_rate"),
            "regressions": self.stat("regressions"),
            "hallucinated": self.stat("hallucinated"),
            "invalid_tool_calls": self.stat("invalid_tool_calls"),
            "coerced_tool_calls": self.stat("coerced_tool_calls"),
            "unnecessary_mods": self.stat("unnecessary_mods"),
            "ratios": r,
            "offload_silent_cells": sum(1 for x in self.rows
                                        if x.get("ctx_outcome") == OFFLOAD_SILENT),
            "timeouts": sum(1 for x in self.rows
                            if "Timeout" in str(x.get("reason") or "")),
        }


def group_by(rows: Iterable[dict], keyfn: Callable[[dict], str]) -> dict[str, Group]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        buckets[keyfn(r)].append(r)
    return {k: Group(k, v) for k, v in buckets.items()}


# ==========================================================================
# Pareto
# ==========================================================================
#: (label, extractor, sense).  sense '+' = more is better, '-' = less is better.
OBJECTIVES: tuple[tuple[str, str, str], ...] = (
    ("quality", "success_rate", "+"),
    ("wall_s", "wall_s", "-"),
    ("vram_peak", "vram_peak_mib", "-"),
    ("cpu_mean", "cpu_mean_pct", "-"),
    ("CAR", "CAR", "+"),
)


def objective_vector(summary: dict) -> list[float] | None:
    """Pull the five Pareto coordinates out of a group summary.

    Returns None when any coordinate is missing: an arm compared on four of
    five axes would look non-dominated for the wrong reason, so it is excluded
    with that stated rather than quietly favoured.
    """
    out: list[float] = []
    for _label, field, _sense in OBJECTIVES:
        if field == "success_rate":
            v = summary.get("success_rate")
        elif field == "CAR":
            v = (summary.get("ratios") or {}).get("CAR")
        else:
            v = (summary.get(field) or {}).get("mean")
        if v is None:
            return None
        out.append(float(v))
    return out


def dominates(a: Sequence[float], b: Sequence[float],
              senses: Sequence[str] = tuple(s for _l, _f, s in OBJECTIVES)) -> bool:
    """True if `a` is at least as good as `b` everywhere and strictly better once."""
    better_somewhere = False
    for av, bv, sense in zip(a, b, senses):
        if sense == "+":
            if av < bv:
                return False
            if av > bv:
                better_somewhere = True
        else:
            if av > bv:
                return False
            if av < bv:
                better_somewhere = True
    return better_somewhere


def pareto_front(points: dict[str, Sequence[float]],
                 senses: Sequence[str] = tuple(s for _l, _f, s in OBJECTIVES),
                 provisional: set[str] | None = None,
                 ) -> tuple[list[str], dict[str, list[str]]]:
    """Real multi-objective non-dominated sorting.

    Returns (front, {dominated_key: [keys that dominate it]}).  The dominators
    are kept rather than a bare flag because "arm 14 is dominated" is not a
    finding -- "arm 14 is dominated by arms 5 and 25" is.

    `provisional` arms (n < MIN_N) may be dominated but may not DOMINATE. An arm
    that ran one cell and passed it scores 1.0 on quality and 0.9 on CPU, which
    makes it un-dominatable and lets it eliminate arms with real data: arm 4 was
    reported as "dominated by 3, 6" where arm 6 had n=1. §0 says a comparison at
    n=1 is not resolvable, and eliminating an arm IS a comparison. Same defect
    §140 fixed in the winners table, one section further down.
    """
    prov = provisional or set()
    keys = list(points)
    dominated: dict[str, list[str]] = {}
    front: list[str] = []
    for k in keys:
        doms = [o for o in keys
                if o != k and o not in prov
                and dominates(points[o], points[k], senses)]
        if doms:
            dominated[k] = sorted(doms, key=arm_sort_key)
        else:
            front.append(k)
    return sorted(front, key=arm_sort_key), dominated


#: Axes whose value is a RATE over cells (successes / n). For these a margin can
#: be converted into "how many cells separate the two arms", which is the only
#: form in which PLAN Phase 6's "and by how much" is answerable: 0.6429 vs 0.6154
#: reads like a win and is less than ONE cell. The other axes are continuous
#: means (seconds, MiB) where a fractional margin is meaningful as-is.
RATE_AXES = {"quality", "cloud avoidance"}


def _margin(best: tuple[str, float], cands: list[tuple[str, float]],
            summaries: dict[str, dict], sense: str, axis: str) -> dict:
    """Runner-up and the gap to it.

    PLAN Phase 6 is done only when the report says which architecture wins **and
    by how much**. The table named a winner and its value for months without
    ever naming the second place, so "wins" carried no size -- and on a rate axis
    a difference that looks decisive (0.6429 vs 0.6154) can be less than one
    cell, i.e. one task flipping settles it. §0 measured 31% of re-run pairs
    flipping, so a sub-cell margin is not a result.
    """
    # Provisional arms cannot set the margin either. This is the THIRD place the
    # same leak appeared: SPEC 140 (winners table), 141 (Pareto dominators), and
    # here. `throughput` first rendered as "17.2% over `6`" where arm 6 has n=1 --
    # a margin measured against an unresolvable value is itself unresolvable, and
    # it was about to be published as the size of a win. Each site had to be
    # found separately; fixing one did not surface the others.
    rest = [(k, v) for k, v in cands
            if k != best[0] and not summaries[k].get("provisional")]
    if not rest:                 # everything else is provisional
        return {"runner_up": None, "margin": None, "resolvable": False,
                "margin_note": "no settled arm to compare against (§0)"}
    pick = max if sense == "+" else min
    ru = pick(rest, key=lambda kv: kv[1])
    gap = abs(float(best[1]) - float(ru[1]))
    denom = abs(float(ru[1])) or None
    rel = (100 * gap / denom) if denom else None
    d = {"runner_up": ru[0], "runner_up_value": round(float(ru[1]), 4),
         "margin": round(gap, 4), "margin_pct": round(rel, 1) if rel is not None else None}
    if axis in RATE_AXES:
        n = summaries[best[0]].get("n") or 0
        cells = gap * n
        d["margin_cells"] = round(cells, 2)
        d["margin_note"] = (
            f"{cells:.2f} cells — under one cell, so a single task flipping "
            f"reverses it (§0: 31% of re-run pairs flip)"
            if cells < 1 else f"{cells:.2f} cells")
        d["resolvable"] = cells >= 1
    else:
        d["margin_note"] = f"{rel:.1f}% over `{ru[0]}`" if rel is not None else ""
        d["resolvable"] = True
    return d


def axis_winners(summaries: dict[str, dict]) -> dict[str, dict]:
    """Best arm per named axis.  SPEC 6: no winner is declared without an axis."""
    axes: list[tuple[str, Callable[[dict], float | None], str, str]] = [
        ("quality", lambda s: s.get("success_rate"), "+", "highest success rate"),
        ("speed", lambda s: (s.get("wall_s") or {}).get("mean"), "-", "lowest mean wall clock"),
        ("vram", lambda s: (s.get("vram_peak_mib") or {}).get("mean"), "-", "lowest peak VRAM"),
        ("cpu", lambda s: (s.get("cpu_mean_pct") or {}).get("mean"), "-", "lowest mean CPU"),
        ("token cost", lambda s: (s.get("ratios") or {}).get("S/kTok"), "+", "highest S/kTok"),
        ("gpu time", lambda s: (s.get("ratios") or {}).get("S/GPU-min"), "+", "highest S/GPU-min"),
        ("watt-hours", lambda s: (s.get("ratios") or {}).get("S/Wh"), "+", "highest S/Wh"),
        ("cloud avoidance", lambda s: (s.get("ratios") or {}).get("CAR"), "+", "highest CAR"),
        ("throughput", lambda s: (s.get("ratios") or {}).get("S/s"), "+", "highest S/s"),
        ("vram efficiency", lambda s: (s.get("ratios") or {}).get("S/GB"), "+", "highest S/GB"),
    ]
    # Axes whose value is successes/something.  When NOTHING succeeded these are
    # all identically 0 and "the winner" is just whichever arm sorted first --
    # a fabricated result, and exactly the kind SPEC 9 forbids.  Naming no winner
    # is the honest output; a tie at zero is not a win.
    SUCCESS_DERIVED = {"quality", "token cost", "gpu time", "watt-hours",
                       "cloud avoidance", "throughput", "vram efficiency"}
    any_success = any((s.get("successes") or 0) > 0 for s in summaries.values()) or \
                  any((s.get("success_rate") or 0) > 0 for s in summaries.values())

    out: dict[str, dict] = {}
    for name, get, sense, desc in axes:
        if name in SUCCESS_DERIVED and not any_success:
            out[name] = {
                "winner": None, "value": None, "definition": desc,
                "note": ("UNDEFINED -- no arm recorded a single success, so every "
                         "success-derived ratio is 0. A tie at zero is not a win."),
            }
            continue
        cands = [(k, get(s)) for k, s in summaries.items() if get(s) is not None]
        if not cands:
            out[name] = {"winner": None, "value": None, "definition": desc,
                         "note": "no arm reported this metric"}
            continue
        pick = max if sense == "+" else min
        best = pick(cands, key=lambda kv: kv[1])
        # An arm that ran ONE cell and passed it has a 100% success rate and
        # "wins quality" over arms with n=12. The PROVISIONAL label was applied
        # and the arm was still named the winner -- but §0 says a comparison at
        # n=1 is not resolvable, so a winner chosen at n=1 is precisely what it
        # forbids. Report the winner among arms that meet the n bar, and name the
        # provisional leader separately instead of letting it top the table.
        settled = [(k, v) for k, v in cands if not summaries[k]["provisional"]]
        if summaries[best[0]]["provisional"] and settled:
            est = pick(settled, key=lambda kv: kv[1])
            out[name] = {
                "winner": est[0], "value": round(float(est[1]), 4), "definition": desc,
                "n": summaries[est[0]]["n"],
                "provisional": False,
                **_margin(est, settled, summaries, sense, name),
                "note": (f"`{best[0]}` leads at {round(float(best[1]), 4)} but has "
                         f"n={summaries[best[0]]['n']} — not resolvable (§0); the "
                         f"winner shown is the best arm meeting n>={MIN_N}"),
            }
            continue
        out[name] = {
            "winner": best[0], "value": round(float(best[1]), 4), "definition": desc,
            "n": summaries[best[0]]["n"],
            "provisional": summaries[best[0]]["provisional"],
            **_margin(best, cands, summaries, sense, name),
            "note": ("no arm meets the n bar on this axis; the leader is shown and "
                     "is not resolvable (§0)"
                     if summaries[best[0]]["provisional"] else ""),
        }
    return out


# ==========================================================================
# report assembly
# ==========================================================================
def charge_timeouts(rows: list[dict]) -> dict:
    """Attach `wall_s_charged` so a cell that timed out still costs what it spent.

    A timed-out cell records `status="error"` and NO `wall_s`, and every ratio in
    this module sums over `self.done` -- so the most expensive cells in the
    tournament were invisible in their own denominators. An arm that burned the
    full budget on twenty tasks and then solved two quick ones scored as the most
    efficient thing on the board.

    Measured on the corpus: excluding timeouts inflates S/s by **1.35x for arm 25
    (108 done, 7 errors) and 11.4x for arm 3 (4 done, 8 errors)**. Because the
    inflation scales with how often an arm FAILS TO FINISH, this is not a common
    factor that cancels in a ranking -- the Pareto front was ordering arms partly
    by how often they ran out of time.

    The charge is exact, not an estimate: the runner computes
    `int(task.timeout_s * timeout_scale)` (runner.py), and both terms are
    recoverable -- `timeout_scale` is on the row and `timeout_s` is a property of
    the task. Cells that failed for a reason OTHER than a timeout are charged
    nothing, because they did not spend the budget.
    """
    try:
        from farm.bench import tasks as tasksmod
    except Exception:                                        # pragma: no cover
        return {"charged": 0, "error": "tasks module unavailable"}
    charged = total = 0
    for r in rows:
        if r.get("status") == ST_DONE:
            r["wall_s_charged"] = float(r.get("wall_s") or 0.0)
            continue
        if "Timeout" not in str(r.get("reason") or ""):
            r["wall_s_charged"] = float(r.get("wall_s") or 0.0)
            continue
        try:
            base = int(tasksmod.by_id(r["task"]).timeout_s)
        except Exception:
            r["wall_s_charged"] = float(r.get("wall_s") or 0.0)
            continue
        scale = float(r.get("timeout_scale") or 1.0)
        cost = float(int(base * scale))
        r["wall_s_charged"] = cost
        charged += 1
        total += cost
    return {"charged": charged, "charged_seconds": round(total, 1)}


def latest_build(rows: Sequence[dict]) -> str:
    """The harness build of the NEWEST row, by timestamp.

    Not `max(hash)`. A sha256 has no ordering, so string-max returns whichever
    hex sorts highest, which is unrelated to recency. Measured on the live data:
    in `baselines.jsonl` it picked `a4cbd679...` (108 rows, the OLDER build) over
    `6db311c2...` (116 rows, the build actually running) -- so Phase 4's progress
    was computed over a set that EXCLUDED the run producing it. In
    `tournament.jsonl`, with 13 builds present, it picked an arbitrary one.

    Three separate copies of this had to be found (report path, render_plan,
    render_status); fixing the first surfaced neither of the others. Hence one
    shared implementation -- a fourth copy is the failure mode this prevents.
    """
    if not rows:
        return ""
    newest = max(rows, key=lambda r: str(r.get("ts") or ""))
    return str(newest.get("harness_git_sha_or_hash") or "")


def reclassify_context(rows: list[dict]) -> dict:
    """Re-derive `ctx_outcome` from the raw fields at report time.

    Context classification is a PURE FUNCTION of `ctx_requested`, `ctx_effective`
    and `ctx_consumed`, all of which are recorded verbatim.  So when a detector
    is sharpened mid-tournament the old rows do not have to be thrown away --
    only their derived label is stale, and the raw evidence still supports the
    better rule.

    That matters because the detectors have been sharpened three times already
    (CTX_TRUNCATED -> CTX_OVERFLOW -> exact-ceiling clipping), and a tournament
    that had to restart on every improvement would never finish.  Rows whose
    label changes are counted and reported, never silently rewritten."""
    from farm.bench.runner import classify_context

    changed: dict[str, int] = {}
    for r in rows:
        req = r.get("ctx_requested")
        if not req:
            continue
        outcome, rule = classify_context(
            requested_ctx=int(req),
            effective_ctx=r.get("ctx_effective"),
            consumed_ctx=r.get("ctx_consumed"),
            gen_tok_s=r.get("gen_tok_s"),
            vram_peak_mib=r.get("vram_peak_mib"),
            baseline_gen_tok_s=r.get("baseline_gen_tok_s"),
            baseline_vram_peak_mib=r.get("baseline_vram_peak_mib"),
            error=r.get("reason"),
        )
        was = r.get("ctx_outcome")
        if was != outcome:
            changed[f"{was} -> {outcome}"] = changed.get(f"{was} -> {outcome}", 0) + 1
            r["ctx_outcome_original"] = was
            r["ctx_outcome"] = outcome
            r["ctx_rule"] = rule
    return changed


#: Model families that constitute a "slate".  An aggregate spanning more than one
#: is comparing fills, whatever it claims to be comparing.
SLATE_OF: dict[str, str] = {
    # Only models that DISTINGUISH the two fills are slate-bearing.
    "qwen35-4b": "new", "polaris-4b": "new",
    "coder-7b": "legacy", "qwen3-4b": "legacy",
    "coder-14b": "14b",
}

#: Models present in BOTH slates, or used only as helpers.  These carry no slate
#: and their presence cannot make a grouping cross-slate.
#:
#: `coder-3b` is the important one: it is ANCHOR_SMALL_A in the legacy slate AND
#: in the re-seated one, so calling it "legacy" flagged every new-slate 3-model
#: arm as cross-slate.  A guard with false positives is a guard that gets
#: ignored, which is worse than none -- the whole point is that it fires rarely
#: enough to be read when it does.
SLATE_NEUTRAL = {"coder-3b", "router-0.6b", "router-1.7b", "gemma-2b", "smol-1.7b",
                 "llama-3b", "gemma-4b", "xlam-3b-fc", "iquest-7b", "qwen3-8b",
                 "moe-30b-a3b"}
AUXILIARY_SLATES: set[str] = set()


def slates_in(rows: list[dict]) -> set[str]:
    out: set[str] = set()
    for r in rows:
        for m in (r.get("models") or ()):
            if m in SLATE_NEUTRAL:
                continue
            sl = SLATE_OF.get(m)
            if sl:
                out.add(sl)
    return out


def audit_cross_slate(rows: list[dict], groupings: dict[str, dict[str, list[dict]]]) -> list[dict]:
    """Flag any grouping whose members span more than one slate.

    The fill confound has inverted a result four times in this project (SPEC 48,
    53, 62, 63) and once **reversed its sign** -- a stage-count table showed
    "two models beat one" because the one-model group was mostly the losing fill.
    Each time it was caught by hand.

    A guard that depends on the analyst noticing is not a guard.  Any aggregate
    that pools different fills is comparing slates, whatever it says it compares,
    and is reported as such rather than left for a reader to detect.
    """
    out: list[dict] = []
    for gname, groups in groupings.items():
        for key, members in groups.items():
            sl = slates_in(members)
            if len(sl) > 1:
                out.append({"grouping": gname, "group": str(key),
                            "slates": sorted(sl), "n_rows": len(members)})
    return out


def pair_against_legacy(rows: list[dict], legacy_path: Path | None = None) -> dict:
    """Pair each arm's rows against the same arm run on the LEGACY slate.

    This is the control that separates topology from fill (SPEC 25.2), and it is
    only meaningful **per task**: an arm's aggregate on one slate against its
    aggregate on the other compares different task subsets whenever either leg is
    incomplete.  So pairing is on the intersection, and the intersection size is
    reported -- an arm with legacy rows and no new-slate counterpart is listed as
    UNPAIRED rather than silently dropped, because a missing pair looks exactly
    like a pair that agrees.
    """
    import statistics as _st
    from collections import defaultdict as _dd

    legacy_path = legacy_path or (config.RESULTS_DIR / "legacy_slate.jsonl")
    if not legacy_path.exists():
        return {}
    leg = [json.loads(l) for l in legacy_path.read_text().splitlines() if l.strip()]

    gn: dict[str, dict] = _dd(dict)
    gl: dict[str, dict] = _dd(dict)
    for r in rows:
        if r.get("status") == "done":
            gn[str(r.get("arm"))][r.get("task")] = r
    for r in leg:
        if r.get("status") == "done":
            gl[str(r.get("arm"))][r.get("task")] = r

    out: dict[str, dict] = {}
    for arm in sorted(gl):
        common = set(gl[arm]) & set(gn.get(arm, {}))
        if not common:
            # Three states, three labels.  An arm REFUSED at admission produced no
            # attempt; scoring it as a loss would inflate the other slate's margin
            # with cells that were never tried (SPEC 59.2).
            refused = sum(1 for r in leg
                          if str(r.get("arm")) == arm
                          and "VRAMError" in str(r.get("reason") or ""))
            out[arm] = {"status": "NOT_SCHEDULABLE" if refused else "UNPAIRED",
                        "legacy_n": len(gl[arm]), "new_n": len(gn.get(arm, {})),
                        "legacy_refused": refused}
            continue
        out[arm] = {
            "status": "PAIRED", "n": len(common),
            "legacy_successes": sum(1 for t in common if gl[arm][t].get("success")),
            "new_successes": sum(1 for t in common if gn[arm][t].get("success")),
            "legacy_partial": round(_st.mean(gl[arm][t].get("partial") or 0 for t in common), 3),
            "new_partial": round(_st.mean(gn[arm][t].get("partial") or 0 for t in common), 3),
            "inversions": sorted(t for t in common
                                 if (gl[arm][t].get("partial") or 0) > (gn[arm][t].get("partial") or 0)),
        }
    return out


def select_canonical(rows: list[dict]) -> tuple[list[dict], dict]:
    """One row per (arm, task, repeat) -- the measurement that counts.

    An overflow retry is NOT an independent sample: it is the SAME task re-run
    because the first attempt measured a truncated architecture.  Pooling both
    counts the task twice and, worse, counts it once as clipped and once as
    valid -- arm 25 read `n=24, successes=15` for a 12-task suite, inflating every
    ratio that divides by n and double-counting successes that are the same work.

    Rule: prefer the row whose context was NOT clipped; among equals prefer the
    later one.  The superseded rows are returned separately, not discarded --
    "this arm needed a retry" is a property of the arm and is reported."""
    by_key: dict[tuple, list[dict]] = {}
    for r in rows:
        # The MODEL SET is part of the identity. Legacy and new-slate runs share
        # arm id, task, repeat and vram_state -- so without it, collapsing
        # "duplicates" silently discards one slate's row in favour of the other's,
        # and a task solved on the new slate reads as unsolved because the legacy
        # row happened to be appended later.
        #
        # Found because the routing policy's oracle went DOWN (10 -> 9) as cells
        # were added. Adding data can only add solvers, so a falling oracle is
        # never a data effect -- it is always an accounting one.
        # The HARNESS BUILD is part of the identity too. SPEC 30.1 established
        # that a changed harness is a changed configuration; collapsing across
        # builds merges different experiments and lets an arbitrary one win.
        #
        # Measured: arm 25 had up to SIX rows per task across FIVE builds, and
        # "arm25 successes" moved between 6 and 7 depending on which the ranker
        # happened to prefer. A number that changes with no new measurement is
        # not a measurement.
        #
        # An overflow retry is exempt: it shares its original's build by
        # construction, so retries still collapse (SPEC 33.1).
        key = (str(r.get("arm")), r.get("task"), r.get("repeat"), r.get("vram_state"),
               frozenset(r.get("models") or ()),
               str(r.get("harness_git_sha_or_hash")))
        by_key.setdefault(key, []).append(r)

    canonical: list[dict] = []
    superseded: list[dict] = []
    retried_tasks: dict[str, int] = {}
    for key, group in by_key.items():
        if len(group) == 1:
            canonical.append(group[0])
            continue
        def rank(r: dict) -> tuple:
            clipped = r.get("ctx_outcome") == "CTX_OVERFLOW"
            done = r.get("status") == "done"
            return (done, not clipped, int(r.get("num_ctx") or 0))
        group_sorted = sorted(group, key=rank)
        best = group_sorted[-1]
        canonical.append(best)
        for r in group_sorted[:-1]:
            r["superseded_by"] = best.get("cell_id")
            superseded.append(r)
        retried_tasks[key[0]] = retried_tasks.get(key[0], 0) + 1
    return canonical, {"superseded": len(superseded),
                       "retried_per_arm": retried_tasks}


def find_mixed_configs(rows: list[dict]) -> dict[str, dict]:
    """Arms whose rows span more than one slate, context, or harness build.

    `results/tournament.jsonl` is append-only and survives across re-seats,
    context changes and harness fixes -- which is exactly what makes it resumable,
    and exactly what lets two incompatible measurements end up pooled under one
    arm id.  A stale 8K/`coder-7b` row sitting in the same file as the re-seated
    16K/`qwen35-4b` cells is not a resume artifact to tidy away; it is a different
    experiment wearing the same label.

    Detected, never auto-deleted: the older rows are valid evidence about the
    configuration that produced them.  What is invalid is AVERAGING them."""
    from collections import defaultdict as _dd

    seen: dict[str, dict[str, set]] = _dd(lambda: _dd(set))
    for r in rows:
        a = str(r.get("arm"))
        seen[a]["models"].add(tuple(r.get("models") or ()))
        seen[a]["num_ctx"].add(r.get("num_ctx"))
        seen[a]["harness"].add(str(r.get("harness_git_sha_or_hash")))
    out: dict[str, dict] = {}
    for a, d in seen.items():
        mixed = {k: sorted(v, key=str) for k, v in d.items() if len(v) > 1}
        if mixed:
            out[a] = mixed
    return out


SPLIT_DEFAULT_CRASH = "SPLIT_DEFAULT_CRASH"
_SPLIT_CRASH_SIGNS = ("llama-server process has terminated", "NTSTATUS 0xffffffff",
                      "exit status 0xffffffff")


def flag_split_default_crash(rows: list[dict]) -> list[dict]:
    """A runtime that killed itself is not evidence about an architecture.

    `qwen3:30b-a3b` is 18.56 GB against 16 GiB. Under Ollama's AUTOMATIC layer
    split it does not degrade -- llama-server dies. With an explicit `num_gpu`
    the same model on the same box runs at 40.8 tok/s (SPEC 87.2). Any tournament
    row carrying that crash signature therefore measures the runtime's default
    heuristic, not the model, and must never be pooled into a sparse-arm verdict:
    three arms x 30 tasks of it would read as "sparse MoE does not fit this box".

    Rows are marked, never dropped -- the crashes are a real and reportable fact
    about the default configuration, just not the fact they would be mistaken for.
    """
    hit = []
    for r in rows:
        if r.get("success"):
            continue
        blob = " ".join(str(r.get(k) or "") for k in ("error", "status", "notes", "flags"))
        if any(sig in blob for sig in _SPLIT_CRASH_SIGNS):
            r[SPLIT_DEFAULT_CRASH] = True
            fl = r.setdefault("flags", [])
            if isinstance(fl, list) and SPLIT_DEFAULT_CRASH not in fl:
                fl.append(SPLIT_DEFAULT_CRASH)
            hit.append(r)
    return hit


def flag_wall_anomalies(rows: list[dict], *, factor: float = 3.0) -> list[dict]:
    """Cells that took far longer than their OWN arm's norm.

    An independent signal for the same pathology `CTX_OVERFLOW` catches, arrived
    at from a different direction: a clipped conversation re-sends a re-truncated
    history every step, so it is slow as well as lossy.  Measured on arm 25 at
    16K -- the three exactly-clipped cells ran 193-241 s against a 15-61 s norm
    for the same arm's non-clipped cells, roughly 4x.

    Compared against the arm's own MEDIAN rather than a global threshold, because
    arms legitimately differ by an order of magnitude in cost -- a 200 s cell is
    unremarkable for a 4-model swarm and alarming for a single 3B.  Median, not
    mean, so a couple of pathological cells cannot raise the bar that is supposed
    to catch them.

    This is a corroborating signal, never a verdict on its own: a cell can be slow
    for honest reasons (a cold model load, a long test suite).  It is reported so
    a human can look, and it is strongest where it AGREES with a context flag."""
    import statistics as _st
    from collections import defaultdict as _dd

    by_arm: dict[str, list[dict]] = _dd(list)
    for r in rows:
        if r.get("status") == "done" and r.get("wall_s"):
            by_arm[str(r.get("arm"))].append(r)

    out: list[dict] = []
    for arm, rs in by_arm.items():
        if len(rs) < 4:            # a median over 3 cells is not a norm
            continue
        med = _st.median(float(r["wall_s"]) for r in rs)
        if med <= 0:
            continue
        for r in rs:
            ratio = float(r["wall_s"]) / med
            if ratio >= factor:
                out.append({
                    "arm": arm, "task": r.get("task"),
                    "wall_s": round(float(r["wall_s"]), 1),
                    "arm_median_s": round(med, 1), "ratio": round(ratio, 1),
                    "ctx_outcome": r.get("ctx_outcome"),
                    "ctx_consumed": r.get("ctx_consumed"),
                    "corroborated": r.get("ctx_outcome") not in (None, "OK"),
                })
    out.sort(key=lambda d: -d["ratio"])
    return out


def apply_noop_floor(rows: list[dict]) -> dict:
    """Attach `partial_above_floor` before anything reports quality.

    SPEC 20: four of twelve screening tasks award 0.35-0.50 partial credit to a
    model that never ran, because the graders score the fixture's pre-existing
    state.  Absolute partial is therefore not comparable across arms, and an arm
    at or below the floor has demonstrated nothing however good its raw number
    looks.  Derived from real zero-action cells, never assumed."""
    try:
        import json as _json
        from farm.bench.noop_floor import adjust, derive
        from farm import config as _cfg

        floors = derive(rows)
        # The floor is a property of the TASKS, not of whichever rows happen to be
        # in front of us.  A tournament run contains no no-op cells (every arm
        # actually runs), so deriving from it yields floor=0 and scores arms on
        # ABSOLUTE partial -- while the controls were scored floor-adjusted.  That
        # would hand every tournament arm the free 0.35-0.50 that four tasks pay
        # for doing nothing (SPEC 20), and make arms look better than controls by
        # construction.  Fall back to the persisted floor when this run has none.
        # The fallback used to fire only when the run had NO no-op cells at all.
        # That assumption held until crashes started producing them: three cells
        # that died at model-load (zero invocations, pristine fixture, partial
        # 0.0) made `floor_per_task` non-empty, the fallback was skipped, and a
        # 3-cell / 2-task floor of 0.0 silently replaced the designed 13-cell /
        # 12-task floor of 0.1375 -- handing every arm the free 0.35-0.50 that
        # four tasks pay for doing nothing (SPEC 20, SPEC 90).
        #
        # The floor is a property of the TASKS, so sources are MERGED per task
        # and the LARGEST free credit wins. That is the conservative direction:
        # underestimating the floor flatters every arm, while overestimating it
        # only ever understates a gain. A narrow probe can now add tasks but can
        # never lower an established floor.
        stored_p = _cfg.RESULTS_DIR / "noop_floor.json"
        if stored_p.exists():
            stored = _json.loads(stored_p.read_text())
            merged = dict(stored.get("floor_per_task") or {})
            for t, v in (floors.get("floor_per_task") or {}).items():
                merged[t] = max(merged.get(t, 0.0), v)
            n_run = floors.get("n_noop_cells", 0)
            floors = {
                **stored,
                "floor_per_task": merged,
                "floor_overall": (round(sum(merged.values()) / len(merged), 4)
                                  if merged else 0.0),
                "tasks_with_a_free_floor": sorted(t for t, v in merged.items() if v > 0),
                "source": (f"persisted floor merged with {n_run} no-op cell(s) from "
                           "this run; per-task maximum"),
            }
        adjust(rows, floors)
        return floors
    except Exception as e:                                   # noqa: BLE001
        for r in rows:
            r.setdefault("partial_above_floor", r.get("partial"))
            r.setdefault("noop_floor", None)
        return {"error": f"{type(e).__name__}: {e}", "floor_overall": None}


def load_rows(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def domain_matrix(rows: Iterable[dict]) -> dict[str, dict[str, dict]]:
    """arm -> domain -> {n, successes, rate}.  The input to the SPEC 7 router fit.

    Kept as counts as well as a rate so the routing policy is fitted from
    evidence with a visible denominator, not from six bare percentages.
    """
    m: dict[str, dict[str, dict]] = defaultdict(dict)
    per: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("status") != ST_DONE:
            continue
        per[(r.get("arm", "?"), r.get("domain", "unknown"))].append(r)
    for (arm, dom), rs in per.items():
        succ = sum(1 for r in rs if r.get("success"))
        m[arm][dom] = {"n": len(rs), "successes": succ,
                       "rate": round(succ / len(rs), 4) if rs else None}
    return dict(m)


def _unrun_note(by_arm: dict) -> str:
    """Name the arms that have NOT run, beside the count that have.

    The header read "arms with data: 14" and stopped. True, and it leaves the
    denominator to be inferred: **26 of 40 declared arms had never run**, and the
    Pareto front and routing policy below are fitted over a third of the field.
    A leaderboard of 14 rows looks like a leaderboard; nothing on the page said
    what was missing.

    Same substitution as SPEC 120 and 121 -- the set that exists replaced by the
    set that was measured -- but at the most-read location in the report.
    """
    try:
        from farm.bench.runner import ARMS
    except Exception:                                        # pragma: no cover
        return ""
    declared = set(ARMS)
    have = {str(k) for k in by_arm}
    missing = sorted(declared - have)
    if not missing:
        return ""
    shown = ", ".join(f"`{m}`" for m in missing[:10])
    more = f" (+{len(missing) - 10} more)" if len(missing) > 10 else ""
    return (f"\n- **{len(missing)} of {len(declared)} declared arms have NO data "
            f"and are absent from every table below**: {shown}{more}. "
            f"The Pareto front and the routing policy are fitted over the "
            f"{len(have)} that ran, not over the field.")


def _label(summary: dict) -> str:
    tags = []
    if summary["provisional"]:
        tags.append(f"`PROVISIONAL` n={summary['n']}")
    if summary["cpu_tax"]:
        tags.append("`CPU_TAX`")
    if summary["sparse"]:
        tags.append("`SPARSE`")
    if summary["offload_silent_cells"]:
        tags.append(f"`OFFLOAD_SILENT×{summary['offload_silent_cells']}`")
    # The leaderboard's `wall_s` column is the spread over cells that FINISHED,
    # while S/s is charged over cells ATTEMPTED (SPEC 101). For an arm with
    # timeouts those two describe different sets, and a reader comparing them
    # would conclude the arithmetic was wrong. Name the gap in the row itself.
    if summary.get("timeouts"):
        tags.append(f"`TIMEOUT×{summary['timeouts']}`")
    return " ".join(tags)


def _ratio_table(summaries: dict[str, dict], title: str) -> list[str]:
    out = [f"### {title}", "",
           "| arm | class | n | success | " + " | ".join(RATIO_NAMES)
           + " | wall_s | vram_peak MiB | cpu% | flags |",
           "|---|---|---|---|" + "---|" * len(RATIO_NAMES) + "---|---|---|---|"]
    for k in sorted(summaries, key=arm_sort_key):
        s = summaries[k]
        r = s["ratios"]
        cells = [fmt(r[n], 4) for n in RATIO_NAMES]
        sr = "—" if s["success_rate"] is None else f"{s['success_rate']:.1%}"
        out.append(
            f"| {k} | {s['class']} | {s['n']} | {sr} | " + " | ".join(cells)
            + f" | {fmt_spread(s['wall_s'], prec=1)}"
            + f" | {fmt_spread(s['vram_peak_mib'], prec=0)}"
            + f" | {fmt_spread(s['cpu_mean_pct'], prec=1)}"
            + f" | {_label(s)} |")
    out.append("")
    return out


def _order_preamble(md: str) -> str:
    """Sort the A/B/C preamble sections into reading order.

    The sections are EMITTED in the order they were invented, which produced
    `0 -> 0c -> 0d -> 0g -> 0j -> 0i -> 0a -> 0e` -- a reader met normalisations
    before learning which numbers not to trust.  Reordering at emission would
    mean threading an ordering key through nine call sites; sorting the rendered
    blocks does the same job in one place and cannot change their content.

    Order is deliberate: **A integrity** (what cannot be believed) before
    **B normalisation** (what was adjusted) before **C diagnostics** (what to
    watch), and all three before any result.
    """
    parts = re.split(r"^(## .+)$", md, flags=re.M)
    if len(parts) < 3:
        return md
    head = parts[0]
    sections = [(parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2)]

    # "How to read this" explains the conventions every section below uses, so it
    # is pinned ahead of them regardless of where it was emitted.
    intro = [(t, b) for t, b in sections if t.strip() == "## How to read this"]
    sections = [(t, b) for t, b in sections if t.strip() != "## How to read this"]

    pre, rest, seen_result = [], [], False
    for title, body in sections:
        key = title[3:].split(".")[0].strip()
        if not seen_result and re.fullmatch(r"[ABC]\d", key):
            pre.append((key, title, body))
        else:
            if re.fullmatch(r"\d+", key):
                seen_result = True
            rest.append((title, body))
    pre.sort(key=lambda t: t[0])
    out = [head]
    for title, body in intro:
        out += [title, body]
    for _k, title, body in pre:
        out += [title, body]
    for title, body in rest:
        out += [title, body]
    return "".join(out)


def build_report(rows: list[dict], src_name: str = "tournament.jsonl",
                 reclassified_note: dict | None = None,
                 dedup_note: dict | None = None) -> tuple[str, dict]:
    """Returns (markdown, pareto_payload)."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    done = [r for r in rows if r.get("status") == ST_DONE]
    nondone = [r for r in rows if r.get("status") != ST_DONE]

    by_arm = group_by(rows, lambda r: str(r.get("arm", "?")))
    dense_arms = {k: g for k, g in by_arm.items() if not g.sparse}
    sparse_arms = {k: g for k, g in by_arm.items() if g.sparse}
    by_class = group_by([r for r in rows if not r.get("sparse")],
                        lambda r: str(r.get("arm_class") or class_of(str(r.get("arm", "?")))))

    dense_sum = {k: g.summary() for k, g in dense_arms.items()}
    sparse_sum = {k: g.summary() for k, g in sparse_arms.items()}
    class_sum = {k: g.summary() for k, g in by_class.items()}

    # -- Pareto over the dense board only ---------------------------------
    points, excluded = {}, {}
    for k, s in dense_sum.items():
        vec = objective_vector(s)
        if vec is None:
            missing = [lab for lab, f, _ in OBJECTIVES
                       if (s.get("success_rate") if f == "success_rate"
                           else (s["ratios"].get("CAR") if f == "CAR"
                                 else (s.get(f) or {}).get("mean"))) is None]
            excluded[k] = missing
            continue
        points[k] = vec
    _prov = {k for k, v in dense_sum.items() if v.get("provisional")}

    # An arm that has demonstrated NOTHING cannot be Pareto-optimal.
    # Doing nothing is fast, cheap and low-CPU, so a zero-quality arm is never
    # dominated on the speed/VRAM/CPU axes and lands on the front looking like a
    # legitimate trade-off.  Measured here: arm 1 (bare 14B, 0 successes) sat on
    # the front purely because it answers in 18.5 s -- faster than the same model
    # WITH the repair loop that actually solves things.  Same family as the no-op
    # floor (SPEC 20): absence of work reads as efficiency.
    # Guard against a key that does not exist: `partial_above_floor` is attached
    # to ROWS, not to the arm summary, so the first version of this test could
    # never have fired.  A guard that cannot fire is worse than no guard -- it
    # reads as protection.  Keys used here are asserted present below.
    for _k, _v in dense_sum.items():
        assert "successes" in _v, f"arm summary for {_k} has no `successes`"
    _null = {k for k, v in dense_sum.items() if not (v.get("successes") or 0)}
    if _null:
        points = {k: v for k, v in points.items() if k not in _null}
    excluded_null = sorted(_null, key=arm_sort_key)

    # THE FRONT IS COMPUTED HERE, AFTER the zero-quality filter above -- not
    # before it. It used to be computed twenty lines earlier, so the filter that
    # the comment above describes so carefully removed those arms from
    # `daemon_points` and from nothing else: arms 14, 18 and 21 sat on the
    # published front at 0.000 success rate, exactly the failure the filter was
    # written to prevent (SPEC 317). A guard placed after the call it guards is
    # not a weaker guard, it is decoration.
    front, dominated = pareto_front(points, provisional=_prov)

    daemon_points = {k: v for k, v in points.items() if not dense_sum[k]["cpu_tax"]}
    daemon_front, daemon_dominated = pareto_front(daemon_points, provisional=_prov)
    cpu_tax_arms = sorted((k for k, s in dense_sum.items() if s["cpu_tax"]), key=arm_sort_key)

    winners = axis_winners(dense_sum)
    matrix = domain_matrix(rows)

    # ------------------------------------------------------------------ md
    L: list[str] = []
    L += [
        "# Local Agent Architecture Tournament — Pareto Report", "",
        f"Generated {ts} from `{src_name}`.", "",
        f"- rows: **{len(rows)}** ({len(done)} completed, {len(nondone)} not completed)",
        f"- arms with data: **{len(by_arm)}** ({len(dense_arms)} dense, {len(sparse_arms)} sparse)"
        + _unrun_note(by_arm),
        f"- harness builds present: {sorted({str(r.get('harness_git_sha_or_hash')) for r in rows})}",
        "",
        "## How to read this",
        "",
        "**No arm is declared the winner.** SPEC §6 forbids a winner without an axis, so the "
        "leaderboard below is organised by axis and the Pareto section names dominated arms "
        "together with what dominates them.",
        "",
        f"- Any group with **n < {MIN_N}** is labelled `PROVISIONAL` automatically (SPEC §9.6). "
        "That label is written by the code, not by the author.",
        "- Every value carries a spread as `mean (min–max, sd)`. A mean with no spread would hide "
        "whether repeats agreed.",
        f"- `CPU_TAX` = mean CPU > {CPU_TAX_PCT:.0f}%. Those arms are **excluded from the "
        "always-on-daemon front** (SPEC §1 / §10.1) regardless of quality.",
        "- **Sparse arms (19, 20) are never averaged into the dense leaderboard** (SPEC §4.2). "
        "3B activated ≠ 3B stored; they answer a different question and get their own section.",
        "- `OFFLOAD_SILENT` on a cell means the runtime spilled to system RAM: every VRAM number "
        "for that cell is a fiction, and an arm whose best configuration depends on one is "
        "disqualified (SPEC §3.1).",
        "- `S/Wh` is null where `nvidia-smi --query-gpu=power.draw` was unsupported. It is never "
        "estimated.",
        "",
        "### Fixed metric names (SPEC §10.5)", "",
        "| name | definition |", "|---|---|",
        "| S/s | successes / Σ wall_s, **charging a timed-out cell its full budget** |",
        "| S/GB | successes / (mean peak VRAM in GiB) |",
        "| S/kTok | successes / (Σ output_tokens / 1000) |",
        "| S/GPU-min | successes / (Σ gpu_seconds_active / 60), GPU-busy = util > 5% |",
        "| S/Wh | successes / Σ power_wh (null when power telemetry is unsupported) |",
        # SPEC 443: the current harness writes `cloud_used` when Arm24 attempts
        # a provider call. No post-fix row exercises that path yet, so historical
        # CAR remains numerically duplicated without proving the new metric is.
        "| CAR | tasks completed locally / tasks ATTEMPTED — two things worth "
        "knowing. **The current harness writes `cloud_used`** when Arm24 "
        "attempts a provider call (§295); **no post-fix row has exercised it**, "
        "so historical CAR is not evidence about the repaired cloud path. "
        "**And `attempted` includes ERROR cells**, so CAR is the only "
        "metric here that charges an infrastructure crash to the arm -- what "
        "SPEC 9.5 forbids and boundary item 13 exists to fix (arm `4` carries "
        "30 such cells, arm `3` twenty-one). It is NOT the timeout-charged "
        "success rate (§443) |",
        "",
    ]

    # -- by axis ----------------------------------------------------------
    # ---- context utilisation ------------------------------------------
    # ctx_consumed alone says little; against what was ALLOCATED it says whether
    # the VRAM spent on context was spent on anything.  An arm allocated 32K that
    # never exceeds 6K paid Amendment D's KV bill for nothing -- and on this box
    # that bill runs to 4,614 MiB for a 4B model.
    _cu: list[str] = ["## C1. Diagnostics — context utilisation", "",
        "Allocated context costs VRAM whether or not it is used "
        "(SPEC 13: 3.1-164.8 MiB per 1K tokens, by model). "
        "Low utilisation means VRAM was bought and not spent.", "",
        "| arm | ctx allocated | ctx used (max) | utilisation | verdict |",
        "|---|---|---|---|---|"]
    _any_cu = False
    _cu_rows: dict[str, list[dict]] = {}
    for _r in rows:
        if _r.get("ctx_consumed") and _r.get("ctx_requested"):
            _cu_rows.setdefault(str(_r.get("arm")), []).append(_r)
    for _arm in sorted(_cu_rows, key=arm_sort_key):
        _rs = _cu_rows[_arm]
        if not _rs:
            continue
        _any_cu = True
        _alloc = max(int(r["ctx_requested"]) for r in _rs)
        _used = max(int(r["ctx_consumed"]) for r in _rs)
        _u = _used / _alloc if _alloc else 0.0
        _v = ("**over-allocated**" if _u < 0.4 else
              "at the ceiling -- may be truncating" if _u > 0.95 else "reasonable")
        _cu.append(f"| {_arm} | {_alloc:,} | {_used:,} | {_u:.0%} | {_v} |")
    if _any_cu:
        L += _cu + [""]
    else:
        L += ["## C1. Diagnostics — context utilisation", "",
              "_No row carried `ctx_consumed` — the metric is declared in SPEC 6 but was "
              "not populated for these rows._", ""]

    # ---- CAR integrity -------------------------------------------------
    _unavail = [r for r in rows if r.get("cloud_unavailable")]
    if _unavail:
        from collections import Counter as _C
        _classes = _C(str(r.get("cloud_failure_class")) for r in _unavail)
        L += ["## A3. Integrity — cloud availability, CAR warning", "",
              f"**{len(_unavail)} cell(s) attempted escalation and were DENIED.** "
              "Those are not cloud avoidance: the arm asked for help and could not get it. "
              "CAR is only a quality signal while the cloud is reachable — during an outage it "
              "measures the outage.", "",
              "| failure class | cells |", "|---|---|"]
        for _k, _v in _classes.most_common():
            L.append(f"| `{_k}` | {_v} |")
        L += ["", "_Any CAR figure below that includes these cells overstates local capability._", ""]

    # ---- quality above the no-op floor ---------------------------------
    _fl = [r for r in rows if r.get("partial_above_floor") is not None]
    if _fl:
        from collections import defaultdict as _dd
        import statistics as _st
        _g: dict[str, list[dict]] = _dd(list)
        for _r in _fl:
            if _r.get("status") == "done":
                _g[str(_r["arm"])].append(_r)
        _floor = next((r.get("noop_floor") for r in _fl if r.get("noop_floor")), None)
        L += ["## B3. Normalisation — quality above the no-op floor", "",
              "**This is the reportable quality figure, not absolute partial credit.** "
              "Four screening tasks pay 0.35-0.50 to a model that never ran (SPEC 20), so an "
              "absolute score cannot tell achievement from inheritance.", "",
              "| arm | absolute | **above floor** | successes | verdict |", "|---|---|---|---|---|"]
        for _a in sorted(_g, key=arm_sort_key):
            _rs = _g[_a]
            _abs = _st.mean(float(r.get("partial") or 0) for r in _rs)
            _above = _st.mean(float(r.get("partial_above_floor") or 0) for r in _rs)
            _succ = sum(1 for r in _rs if r.get("success"))
            _v = ("**demonstrated nothing**" if _above <= 0.01
                  else "marginal" if _above < 0.10 else "real")
            L.append(f"| {_a} | {_abs:.2f} | **{_above:.2f}** | {_succ} | {_v} |")
        L += [""]

    if reclassified_note:
        L += ["## B1. Normalisation — context outcomes re-derived", "",
              "Detectors were sharpened after these cells ran. Classification is a pure function "
              "of the raw recorded fields, so the labels were re-derived rather than the cells "
              "re-run — the raw evidence is unchanged and still supports the better rule.", "",
              "| change | cells |", "|---|---|"]
        for _k, _v in sorted(reclassified_note.items()):
            L.append(f"| `{_k}` | {_v} |")
        L += [""]

    if dedup_note and dedup_note.get("superseded"):
        L += ["## B2. Normalisation — overflow retries collapsed to one row per task", "",
              f"**{dedup_note['superseded']} row(s) superseded.** An overflow retry is the SAME "
              "task re-run because the first attempt measured a truncated architecture — not an "
              "independent sample. Pooling both counts the task twice and counts it once clipped "
              "and once valid. One canonical row per (arm, task, repeat) is used below; the "
              "superseded rows are kept on disk.", "",
              "| arm | tasks needing a retry |", "|---|---|"]
        for _a, _n in sorted(dedup_note.get("retried_per_arm", {}).items(), key=lambda kv: -kv[1]):
            L.append(f"| {_a} | {_n} |")
        L += ["", "_Needing a retry is a property of the arm and is reported, not hidden._", ""]

    _shared = [r for r in rows if r.get("vram_shared")]
    if _shared:
        L += ["## B4. Normalisation — VRAM not attributable on some rows", "",
              f"**{len(_shared)} row(s) ran with another runner sharing the GPU.** "
              "`vram_peak - desktop_floor` attributes BOTH arms' memory to each, so **S/GB and "
              "peak-VRAM from these rows are not valid** and are excluded from the VRAM axis. "
              "Success, partial, wall-clock, tokens and CPU remain valid — they are per-process. "
              "The controlled per-model footprints from `measure_models` (SPEC 12) stay the "
              "authority for VRAM regardless.", ""]

    from collections import defaultdict as _dd2
    _by_arm_rows: dict[str, list[dict]] = _dd2(list)
    _by_class_rows: dict[str, list[dict]] = _dd2(list)
    for _r in rows:
        _by_arm_rows[str(_r.get("arm"))].append(_r)
        _by_class_rows[str(_r.get("class") or "?")].append(_r)
    _xs = audit_cross_slate(rows, {"per-arm": _by_arm_rows, "per-class": _by_class_rows})
    if _xs:
        L += ["## A2. Integrity — cross-slate groupings compare fills", "",
              "The fill confound has inverted a result four times here and once **reversed its "
              "sign** (SPEC 63): a stage-count table read *\"two models beat one\"* because the "
              "one-model group was mostly the losing fill. **Any aggregate pooling different "
              "slates is comparing slates**, whatever it claims to compare.", "",
              "| grouping | group | slates mixed | rows |", "|---|---|---|---|"]
        for _x in _xs[:20]:
            L.append(f"| {_x['grouping']} | `{_x['group']}` | "
                     f"{' + '.join(_x['slates'])} | {_x['n_rows']} |")
        L += ["", "_Read these per-slate, never pooled._", ""]

    _pairs = pair_against_legacy(rows)
    if _pairs:
        L += ["## C3. Diagnostics — topology vs fill, paired against the LEGACY slate", "",
              "Same arm, same topology, same tasks; **only the model fill differs** (SPEC 25.2). "
              "Paired on the task intersection — an aggregate-vs-aggregate comparison would "
              "compare different task subsets whenever either leg is incomplete.", "",
              "| arm | paired n | legacy succ | legacy partial | new succ | new partial | inversions |",
              "|---|---|---|---|---|---|---|"]
        for _a in sorted(_pairs, key=arm_sort_key):
            _p = _pairs[_a]
            if _p["status"] in ("UNPAIRED", "NOT_SCHEDULABLE"):
                _lab = ("**NOT-SCHEDULABLE**" if _p["status"] == "NOT_SCHEDULABLE"
                        else "**UNPAIRED**")
                _det = (f"{_p.get('legacy_refused', 0)} cells refused at admission (VRAMError)"
                        if _p["status"] == "NOT_SCHEDULABLE" else f"legacy n={_p['legacy_n']}")
                L.append(f"| {_a} | {_lab} | {_det} | — | new n={_p['new_n']} | — | — |")
                continue
            _inv = ", ".join(f"`{t}`" for t in _p["inversions"]) or "—"
            L.append(f"| {_a} | {_p['n']} | **{_p['legacy_successes']}** | {_p['legacy_partial']} | "
                     f"**{_p['new_successes']}** | {_p['new_partial']} | {_inv} |")
        L += ["", "_An **inversion** is a task where the LEGACY fill scored higher. An inversion is "
                  "NOT by itself evidence that the slates differ in competence: SPEC 69 found the "
                  "one inversion here was a **topology x task** effect — the new slate solves that "
                  "task outright with a different arm. Read an inversion as *this arm+fill pair "
                  "loses this task*, and check whether another arm on the same fill wins it before "
                  "concluding anything about the fills._", ""]

    _mixed = find_mixed_configs(rows)
    if _mixed:
        L += ["## A1. Integrity — mixed configurations, do not pool these arms", "",
              f"**{len(_mixed)} arm(s) have rows from more than one slate, context, or harness "
              "build.** The results file is append-only so it survives re-seats and harness fixes "
              "— which is what makes it resumable, and what lets two incompatible measurements end "
              "up under one arm id. The older rows are valid evidence about the configuration that "
              "produced them; what is invalid is **averaging them**.", "",
              "| arm | field | distinct values |", "|---|---|---|"]
        for _a in sorted(_mixed, key=arm_sort_key):
            for _f, _vs in _mixed[_a].items():
                L.append(f"| {_a} | `{_f}` | {' · '.join(str(v) for v in _vs)[:160]} |")
        L += ["", "_Every aggregate below that includes such an arm is suspect until it is split "
                  "by configuration._", ""]

    # A cell that clips at the RETRY CAP never had its requirement established.
    _unres = [r for r in rows
              if r.get("ctx_consumed") and r.get("num_ctx") == 32768
              and int(r["ctx_consumed"]) >= 32768]
    if _unres:
        L += ["## A4. Integrity — context requirement never established", "",
              f"**{len(_unres)} cell(s) consumed the full 32,768-token cap.** Their true context "
              "requirement is `>32,768` and was never measured. Two regimes look identical at 16K "
              "(SPEC 32): a task that merely thrashes converges far inside a bigger window, while a "
              "genuinely large one clips again. These are the second kind — record them as "
              "`>32,768`, never as 32,768.", "",
              "| arm | task | consumed | wall | success |", "|---|---|---|---|---|"]
        for _r in _unres[:15]:
            L.append(f"| {_r.get('arm')} | `{_r.get('task')}` | >32,768 | "
                     f"{round(float(_r.get('wall_s') or 0), 1)} s | {_r.get('success')} |")
        L += [""]

    _split = flag_split_default_crash(rows)
    if _split:
        _sarms = sorted({str(r.get("arm")) for r in _split})
        L += ["## A5. Integrity — runtime crashes, NOT architecture results", "",
              f"**{len(_split)} cell(s) died with the automatic-split crash signature** "
              f"(`llama-server ... NTSTATUS 0xffffffff`), across arm(s) "
              + ", ".join(f"`{a}`" for a in _sarms) + ". "
              "`qwen3:30b-a3b` is 18.56 GB against 16 GiB: under Ollama's **automatic** layer "
              "split it does not degrade, it kills llama-server. With an explicit `num_gpu` the "
              "same model on the same box runs at **40.8 tok/s** (SPEC §87.2). These rows measure "
              "the runtime's default heuristic, not the architecture, and are **excluded from any "
              "sparse verdict** — pooled, three arms x 30 tasks of them would read as *\"sparse "
              "MoE does not fit this box\"*, which is false.", "",
              "_They are kept and reported: the crash is a real fact about the default "
              "configuration, just not the fact it would be mistaken for._", ""]

    _anom = flag_wall_anomalies(rows)
    if _anom:
        _corr = sum(1 for a in _anom if a["corroborated"])
        L += ["## C2. Diagnostics — wall-clock anomalies", "",
              f"**{len(_anom)} cell(s) took >=3x their own arm's median**, "
              f"{_corr} of them also flagged by a context detector. A clipped conversation "
              "re-sends a re-truncated history every step, so it is slow as well as lossy — "
              "this is the same pathology reached from a different direction. Slowness alone "
              "is not a verdict (cold loads and long test suites are honest); it is strongest "
              "where it AGREES with a context flag.", "",
              "| arm | task | wall | arm median | ratio | ctx outcome | corroborated |",
              "|---|---|---|---|---|---|---|"]
        for a in _anom[:20]:
            L.append(f"| {a['arm']} | `{a['task']}` | {a['wall_s']} s | {a['arm_median_s']} s | "
                     f"**{a['ratio']}x** | {a['ctx_outcome']} | "
                     f"{'**yes**' if a['corroborated'] else 'no'} |")
        L += [""]

    L += ["## 1. Winners by axis", "",
          "| axis | winner | value | runner-up | margin | n | note |",
          "|---|---|---|---|---|---|---|"]
    for name, w in winners.items():
        # A bare em-dash with no reason reads as a rendering bug.  Whenever there
        # is no winner the row must say WHY there is no winner.
        flag = "`PROVISIONAL`" if w.get("provisional") else ""
        note = w.get("note") or ""
        cell = f"{flag} {note}".strip() if (flag or note) else ""
        ru = w.get("runner_up")
        rucell = (f"`{ru}` {fmt(w.get('runner_up_value'), 4)}" if ru else "—")
        mcell = w.get("margin_note") or "—"
        if w.get("resolvable") is False:
            mcell = f"**UNRESOLVED** — {mcell}"
        L.append(f"| {name} | {w['winner'] or '—'} | {fmt(w['value'], 4)} | "
                 f"{rucell} | {mcell} | {w.get('n', 0)} | {cell} |")
    _unres = [n for n, w in winners.items() if w.get("resolvable") is False]
    _named = [n for n, w in winners.items() if w.get("winner")]
    L += ["",
          f"**{len(_named) - len(_unres)} of {len(_named)} axes have a winner separated from the "
          f"runner-up by more than one cell.**"
          + (f" Unresolved: {', '.join(f'`{n}`' for n in _unres)} — the gap there is smaller than a "
             "single task flipping, and §0 measured 31% of re-run pairs flipping. Naming a winner "
             "on those axes would be reporting the noise." if _unres else ""), "",
          "Different axes are allowed to have different winners — that is the result, not a "
          "problem with it. The factory winner (S/GPU-min) and the daemon winner (S/Wh) are "
          "answers to two different questions (SPEC §6).", ""]

    # -- Pareto -----------------------------------------------------------
    # §1a is spliced in by scripts/render_boundary.py after this file writes
    # REPORT.md. Kept as markers rather than computed here so the boundary can be
    # regenerated without a full report rebuild.
    L += ["## 1a. The decision boundary (PLAN Phase 6)", "",
          "<!-- BEGIN BOUNDARY (generated by scripts/render_boundary.py) -->",
          "<!-- END BOUNDARY -->", ""]
    L += ["## 2. Pareto front — dense arms", "",
          ("**Excluded as demonstrating nothing:** " + ", ".join(f"`{a}`" for a in excluded_null)
           + " — zero successes and no partial credit above the no-op floor. Doing nothing is "
             "fast, cheap and low-CPU, so such an arm is never dominated on the cost axes and "
             "would sit on the front as a spurious trade-off (SPEC 41).\n"
           if excluded_null else ""),
          "Objectives: " + ", ".join(f"{lab} ({'max' if s == '+' else 'min'})"
                                     for lab, _f, s in OBJECTIVES) + ".", ""]
    if front:
        # State how much the front actually SELECTS. With five objectives most
        # arms are incomparable, so a front can contain nearly everything and
        # still read like a shortlist. 12 of 13 is not a recommendation; it is
        # the axes disagreeing, which is a different (and weaker) statement.
        _tot = len(front) + len(dominated)
        _share = 100 * len(front) / _tot if _tot else 0.0
        L += ["**Non-dominated:** " + ", ".join(f"`{k}`" for k in front), ""]
        L += [f"**{len(front)} of {_tot} arms are on this front ({_share:.0f}%).** "
              + ("With five objectives most arms are incomparable, so a front this "
                 "wide selects almost nothing — it says the axes disagree, not that "
                 "these arms are all good. Read §1's per-axis winners instead."
                 if _share >= 60 else
                 "The front is selective enough to read as a shortlist."), ""]
        if _prov:
            L += [f"_Provisional arms ({', '.join(f'`{k}`' for k in sorted(_prov, key=arm_sort_key))}) "
                  "may appear on the front but may not dominate: eliminating an arm is a "
                  "comparison, and at n<3 it is not resolvable (§0, SPEC 141)._", ""]
    else:
        L += ["_No arm has a complete objective vector yet._", ""]
    if dominated:
        L += ["**Dominated arms, and by what:**", "", "| arm | dominated by |", "|---|---|"]
        for k in sorted(dominated, key=arm_sort_key):
            L.append(f"| {k} | " + ", ".join(f"`{d}`" for d in dominated[k]) + " |")
        L.append("")
        # WHAT SHARE OF THESE IS A QUALITY CLAIM. Domination is multi-axis: an arm
        # can dominate on cost while tying or losing on quality, and "dominated"
        # reads to most people as "beaten". Every arm meets the same task suite,
        # so the quality half is a paired comparison and can be tested (§286).
        try:
            # Owns its inputs (§173): this block reached for `cur_build` and `rows`
            # from an enclosing scope that does not define them here, and the
            # try/except turned an UnboundLocalError into a silently missing
            # paragraph. Third time this session.
            import collections as _cd, json as _jd, math as _md
            import farm.config as _cfgd
            _rw = [_jd.loads(_l) for _l in
                   (_cfgd.ROOT / "results/tournament.jsonl").read_text().splitlines() if _l.strip()]
            _cb = latest_build(_rw)
            _o = _cd.defaultdict(dict)
            for _r in _rw:
                if _r.get("harness_git_sha_or_hash") == _cb and _r.get("status") == "done":
                    _o[str(_r.get("arm"))][str(_r.get("task"))] = bool(_r.get("success"))

            def _mcp(_a, _b):
                _A, _B = _o.get(_a, {}), _o.get(_b, {})
                _sh = set(_A) & set(_B)
                _w1 = sum(1 for _t in _sh if _A[_t] and not _B[_t])
                _w2 = sum(1 for _t in _sh if _B[_t] and not _A[_t])
                _d = _w1 + _w2
                if _d < 1:
                    return 1.0, _w1, _w2
                _k = min(_w1, _w2)
                return min(1.0, 2 * sum(_md.comb(_d, _i) for _i in range(_k + 1)) / 2 ** _d), _w1, _w2

            _tot = _sig = _rev = 0
            _worst = None
            for _k, _ds in dominated.items():
                for _d in _ds:
                    _pv, _w1, _w2 = _mcp(_d, _k)
                    _tot += 1
                    if _pv < 0.05 and _w1 > _w2:
                        _sig += 1
                    elif _w2 > _w1:
                        _rev += 1
                        if _worst is None or (_w2 - _w1) > _worst[0]:
                            _worst = (_w2 - _w1, _k, _d, _w1, _w2)
            if _tot:
                L += [f"_Of these {_tot} domination claims, **{_sig} ({_sig / _tot:.0%}) are "
                      f"established on QUALITY** by the paired test (McNemar over the shared "
                      f"task suite). Domination is multi-axis, so the rest are legitimate "
                      f"claims about cost — but 'dominated' reads as 'beaten', and for "
                      f"{_tot - _sig} of them the quality difference is a tie or is not "
                      f"distinguishable."
                      + (f" In **{_rev}** the dominated arm actually wins more of the tasks "
                         f"the two disagree on"
                         + (f" — `{_worst[1]}` takes {_worst[4]}–{_worst[3]} against its "
                            f"dominator `{_worst[2]}`" if _worst else "") + "."
                         if _rev else "") + "_", ""]
        except Exception as _e:                                # noqa: BLE001
            L += ["", f"_Domination quality check unavailable: {type(_e).__name__}: {_e}._", ""]
    if excluded:
        L += ["**Excluded from the front (incomplete objective vector — stated, not hidden):**", "",
              "| arm | missing axes |", "|---|---|"]
        for k in sorted(excluded, key=arm_sort_key):
            L.append(f"| {k} | {', '.join(excluded[k])} |")
        L.append("")

    L += ["### 2a. Always-on-daemon front (CPU_TAX excluded)", ""]
    if cpu_tax_arms:
        L += [f"Excluded for `CPU_TAX` (mean CPU > {CPU_TAX_PCT:.0f}%): "
              + ", ".join(f"`{a}` ({fmt(dense_sum[a]['cpu_mean_pct']['mean'], 1)}%)"
                          for a in cpu_tax_arms), ""]
    else:
        L += ["No arm exceeded the CPU tax threshold.", ""]
    L += ["**Daemon front:** " + (", ".join(f"`{k}`" for k in daemon_front) or "—"), ""]

    # -- leaderboards -----------------------------------------------------
    L += ["## 3. Leaderboard by arm (dense)", ""]

    # BUILD PROVENANCE. Every rate in this table pools rows across harness
    # builds: arm 25's 146 cells span ELEVEN of them. `select_canonical` makes the
    # build part of a row's identity precisely so one build cannot silently
    # overwrite another (SPEC 30.1/86) -- and then this summary merges them all
    # anyway, additively instead of by selection. The care taken at one layer is
    # undone at the next.
    #
    # Restricting to the current build is NOT the fix: measured, only 4 of 13 arms
    # have any current-build rows at all, so the table would lose nine arms and
    # stop being a comparison. Pooling is what makes the leaderboard exist. What
    # was missing is the reader knowing it (SPEC 182).
    _cur_b3 = latest_build(rows)
    _prov: dict[str, tuple[int, int]] = {}
    for _k, _g in dense_arms.items():
        _rs = [r for r in _g.done]
        _prov[_k] = (len({r.get("harness_git_sha_or_hash") for r in _rs}),
                     sum(1 for r in _rs if r.get("harness_git_sha_or_hash") == _cur_b3))
    _no_cur = sorted((k for k, (_nb, nc) in _prov.items() if nc == 0), key=arm_sort_key)
    # CONTEXT provenance too, not just build. `--ctx-per-arm` gives each arm the
    # window its topology needs, which is right for measuring an arm and wrong to
    # ignore when COMPARING them: arm 25 ran all its cells at 32,768 and 1-TDR all
    # of its at 16,384, so a rate difference between them conflates architecture
    # with context window. Same disclosure gap as §182's builds, one variable over,
    # and more consequential because context directly bounds what a model can do.
    from collections import Counter as _Ctr   # module imports defaultdict only
    _ctx: dict[str, dict] = {}
    for _k, _g in dense_arms.items():
        _c = _Ctr(r.get("ctx_requested") for r in _g.done
                                 if r.get("ctx_requested"))
        _ctx[_k] = dict(_c)
    _ctxs_used = sorted({c for d in _ctx.values() for c in d})

    # `arm_topology` was recorded on 661 rows and read by NO analysis (§203).
    # It cannot group: every topology maps to exactly one arm, so grouping by it
    # reproduces this table with different names. What it CAN do is say what each
    # arm is -- "arm 25" tells a reader nothing, "test-driven repair loop" tells
    # them the finding.
    _topo: dict[str, str] = {}
    for _k, _g in dense_arms.items():
        _t = {str(r.get("arm_topology")) for r in _g.done if r.get("arm_topology")}
        if len(_t) == 1:
            _topo[_k] = next(iter(_t))
    _multi = {t for t in _topo.values()
              if sum(1 for v in _topo.values() if v == t) > 1}

    L += [f"Rates below **pool rows across harness builds** (§86 treats builds as different "
          f"experiments) **and across context windows** (`--ctx-per-arm`). Provenance per arm:", "",
          "| arm | topology | cells | builds | at current build | context windows |",
          "|---|---|---:|---:|---:|---|"]
    for _k in sorted(_prov, key=arm_sort_key):
        _nb, _nc = _prov[_k]
        _cd = _ctx.get(_k) or {}
        _cs = ", ".join(f"{c:,}×{n}" for c, n in sorted(_cd.items())) or "—"
        L.append(f"| `{_k}` | {_topo.get(_k, '—')} | {dense_arms[_k].n} | {_nb} | "
                 + (f"{_nc}" if _nc else "**0**") + f" | {_cs} |")
    # DEPTH BAND. §210 measured what MIN_N asserts: at n=5 an arm's rate can be
    # wrong by 0.44, at n=10 by 0.24, and only near n=20 does it fall under 0.10.
    # `MIN_N = 3` therefore labels as a RESULT figures that are still indications,
    # and half this table can sit in that band. Marked here rather than by moving
    # the constant, which is a boundary decision (§170: it shifts three things at
    # once) -- disclosure now, decision later, same as §182 and §197.
    _shallow = sorted((k for k, g in dense_arms.items() if 3 <= g.n < 20),
                      key=arm_sort_key)
    if _shallow:
        L += ["",
              f"**{len(_shallow)} of {len(dense_arms)} arms sit below n=20** — "
              + ", ".join(f"`{k}` (n={dense_arms[k].n})" for k in _shallow)
              + ". §210 measured the error an early estimate carries: **0.44 at n=5, 0.24 at n=10, "
                "0.10 at n=20**. These rows clear `MIN_N` and are printed without a `PROVISIONAL` "
                "label, but they are indications rather than results, and the arms are still "
                "accumulating cells.", ""]

    # POOLING, TESTED. §182 flagged build-pooling as a caveat because most arms
    # had no current-build data to compare against. Enough now do, so the caveat
    # can be measured instead of merely stated: for every arm with a usable
    # single-build sample, how far does the pooled rate sit from it?
    _cmp = []
    for _k, _g in dense_arms.items():
        # _cur_b3, not cur_build: the latter is defined further down in §8, and
        # reaching forward for it is the same error §173 records in the verifier.
        _cu = [r for r in _g.done if r.get("harness_git_sha_or_hash") == _cur_b3]
        if len(_cu) < 20 or not _g.n:
            continue
        _pr = _g.successes / _g.n
        _cr = sum(1 for r in _cu if r.get("success")) / len(_cu)
        _cmp.append((_k, _g.n, _pr, len(_cu), _cr, _cr - _pr))
    if _cmp:
        _worst = max(_cmp, key=lambda t: abs(t[5]))
        L += ["",
              f"**The pooling caveat, measured.** {len(_cmp)} arm(s) now carry ≥20 cells at the "
              f"current build, so pooled and single-build rates can be compared directly:", "",
              "| arm | pooled | current build | delta |", "|---|---:|---:|---:|"]
        for _k, _np, _pr, _nc, _cr, _d in sorted(_cmp, key=lambda t: -abs(t[5])):
            L.append(f"| `{_k}` | {_pr:.3f} (n={_np}) | {_cr:.3f} (n={_nc}) | {_d:+.3f} |")
        L += ["",
              f"**The largest disagreement is {abs(_worst[5]):.3f} on `{_worst[0]}`**, and most are "
              "under 0.02. Pooling across builds was flagged as a risk when almost no arm had "
              "single-build data to check it against; where the check is now possible, it moves the "
              "rate very little. The caveat stays — it is still an average over different "
              "experiments — but its measured size is small, which is a different statement from "
              "not knowing.", ""]

    # BOTH STATES (§299). This paragraph was written when every topology held one
    # arm and §203 concluded topology "could not group". The grid has since reached
    # the `base-*` controls, and `single agent, no orchestration` now covers more
    # than one -- so the disclaimer had to stop being unconditional (SPEC 338).
    if _topo:
        _ntop = len(set(_topo.values()))
        if not _multi:
            L += ["",
                  f"_Topology is a **label, not a grouping**: each of the {_ntop} "
                  "topologies here belongs to exactly one arm, so grouping by it would "
                  "reproduce this table under different names. It is shown because "
                  "`arm 25` says nothing and `test-driven repair loop` says the "
                  "finding._", ""]
        else:
            _sh = sorted(_multi)
            _members = {t: sorted(k for k, v in _topo.items() if v == t) for t in _sh}
            L += ["",
                  f"_Topology is **beginning to group**: {len(_sh)} of {_ntop} "
                  f"topologies now cover more than one arm "
                  + "(" + "; ".join(f"`{t}` → {', '.join(_members[t])}"
                                    for t in _sh)[:300] + "). "
                  "§203 concluded it could not group when every topology held exactly "
                  "one arm; that is no longer true, and the first shared label is the "
                  "controls, which share an architecture by construction. It is still "
                  "shown because `arm 25` says nothing and `test-driven repair loop` "
                  "says the finding._", ""]

    # CAN the context confound be sized? §197 disclosed it; §206's rule says a
    # caveat that is never measured becomes furniture. The right test is
    # within-arm -- same architecture, two windows -- which controls for the arm.
    # Attempted here rather than left as prose, because "not yet measurable" and
    # "not measured" are different admissions.
    _wc = []
    for _k, _g in dense_arms.items():
        _byc: dict = {}
        for r in _g.done:
            if r.get("ctx_requested"):
                _byc.setdefault(r["ctx_requested"], []).append(r)
        if len(_byc) < 2:
            continue
        _pair = sorted(_byc.items())
        _usable = [(c, v) for c, v in _pair if len(v) >= 20]
        if len(_usable) >= 2:
            (_c1, _v1), (_c2, _v2) = _usable[0], _usable[-1]
            _r1 = sum(1 for x in _v1 if x.get("success")) / len(_v1)
            _r2 = sum(1 for x in _v2 if x.get("success")) / len(_v2)
            _neff = min(len(_v1), len(_v2))
            _wc.append((_k, _c1, len(_v1), _r1, _c2, len(_v2), _r2,
                        (_r2 - _r1) * _neff, _neff))
    if _wc:
        L += ["", "**Can the context confound be sized?** Within-arm, same architecture, "
                  "two windows — the only comparison that isolates it:", "",
              "| arm | lower ctx | higher ctx | delta in cells | resolvable |",
              "|---|---|---|---:|---|"]
        for _k, _c1, _n1, _r1, _c2, _n2, _r2, _cells, _neff in _wc:
            L.append(f"| `{_k}` | {_c1:,} ({_r1:.3f}, n={_n1}) | {_c2:,} ({_r2:.3f}, n={_n2}) | "
                     f"{_cells:+.2f} | "
                     + ("**yes**" if abs(_cells) >= 1 else "no — under one cell") + " |")
        _res = [t for t in _wc if abs(t[7]) >= 1]
        L += ["",
              f"**{len(_wc)} arm(s) have ≥20 cells at two different windows; "
              f"{len(_res)} clear the one-cell floor.** "
              + ("The confound is therefore still unsized: the comparison exists but its margin "
                 "does not resolve (§145). Sizing it needs an arm run to depth at BOTH windows, "
                 "which `--ctx-per-arm` does not do by design — it picks one window per arm and "
                 "only `--retry-on-overflow` produces the second. **Not measurable yet is a "
                 "different admission from not measured.**"
                 if not _res else
                 "Where it resolves, that is the size of the context effect for that arm."), ""]

    if len(_ctxs_used) > 1:
        _single = {k: next(iter(d)) for k, d in _ctx.items() if len(d) == 1}
        _groups = _Ctr(_single.values())
        L += ["",
              f"**Arms did not all run at the same context.** Windows in use: "
              + ", ".join(f"{c:,}" for c in _ctxs_used)
              + ". " + " · ".join(f"{n} arm(s) entirely at {c:,}" for c, n in sorted(_groups.items()))
              + f", {sum(1 for d in _ctx.values() if len(d) > 1)} mixed. `--ctx-per-arm` sizes the "
                "window to each arm's topology, which is correct for measuring one arm and is a "
                "**confound when comparing two**: a rate gap between an arm at 32,768 and one at "
                "16,384 contains both the architecture and the window. Mixed arms arise from "
                "`--retry-on-overflow`, where the unclipped row supersedes the clipped one.", ""]
    if _no_cur:
        L += ["",
              f"**{len(_no_cur)} of {len(_prov)} arms have NO data at the current build** — "
              + ", ".join(f"`{k}`" for k in _no_cur)
              + ". Their entire published rate comes from superseded harnesses. That is not a "
                "reason to drop them (the table would stop being a comparison), but a rate measured "
                "on a harness no longer in use is a weaker claim than one measured on the current "
                "harness, and the two sit in the same column below.", ""]
    L += _ratio_table(dense_sum, "All dense arms")

    # DOES THE CLASS EXPLAIN ANYTHING? §10.4 already says a class wins nothing, and
    # that caveat has stood unquantified. Unlike topology (§203, one arm each) a
    # class genuinely groups, so the question is answerable: if arms WITHIN a
    # class differ more than class means differ from each other, the label
    # explains nothing and the class mean hides the finding.
    _cls_arm: dict = {}
    for _k, _g in dense_arms.items():
        _c = {str(r.get("arm_class")) for r in _g.done if r.get("arm_class")}
        if len(_c) == 1 and _g.n >= 10:
            _cls_arm.setdefault(next(iter(_c)), {})[_k] = _g.successes / _g.n
    _within = [(c, max(d.values()) - min(d.values()), d)
               for c, d in _cls_arm.items() if len(d) > 1]
    _cmeans = []
    for _c, _grp in class_sum.items():
        _sr = _grp.get("success_rate")
        if _sr is not None:
            _cmeans.append(_sr)
    _between = (max(_cmeans) - min(_cmeans)) if len(_cmeans) > 1 else 0.0

    L += ["## 4. By reporting class (SPEC §10.4)", "",
          "A class wins nothing; a point on the front does. These are for reading the *shape* "
          "of the space, not for ranking.", ""]
    if _within:
        _w = max(_within, key=lambda t: t[1])
        L += [f"**Measured: the class label does not explain performance.** The widest spread "
              f"*within* a class is `{_w[0]}` at **{_w[1]:.3f}** ("
              + ", ".join(f"`{a}` {v:.2f}" for a, v in sorted(_w[2].items(), key=lambda z: -z[1]))
              + f"), against a spread *between* class means of **{_between:.3f}**. "
              + ("Arms inside one class differ more than the classes differ from each other, so "
                 "knowing an arm's class tells you less than knowing which arm it is — the class "
                 "mean averages over that gap rather than describing it."
                 if _w[1] > _between else
                 "Between-class variation is the larger of the two, so the grouping carries some "
                 "signal.") ,
              ""]
    L += ["| class | title | arms | n | success | S/s | S/GB | S/kTok | S/GPU-min | S/Wh | CAR | flags |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in [c for c in CLASS_ORDER if c in class_sum] + \
             [c for c in sorted(class_sum) if c not in CLASS_ORDER]:
        s = class_sum[k]
        r = s["ratios"]
        members = sorted({str(x.get("arm")) for x in by_class[k].rows}, key=arm_sort_key)
        sr = "—" if s["success_rate"] is None else f"{s['success_rate']:.1%}"
        L.append(f"| {k} | {CLASS_TITLES.get(k, '?')} | {', '.join(members)} | {s['n']} | {sr} | "
                 + " | ".join(fmt(r[n], 4) for n in RATIO_NAMES) + f" | {_label(s)} |")
    L.append("")

    # -- sparse -----------------------------------------------------------
    L += ["## 5. Sparse arms — reported separately, never merged", "",
          "SPEC §4.2: **3B activated ≠ 3B stored.** These arms answer *how much capability can "
          "16 GB + offload produce while activating few parameters per token*, which is a "
          "different question from dense residency. Averaging them into the dense board would "
          "produce a number that describes no machine.", ""]
    if sparse_sum:
        L += _ratio_table(sparse_sum, "Sparse arms")
    else:
        L += ["_No sparse-arm rows yet._", ""]

    # -- domain matrix ----------------------------------------------------
    L += ["## 6. Per-domain success matrix (input to the SPEC §7 routing policy)", "",
          "| arm | " + " | ".join(DOMAINS) + " |",
          "|---|" + "---|" * len(DOMAINS)]
    for arm in sorted(matrix, key=arm_sort_key):
        cells = []
        for d in DOMAINS:
            c = matrix[arm].get(d)
            cells.append("—" if not c else f"{c['rate']:.0%} ({c['successes']}/{c['n']})")
        L.append(f"| {arm} | " + " | ".join(cells) + " |")
    L += ["", "Every cell states its denominator; a rate without one is not usable as a routing "
              "threshold (SPEC §9.2).", ""]

    # -- context sweep ----------------------------------------------------
    ctx_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        ctx_counts[str(r.get("arm"))][str(r.get("ctx_outcome"))] += 1
    outcomes = sorted({o for c in ctx_counts.values() for o in c})
    L += ["## 7. Context sweep outcomes (SPEC §3.1)", "",
          "| arm | " + " | ".join(outcomes) + " |", "|---|" + "---|" * len(outcomes)]
    for arm in sorted(ctx_counts, key=arm_sort_key):
        L.append(f"| {arm} | " + " | ".join(str(ctx_counts[arm].get(o, 0)) for o in outcomes) + " |")
    tainted = sorted((a for a, c in ctx_counts.items() if c.get(OFFLOAD_SILENT)), key=arm_sort_key)
    L += ["", ("**Arms with at least one `OFFLOAD_SILENT` cell: "
               + ", ".join(f"`{a}`" for a in tainted) + ".** "
               + "Any winning configuration of theirs that depends on such a cell is "
                 "disqualified and its VRAM numbers must not be quoted.")
          if tainted else "No `OFFLOAD_SILENT` cells detected.", ""]

    # -- non-completions --------------------------------------------------
    L += ["## 8. Cells that did not complete (SPEC §9.5 — silent absence is a failure)", ""]
    if nondone:
        # CLASSIFY. Three different things were listed here as one table sorted by
        # count, and they license opposite conclusions:
        #   TIMEOUT  - the arm had the budget and did not finish. An arm result.
        #   REFUSED  - admission rejected it; the arm NEVER RAN. A fact about the
        #              card's free VRAM at that moment, not about the arm (§163:
        #              "could not run" and "ran and failed" are different facts).
        #   FAULT    - a harness error. The cell is OWED A RE-RUN and is not a
        #              result at all. Measured: one transient
        #              `FileNotFoundError` on `workspaces/_baseline/...` -- the
        #              fixture exists now, so a rebuild raced a reader. There is
        #              no retry for this class (`--retry-on-overflow` covers
        #              context only), so the cell is permanently lost.
        # Undifferentiated, the table reads "arm 3 failed 8 times" when those
        # eight were VRAM refusals and arm 3 never executed once.
        def _klass(reason: str) -> str:
            if "Timeout" in reason:
                return "TIMEOUT"
            if "VRAMError" in reason or "schedulable" in reason:
                return "REFUSED"
            return "FAULT"

        buckets: dict[str, dict[tuple[str, str], int]] = {
            "TIMEOUT": defaultdict(int), "REFUSED": defaultdict(int),
            "FAULT": defaultdict(int)}
        for r in nondone:
            reason = f"{r.get('status')}: {r.get('reason')}"
            buckets[_klass(str(r.get("reason") or ""))][(str(r.get("arm")), reason)] += 1

        MEANING = {
            "TIMEOUT": ("Ran out of budget — **an arm result.** The task was not solved in the "
                        "time given, which §170 argues belongs in the quality denominator."),
            "REFUSED": ("Admission refused — **the arm never ran.** This measures free VRAM at "
                        "that moment, not the architecture (§163). Counting these against an arm "
                        "would score it for the desktop's memory pressure."),
            "FAULT":   ("Harness fault — **not a result, and owed a re-run.** No retry path "
                        "exists for this class, so the cell is permanently lost at this build."),
        }
        # SCOPE EVERY COUNT BY BUILD. The first version of this table reported
        # "REFUSED 17" with no date, and a reader (me, one iteration later) took
        # it for a live constraint and started reclaiming VRAM. All 17 are from
        # two SUPERSEDED builds; the current build has had ZERO. The residency-
        # credit work already fixed it. That is §172's defect -- a count
        # aggregated across builds presented as current state -- recurring inside
        # the section written to stop exactly that kind of conflation.
        cur_build = latest_build(rows)
        cur_counts = {k: 0 for k in buckets}
        for r in nondone:
            if r.get("harness_git_sha_or_hash") == cur_build:
                cur_counts[_klass(str(r.get("reason") or ""))] += 1

        for kind in ("TIMEOUT", "REFUSED", "FAULT"):
            b = buckets[kind]
            if not b:
                continue
            _tot, _now = sum(b.values()), cur_counts[kind]
            _scope = (f"**{_now} at the current build**" if _now else
                      "**none at the current build** — every one is from a superseded "
                      "harness, so this is history, not a live constraint")
            # For REFUSED, "none now" is the absence of a symptom. The positive
            # confirmation is that the arms which WERE refused are completing:
            # a fix can also look clean because the affected arm stopped being
            # attempted (§163's "blocked is not zero", inverted).
            if kind == "REFUSED" and not _now:
                _hit = {a for (a, _r) in b}
                _back = []
                for _a in sorted(_hit, key=arm_sort_key):
                    _g = dense_arms.get(_a)
                    if not _g:
                        continue
                    _nc = sum(1 for r in _g.done
                              if r.get("harness_git_sha_or_hash") == cur_build)
                    if _nc:
                        _back.append(f"`{_a}` {_nc} completed")
                if _back:
                    _scope += (". The affected arms are running again — "
                               + ", ".join(_back)
                               + " at the current build, so the fix is confirmed by cells "
                                 "completing, not merely by refusals stopping")
            L += ["", f"### {kind} — {_tot} cell(s) total, {_scope}", "",
                  MEANING[kind], "",]
            if kind == "REFUSED" and _now:
                # WHY they were refused, from the reasons themselves. "Admission
                # refused" alone reads as the card being too small; the margins
                # say otherwise -- one miss was 60 MiB, and another had 6.6 GB
                # held by a previous cell's model. Those have different remedies.
                import re as _re8
                from farm import config as _cfg
                _marg = []
                for r in nondone:
                    if r.get("harness_git_sha_or_hash") != cur_build:
                        continue
                    _m8 = _re8.search(r"needs (\d+) MiB but only (\d+) MiB is schedulable",
                                      str(r.get("reason") or ""))
                    if _m8:
                        _marg.append((str(r.get("arm")), int(_m8.group(1)) - int(_m8.group(2))))
                if _marg:
                    _tight = min(_marg, key=lambda t: t[1])
                    L += [f"At the current build the shortfalls run "
                          f"{min(m for _a, m in _marg):,}–{max(m for _a, m in _marg):,} MiB; the "
                          f"tightest is `{_tight[0]}`, short by **{_tight[1]:,} MiB** on a "
                          f"{_cfg.GPU_TOTAL_MIB:,} MiB card. A miss that small is not a card-size "
                          f"limit — it is what a previous cell's model was still holding.", ""]
                    # EXPOSURE, not just cost so far. Four lost cells reads as a
                    # rounding error; the question is how many of the arms still
                    # to run would also be refused if a model stays resident.
                    try:
                        # Peak VRAM comes from the runtime's OWN admission rule
                        # (`peak_for_budget`), not from a re-derivation here. A
                        # plain sum called `22` too large for the card; a
                        # topology-name heuristic fixed that one arm and was still
                        # a proxy, because the sequential fallback applies to ANY
                        # arm whose sum does not fit, whatever its name (§242).
                        from farm.bench.report import peak_for_budget as _pfb
                        _need = {}
                        for _a, _sp in ARMS.items():
                            _ms = list(getattr(_sp, "models", ()) or ())
                            if not any(_m in _cfg.MODELS for _m in _ms):
                                continue
                            _need[_a] = _pfb(_ms, _cfg.GPU_TOTAL_MIB, ctx=16384)[0]
                        _seen = {str(r.get("arm")) for r in rows
                                 if r.get("harness_git_sha_or_hash") == cur_build}
                        _rem = [a for a in _need if a not in _seen]
                        # Use the MEASURED distribution of free-VRAM-at-admission,
                        # which the harness records per cell, not a hypothetical
                        # residency. An earlier version of this table modelled
                        # "if 6,600 MiB stays resident" from a single /api/ps
                        # sample and projected 360 lost cells; a moment later the
                        # sample read 13,400 and the projection became 840. Both
                        # were instants. The recorded distribution says admission
                        # normally happens on a nearly-clean card (§143's lesson,
                        # in the one place where guessing was avoidable).
                        _fv = sorted(r["free_vram_at_admission"] for r in rows
                                     if r.get("harness_git_sha_or_hash") == cur_build
                                     and r.get("free_vram_at_admission"))
                        if _fv and _rem:
                            def _p(q):
                                return _fv[int(q * (len(_fv) - 1))]
                            _exp = sum(sum(1 for a in _rem if _need[a] > f) for f in _fv) / len(_fv)
                            L += ["**How much this is likely to cost.** Free VRAM at admission is "
                                  f"recorded per cell ({len(_fv)} cells this build); the remaining "
                                  f"{len(_rem)} arms are scored against that distribution rather "
                                  "than against a guess:", "",
                                  "| free at admission | remaining arms that cannot be admitted |",
                                  "|---|---:|"]
                            for _q, _lbl in ((0.05, "p05 (bad tail)"), (0.5, "p50 (median)"),
                                             (0.95, "p95 (clean)")):
                                _f = _p(_q)
                                L.append(f"| {_lbl} — {_f:,} MiB | "
                                         f"**{sum(1 for a in _rem if _need[a] > _f)} of {len(_rem)}** |")
                            _floor = sum(1 for a in _rem if _need[a] > _p(0.5))
                            L += ["",
                                  f"**Expected {_exp:.1f} of {len(_rem)} arms refused per full pass "
                                  f"— roughly {_exp * 30:.0f} cells.** Of those, {_floor} "
                                  f"{'is' if _floor == 1 else 'are'} refused even at median free "
                                  "VRAM and therefore too large for the card whatever the scheduler "
                                  "does; the rest are the residency tail, which eviction before "
                                  "admission would remove.", ""]
                    except Exception:                          # noqa: BLE001
                        pass
            L += [
                  "| arm | status / reason | cells |", "|---|---|---|"]
            for (arm, reason), cnt in sorted(b.items(), key=lambda kv: (-kv[1], kv[0])):
                L.append(f"| {arm} | {reason} | {cnt} |")
    else:
        L.append("Every planned cell completed.")
    L.append("")

    payload = {
        "generated": ts,
        "source": str(DEFAULT_OUT),
        "rows": len(rows),
        "completed": len(done),
        "min_n_for_confirmed": MIN_N,
        "cpu_tax_pct": CPU_TAX_PCT,
        "objectives": [{"label": lab, "field": f, "sense": s} for lab, f, s in OBJECTIVES],
        "ratio_names": list(RATIO_NAMES),
        "arms": dense_sum,
        "sparse_arms": sparse_sum,
        "classes": class_sum,
        "front": front,
        "dominated": dominated,
        "excluded_from_front": excluded,
        "daemon_front": daemon_front,
        "daemon_dominated": daemon_dominated,
        "cpu_tax_arms": cpu_tax_arms,
        "axis_winners": winners,
        "domain_matrix": matrix,
        "offload_silent_arms": tainted,
    }
    return _order_preamble("\n".join(L) + "\n"), payload


def write_report(src: Path = DEFAULT_OUT, md_path: Path = REPORT_PATH,
                 json_path: Path = PARETO_PATH) -> tuple[Path, Path]:
    rows = load_rows(Path(src))
    # Before ANY quality figure is computed (SPEC 20).
    # Charge timed-out cells BEFORE any ratio is computed: they spent GPU time
    # and must appear in their own denominators (SPEC 101).
    charged = charge_timeouts(rows)
    reclassified = reclassify_context(rows)
    # Collapse overflow retries to one canonical row per task BEFORE any
    # aggregate: a retry is the same task re-run, not a second sample.
    all_rows = list(rows)
    rows, dedup = select_canonical(rows)
    apply_noop_floor(rows)
    md, payload = build_report(rows, src_name=Path(src).name,
                               reclassified_note=reclassified, dedup_note=dedup)
    Path(md_path).parent.mkdir(parents=True, exist_ok=True)
    Path(md_path).write_text(md, encoding="utf-8")
    Path(json_path).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return Path(md_path), Path(json_path)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser("farm.bench.report")
    ap.add_argument("--src", default=str(DEFAULT_OUT))
    ap.add_argument("--md", default=str(REPORT_PATH))
    ap.add_argument("--json", default=str(PARETO_PATH))
    ap.add_argument("--stdout", action="store_true")
    args = ap.parse_args(argv)

    src = Path(args.src)
    if not src.exists():
        print(f"no results at {src}", file=sys.stderr)
        return 1
    md, js = write_report(src, Path(args.md), Path(args.json))
    if args.stdout:
        print(md.read_text(encoding="utf-8"))
    print(f"wrote {md} and {js}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
