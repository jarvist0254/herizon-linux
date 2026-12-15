#!/usr/bin/env python3
"""SPEC 374 — one method for "how long will N cells take".

TWO METHODS COEXISTED IN THIS REPO AND ONE OF THEM IS WRONG.

    full_grid.sh / finish_spec.sh   "1,200 cells at a measured 66 s mean"
    controls_full_suite.sh          "486 cells, median 8.6 s, so ~3.1 GPU-hours"

The first is elapsed wall-clock per cell. The second is the median `wall_s` of
COMPLETED cells -- and those are different populations answering different
questions. `wall_s` is how long a cell's work took. It does not contain:

  * the model loads and swaps BETWEEN cells (a 9-arm control sweep reloads often),
  * the cells that never completed -- a timeout burns its whole budget, 315-525 s
    here, and writes no `wall_s` at all (§170 charges it as a result; the
    schedule estimate dropped it entirely),
  * everything else in the loop.

MEASURED, on the controls run this method was used to schedule: median completed
`wall_s` 11.6 s against 53.0 s of real elapsed time per cell. The estimate
captures 22% of the clock, so "~3.1 GPU-h" is a ~7.2 GPU-h run.

A schedule is a claim about ELAPSED time. Estimate it from elapsed time.
"""
from __future__ import annotations
import json, pathlib, sys, datetime as dt

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def elapsed_s_per_cell(path: str, since: str | None = None) -> tuple[float, int, str]:
    """Real seconds per cell over a contiguous run, from row timestamps.

    Returns (s_per_cell, n_rows, window). Includes timeouts, loads and swaps,
    because the wall clock does.
    """
    p = ROOT / path
    if not p.exists():
        return (0.0, 0, "no rows")
    rows = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    # SPEC 401: A BLOCKED CELL COSTS NO TIME AND IS NOT A CELL FOR A SCHEDULE.
    # `base-iquest` contributes 54 rows to this run that were refused before they
    # ran (§355) -- instant, no GPU work -- and counting them diluted the rate
    # from 40.9 to 35.7 s/cell, a 13% understatement of what the cells that
    # actually run cost. The same population mixing §372 found in the coverage
    # ledger, in the estimator built to stop schedules being wrong.
    _nblocked = sum(1 for r in rows if r.get("status") == "blocked")
    rows = [r for r in rows if r.get("ts") and r.get("status") != "blocked"]
    if since:
        rows = [r for r in rows if r["ts"] >= since]
    rows.sort(key=lambda r: r["ts"])
    if len(rows) < 5:
        return (0.0, len(rows), "too few rows to time")
    # SPEC 377: SPAN / N COUNTS THE HOURS NOTHING WAS RUNNING. `baselines.jsonl`
    # holds several runs days apart, so last-minus-first divided by rows gave
    # 301 s/cell -- most of it a machine sitting idle between sessions. A rate
    # is only a rate WITHIN a contiguous run.
    # Sum the inter-row deltas and drop the ones that are plainly gaps between
    # runs: no single cell can exceed the longest timeout budget here (525 s),
    # so a delta over IDLE_S is idleness, not work. Reported, never silent.
    IDLE_S = 900.0
    deltas = [(_ts(b["ts"]) - _ts(a["ts"])).total_seconds()
              for a, b in zip(rows, rows[1:])]
    active = [d for d in deltas if 0 <= d <= IDLE_S]
    idle = [d for d in deltas if d > IDLE_S]
    if not active:
        return (0.0, len(rows), "no contiguous stretch")
    spc = sum(active) / len(active)
    win = (f"{rows[0]['ts']}..{rows[-1]['ts']}; {len(active)} contiguous deltas, "
           f"{len(idle)} idle gap(s) totalling {sum(idle)/3600:.1f} h excluded"
           + (f", {_nblocked} blocked cell(s) excluded" if _nblocked else ""))
    return (spc, len(active) + 1, win)


def estimate(n_cells: int, path: str = "results/baselines.jsonl",
             since: str | None = None) -> str:
    spc, n, window = elapsed_s_per_cell(path, since)
    if not spc:
        return f"{n_cells} cells (no elapsed-time sample: {window})"
    return (f"{n_cells} cells at a MEASURED {spc:.1f} s/cell elapsed "
            f"(n={n}) = ~{n_cells * spc / 3600:.1f} GPU-h")


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 486
    src = sys.argv[2] if len(sys.argv) > 2 else "results/baselines.jsonl"
    since = sys.argv[3] if len(sys.argv) > 3 else None
    print(estimate(n, src, since))
    # And the comparison that makes the method visible, not just its number.
    p = ROOT / src
    if p.exists():
        rows = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
        if since:
            rows = [r for r in rows if (r.get("ts") or "") >= since]
        w = sorted(r["wall_s"] for r in rows if r.get("wall_s"))
        if w:
            med = w[len(w) // 2]
            spc, _, _ = elapsed_s_per_cell(src, since)
            mean = sum(w) / len(w)
            if spc:
                # §376: ATTRIBUTE, DO NOT LIST. The first version said "the rest
                # is loads, swaps and cells that never completed" -- three causes
                # asserted where one dominates. Measured: same-arm inter-cell gaps
                # are a 1.4 s median and there was ONE arm swap at 4.3 s. The gap
                # is the DISTRIBUTION: median 15.1 s against mean 45.1 s, p90
                # 125 s, max 246 s. Using the mean instead of the median closes
                # 79% of it; timeouts, which write no wall_s at all, are most of
                # the rest.
                print(f"  median completed wall_s {med:.1f}s vs MEAN {mean:.1f}s "
                      f"— the distribution is skewed, and a schedule needs the "
                      f"mean: N x median under-counts by the length of the tail")
                # §377: `486` was hardcoded here, inside the tool written to
                # stop schedules being typed. It printed the controls figure
                # whatever N the caller asked about.
                print(f"  N x mean = {mean * n / 3600:.1f} GPU-h against "
                      f"{spc * n / 3600:.1f} measured for N={n:,}; the remainder "
                      f"is cells that timed out and wrote no wall_s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
