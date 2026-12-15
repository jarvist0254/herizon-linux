"""The no-op floor: what a model that does NOTHING scores on this suite.

`base-gemma4b` produced **zero output tokens and zero model invocations on all
12 screening tasks** -- it hard-rejects the tool schema (HTTP 400) so the agent
loop never started -- and it still scored a mean partial of 0.12, with 0.45 on
one task.

That is not the model being partly right.  It is the GRADERS awarding credit for
the fixture's pre-existing state: a suite that was already green stays green, a
mutant that was never going to be killed survives, a file that should have been
deleted is still there.  Every one of those is a legitimate component of the
score -- but a model that never ran collects them for free.

So absolute partial credit is not comparable across arms until this floor is
subtracted.  On the numbers so far the floor is 0.12, which means:

    base-3b   0.17 absolute  ->  0.05 above doing nothing
    base-7b   0.23 absolute  ->  0.11 above doing nothing
    base-8b   0.30 absolute  ->  0.18 above doing nothing

An arm scoring at or below the floor has demonstrated NOTHING, however
respectable its raw number looks.  This module derives the floor from real
no-op cells rather than assuming it, so it stays correct as tasks change.
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from farm import config  # noqa: E402


def is_noop(row: dict) -> bool:
    """A cell where the model demonstrably did not act.

    Both conditions, not either: an arm can legitimately answer in one shot
    (`invocations=1, tokens>0`), and an arm can legitimately burn tokens and
    still touch nothing.  Only the conjunction means "never ran"."""
    # `model_invocations == 0` is already the right test, and it is deliberately
    # indifferent to WHY the model did not act. `base-gemma4b` hard-rejects the
    # tool schema (HTTP 400) and never invokes; a model too large for VRAM can
    # kill llama-server at load and never invoke. Both leave the fixture
    # PRISTINE and let the grader score its pre-existing state, which is exactly
    # what the floor measures.
    #
    # I briefly excluded crashed cells here, on the theory that a crash is not a
    # control. That was wrong and is reverted: it removed the very cells the
    # floor is built from (SPEC 90). The distinction that actually matters is
    # whether the model ACTED, and zero invocations already settles it -- a crash
    # *after* edits would carry invocations > 0 and is excluded on that ground.
    return (row.get("status") == "done"
            and not (row.get("output_tokens") or 0)
            and not (row.get("model_invocations") or 0))


def derive(rows: list[dict]) -> dict:
    noop = [r for r in rows if is_noop(r)]
    per_task: dict[str, list[float]] = {}
    for r in noop:
        per_task.setdefault(r["task"], []).append(float(r.get("partial") or 0.0))

    floors = {t: max(v) for t, v in per_task.items()}
    return {
        "n_noop_cells": len(noop),
        "arms_that_never_ran": sorted({str(r["arm"]) for r in noop}),
        "floor_overall": round(st.mean(floors.values()), 4) if floors else 0.0,
        "floor_per_task": {k: round(v, 4) for k, v in sorted(floors.items())},
        "tasks_with_a_free_floor": sorted(t for t, v in floors.items() if v > 0),
        "note": ("Partial credit at or below the floor demonstrates nothing. "
                 "Report `partial_above_floor = max(0, partial - floor_per_task[task])`."),
    }


def adjust(rows: list[dict], floors: dict) -> list[dict]:
    """Attach `partial_above_floor` to each row, per-task where known."""
    per_task = floors.get("floor_per_task", {})
    overall = floors.get("floor_overall", 0.0)
    for r in rows:
        f = per_task.get(r.get("task"), overall)
        r["noop_floor"] = f
        r["partial_above_floor"] = round(max(0.0, float(r.get("partial") or 0.0) - f), 4)
    return rows


def render(floors: dict, rows: list[dict]) -> str:
    from collections import defaultdict
    by_arm: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("status") == "done":
            by_arm[str(r["arm"])].append(r)

    L = ["# No-op floor", "",
         f"**{floors['n_noop_cells']} cells recorded `status=done` with zero output tokens and "
         f"zero model invocations** — the model never ran. Arms: "
         + ", ".join(f"`{a}`" for a in floors["arms_that_never_ran"]) + ".", "",
         "Those cells still scored partial credit, because the graders award it for the fixture's "
         "**pre-existing state** — an already-green suite stays green, a mutant that was never "
         "going to be killed survives. Legitimate score components, collected for free by a model "
         "that did nothing.", "",
         f"**Overall floor: {floors['floor_overall']:.2f}**", "",
         "| task | free floor |", "|---|---|"]
    for t, v in floors["floor_per_task"].items():
        L.append(f"| `{t}` | {v:.2f}{' ← **free credit**' if v > 0 else ''} |")

    L += ["", "## Arms, floor-adjusted", "",
          "| arm | partial (absolute) | **above floor** | verdict |", "|---|---|---|---|"]
    for arm in sorted(by_arm):
        rs = by_arm[arm]
        absolute = st.mean(float(r.get("partial") or 0) for r in rs)
        above = st.mean(float(r.get("partial_above_floor") or 0) for r in rs)
        verdict = ("**DEMONSTRATED NOTHING** — at or below the no-op floor"
                   if above <= 0.01 else
                   "marginal" if above < 0.10 else "real")
        L.append(f"| `{arm}` | {absolute:.2f} | **{above:.2f}** | {verdict} |")

    L += ["", "_An arm scoring at or below the floor has demonstrated nothing, however "
              "respectable its raw number looks._"]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", default="results/baselines.jsonl")
    ap.add_argument("--md", default="results/NOOP_FLOOR.md")
    ap.add_argument("--json", default="results/noop_floor.json")
    args = ap.parse_args()

    rows = [json.loads(l) for l in Path(args.src).read_text().splitlines() if l.strip()]
    floors = derive(rows)
    rows = adjust(rows, floors)
    Path(args.md).write_text(render(floors, rows))
    Path(args.json).write_text(json.dumps(floors, indent=2))
    print(render(floors, rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
