#!/usr/bin/env bash
# Take EVERY competitor to n=2, so the common depth can rise -- SPEC 464.
#
# WHY THIS EXISTS. §424 made the routing fit run at the COMMON DEPTH -- the
# repeats every competitor has for a task -- so that an arm measured deeply
# cannot buy itself the default. §414/§421's depth run then deepened EIGHT arms.
# Measured: 692 (task, arm) pairs are still at depth 1, and 637 of them belong to
# arms the depth run never touches. `min` over 29 competitors cannot rise while
# any of them sits at 1, so THE COMMON DEPTH IS PINNED AT k=1 AND THE DEPTH RUN
# CANNOT MOVE THE FITTED DEFAULT AT ALL.
#
# Two of my own amendments working against each other: one truncates to the
# common depth, the other adds depth to a subset. This closes the gap the cheap
# way -- ~6.7 GPU-h at the measured 34.7 s/cell -- rather than by weakening the
# fit.
#
# NOT A REPLACEMENT for the run in flight. Resume means nothing is recomputed;
# this simply widens the arm list, and it is staged AFTER the current run so it
# does not interrupt it.
set -uo pipefail
cd "$(dirname "$0")/.."

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This is the widened depth pass;"
  echo "it waits for the current one. Nothing was run."
  exit 3
fi

# SPEC 465: COMPETITORS, NOT `every`. `resolve_by_task` EXCLUDES `base-*` from
# the competitor set, so the common depth never looks at a baseline -- and
# `--arms every` would have spent 270 pairs (~2.6 GPU-h of 6.6) deepening arms
# that cannot move k. The list is DERIVED here from the arms actually short of
# n=2, not typed: §457's rule, and the arms change as the grid runs.
ARMS=$(python3 - <<'ARMPY'
import json, pathlib, collections, sys
sys.path.insert(0, ".")
from farm.routing_policy import resolve_by_task
rows = [json.loads(l) for l in
        pathlib.Path("results/tournament.jsonl").read_text().splitlines() if l.strip()]
by, _b, _r, _c = resolve_by_task(rows, deployed_only=True)
short = collections.Counter()
for t, arms in by.items():
    for a, row in arms.items():
        if (row.get("repeats_available") or 1) < 2:
            short[a] += 1
print(",".join(sorted(short)))
ARMPY
)
[ -n "$ARMS" ] || { echo "nothing is short of n=2 -- the common depth is already >1"; exit 0; }
echo "[deepen] $(echo "$ARMS" | tr ',' '\n' | wc -l) competitor arm(s) to n=2, so the common depth can leave 1"
python3 -m farm.bench.runner --arms "$ARMS" --repeats 2 \
  --contexts 16384 --vram-state dirty \
  --out results/tournament.jsonl --timeout-scale 0.35 2>&1 \
  | tee -a logs/deepen_all.log
