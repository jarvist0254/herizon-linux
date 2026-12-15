#!/bin/bash
# SPEC 373 — mechanical acceptance for the boundary batch.
#
# Sixteen items wait for the run boundary. SEVEN of them edit farm/bench/runner.py
# and must land in ONE edit, because each edit mints a harness build and orphans
# every row measured between them (§154/§243/§339). That single edit is the
# riskiest remaining action in the programme, and NOTHING CHECKED THAT IT LANDED.
# The checklist describes the defects in prose; prose does not tell you afterwards
# whether seven concerns were addressed or six.
#
# This asserts the POST-CONDITION of each item -- the defect is gone -- not the
# shape of the fix, because the fix is not written yet and guessing its shape
# would be a check that passes on the wrong repair.
#
# HONEST SCOPE. Not every item has a mechanical post-condition. The ones that do
# are asserted; the ones that do not are LISTED as needing a read, with the
# reason. An acceptance script that claimed all sixteen while testing four would
# be exactly the overclaim the rest of this repo exists to catch.
#
# Read-only: no GPU, no daemon, no runner. Safe to run at any time, and running
# it NOW is the point -- everything should read OPEN, which is what makes it a
# measurement rather than a hope.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

open=0; closed=0
item() {   # item <n> <spec> <label> <shell-condition returns 0 when CLOSED>
  local n="$1" spec="$2" label="$3"; shift 3
  if "$@" >/dev/null 2>&1; then
    printf "  CLOSED  [%-2s] %-8s %s\n" "$n" "$spec" "$label"; closed=$((closed+1))
  else
    printf "  OPEN    [%-2s] %-8s %s\n" "$n" "$spec" "$label"; open=$((open+1))
  fi
}

echo "=== boundary acceptance: post-conditions, not fixes ==="

# [1] §198 — the historical declaration stays visible, but never enters a new
# full-grid schedule because it has no executable recipe.
item 1 "§198" "Q-SWEEP is excluded from every runnable schedule" \
  python3 -c "
import sys; sys.path.insert(0,'.')
from farm.bench.runner import ARMS, every_arms
assert 'Q-SWEEP' in ARMS
assert 'Q-SWEEP' not in every_arms()"

# [9] §295 — `cloud_used` and `escalations` are READ from notes and never WRITTEN.
#     A field with a reader and no writer is a metric that cannot move.
item 9 "§295" "something writes notes['cloud_used'] / ['escalations']" \
  bash -c "grep -q 'ctx.note(\"cloud_used\", True)' farm/recipes/escalation.py && grep -q 'ctx.note(\"escalations\", 1)' farm/recipes/escalation.py"

# [14] §319 — DEMOTED, and the reason is the point. The first version asserted
#      "VRAM_SAFETY_MIB >= the estimator's worst error (368 MiB)". It read CLOSED
#      at 512 -- and that is a FALSE PASS, because it is not this item's
#      post-condition. §319 measured that cells admitted with 0-250 MiB headroom
#      die 96% of the time while cells admitted IN DEFICIT die 2.1%: the sign of
#      the headroom is the OPPOSITE of a safety signal, and the item's conclusion
#      is to RETIRE the number as a gate, not to enlarge it. A bigger margin is a
#      different concept wearing the same units.
#      A false CLOSED is worse than an OPEN, so it moves to the read list below.

# [7] §289 — two docstrings assert a property SPEC 15 retracted.
item 7 "§289" "no docstring calls test_pass_rate a headline quality metric" \
  bash -c "! grep -rq 'headline quality metric' farm/tools.py farm/bench/tasks_a.py"

# [15] §325/§326/§329 — the controls must cover all 30 tasks.
item 15 "§329" "controls cover all 30 tasks" \
  python3 -c "
import json,sys; sys.path.insert(0,'.')
b=[json.loads(l) for l in open('results/baselines.jsonl') if l.strip()]
t=[json.loads(l) for l in open('results/tournament.jsonl') if l.strip()]
ctl={r.get('task') for r in b} | {r.get('task') for r in t if str(r.get('arm','')).startswith('base-')}
allt={r.get('task') for r in t if r.get('task')}
assert not (allt-ctl), sorted(allt-ctl)"

# [16] §355/§361 — the ninth control must run, or be retired in writing.
item 16 "§355" "base-iquest runs, or its retirement is recorded" \
  bash -c "python3 -c \"
import sys; sys.path.insert(0,'.')
from farm import toolproto
assert toolproto.is_usable('iquest-7b')\" || grep -q 'RETIRED: base-iquest' SPEC.md"

echo
echo "  $closed closed, $open open of 5 with a mechanical post-condition."
echo
echo "NO MECHANICAL POST-CONDITION YET — these need a read, and why:"
echo "  [2]  §200/202  eviction before admission — the defect is an ORDERING of two"
echo "                 calls whose correct order depends on the fix chosen."
echo "  [5]  §224      retry trigger ignores success — the condition to assert is"
echo "                 the new retry predicate, which does not exist yet."
echo "  [8]  §293      a pytest timeout graded as 'failed every test' — needs a"
echo "                 fixture that times out, i.e. a test, not a grep."
echo "  [10] §296      residency_mode is the planner's answer — post-condition is a"
echo "                 property of ROWS the fixed harness has not written yet."
echo "  [11] §300      infra crash scored as an arm failing — same: needs new rows."
echo "  [12] §302      evict-then-load may kill the daemon — a runtime behaviour,"
echo "                 only observable by running the sequence it describes."
echo "  [13] §311      status error/done semantics — §355's checks already assert"
echo "                 the SCORING half; the runner half needs the new rows."
echo "  [14] §319      require_fit admits inside its own error — its post-condition"
echo "                 is the ABSENCE of a gate that exists today (0-250 MiB"
echo "                 headroom: 96% dead; deficit: 2.1% dead), and asserting a"
echo "                 replacement before one is chosen encodes a guess. A first"
echo "                 draft asserted a LARGER margin and read CLOSED at 512 --"
echo "                 a false pass, and the wrong concept in the right units."
echo "  [3][4][6]      measurement runs, not code — after_grid.sh runs them."
echo
echo "Five of sixteen are mechanically checkable today. That is the number, not a"
echo "shortfall to be talked up: the other ten are defects whose post-condition is"
echo "a property of data the fixed harness has not produced yet."
[ "$open" -eq 0 ]
