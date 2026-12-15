#!/usr/bin/env bash
# Settle the one place routing might pay -- SPEC 476.
#
# §475 measured the per-domain leaderboard and found routing has exactly ONE
# substantial target. On `testing`, arm `12` scores 90.9% against the served arm
# `25` at 53.3% -- +37.6 points, +4.1 cells, the largest arm-vs-arm gap in any
# domain and four times §145's one-cell floor. Refactoring, the only other
# domain a different arm wins, is +0.4 cells: noise.
#
# But the PAIRED test cannot confirm it: on the five testing tasks both arms
# ran, `12` wins 2, `25` wins 0, three ties -- exact McNemar p = 0.500, which is
# the SMALLEST two-sided p two discordant tasks can produce. The direction is
# right and the width is wrong.
#
# The fix is not more arms or more tasks. It is DEPTH ON FIVE CELLS: with n=5
# per (arm, task) the majority outcome per task stops being a coin flip, and a
# 2-0 split on stable outcomes is a different claim from a 2-0 split on cells
# that flip 36% of the time (§473's rate for this domain).
#
# TWO ARMS, FIVE TASKS, FIVE REPEATS = 50 cells. At the measured 34.7 s/cell
# that is ~0.5 GPU-h -- the cheapest decisive experiment left in the programme,
# and the only one that can settle whether routing is worth anything at all.
set -uo pipefail
cd "$(dirname "$0")/.."

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). Nothing was run."
  exit 3
fi

# DERIVED, not typed: the testing tasks come from the suite, so a renamed or
# added task is included without anyone remembering to edit this (§457).
TASKS=$(python3 - <<'TPY'
import sys
sys.path.insert(0, ".")
from farm.bench.tasks import TASKS
# TASKS is a LIST of task specs, not a dict -- the first version wrote
# `.items()` and the guard below refused to run a blind pass rather than
# proceeding with an empty task list, which is exactly what it is for.
print(",".join(sorted(t.id for t in TASKS
                      if getattr(t, "domain", None) == "testing")))
TPY
)
[ -n "$TASKS" ] || { echo "no testing tasks found -- refusing to run a blind pass"; exit 4; }
echo "[settle] testing domain: $TASKS"
echo "[settle] arms 12 and 25 at n=5, so a per-task majority is not a coin flip"

python3 -m farm.bench.runner --arms 12,25 --tasks "$TASKS" --repeats 5 \
  --contexts 16384 --vram-state dirty \
  --out results/tournament.jsonl --timeout-scale 0.35 2>&1 \
  | tee -a logs/settle_testing.log
