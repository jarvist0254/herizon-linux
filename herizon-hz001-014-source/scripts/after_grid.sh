#!/usr/bin/env bash
# Fire when the tournament runner exits. Nothing else does.
#
# THE GAP (SPEC 340). The grid's parent is `/init` -- it was launched detached and
# nothing chains after it. At ~37 rows/h with 229 cells left it finishes in about
# six hours, and at that moment the card goes idle and stays idle. The standing
# instruction on this project is "saturate the GPU; if it is idle or
# under-utilised, that is the bug to fix", so an unarmed successor IS the bug.
#
# WHAT THIS DOES, in order, and why each is safe unattended:
#   1. the full audit -- and for the first time this session it can include
#      tests/test_tasks_{a,b}.py, which §322 excluded because they wipe
#      workspaces/_run while a runner is using it. Their exclusion was always
#      "until the boundary"; this is the boundary.
#   2. the 12 `-m live` tests, deselected on every audit for want of an idle
#      daemon. They are the only coverage the daemon client path has.
#   3. scripts/controls_full_suite.sh -- 486 cells, ~7 GPU-h MEASURED (§374; the
#      costed and refusing-while-live (SPEC 329). It is the measurement the brief
#      asks for that nobody has run, and it keeps the card busy.
#   4. the boundary checklist, which stops refusing once the runner is gone.
#
# WHAT IT DOES NOT DO: none of the fifteen deferred CODE edits. Seven of them
# touch farm/bench/runner.py and have to land in one edit (SPEC 339); batching
# them is a judgement call, not a script.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm
GRID_PID="${1:-908314}"
LOG=logs/after_grid.log
mkdir -p logs
say() { echo "[after_grid $(date -u +%H:%M:%SZ)] $*" | tee -a "$LOG"; }

# SPEC 366: ONE SUCCESSOR AT A TIME. Six instances of this script were waiting
# on the same grid pid -- each relaunch killed `pgrep ... | head -1`, exactly one
# of however many were alive, and started another. When the grid exited, ALL SIX
# woke in the same second. One won the race at stage 3 and launched the controls
# run; the other five found that runner live and REFUSED EVERY REMAINING STAGE,
# correctly and uselessly, draining the queue in under a second.
#
# Every refusal was right. The queue was still emptied. A guard that stops the
# wrong process from acting does not stop the work from being lost.
#
# `stage` only records on success, so the state file stayed empty and nothing
# recorded that six hours of queued GPU work had just been declined.
# SPEC 470: THE LOCK OUTLIVES THE HOLDER. `exec 9>` opens the fd in this shell,
# and every child INHERITS it -- so killing the successor while its `audit_all`
# stage runs leaves that child holding the lock, and every relaunch is refused
# until the orphan finishes. Measured: three minutes of "another successor holds
# the lock" with no successor in `ps` at all, which reads as a stuck lock and is
# actually a working one, held by a process nobody was looking for.
# `-o` closes fd 9 in children, so the lock lives exactly as long as the shell
# that took it.
exec 9>"logs/after_grid.lock"
if ! flock -n 9; then
  echo "[after_grid] another successor holds the lock — exiting. One at a time."
  exit 4
fi
# --lock-probe: take the lock, say so, do NOTHING. The audit needs to prove the
# lock refuses a second instance, and the only safe way to prove it is to run it
# -- but running this script for real STARTS THE STAGES. The first version of
# that check passed pid 999999, `kill -0` failed immediately, and the "test"
# launched a live audit and a GPU test suite against the running controls grid.
# A check that performs the work it is checking is not a check.
if [ "${1:-}" = "--lock-probe" ]; then
  echo "[after_grid] lock acquired; probe only, no stages run."
  exit 0
fi

say "waiting for runner pid $GRID_PID"
while kill -0 "$GRID_PID" 2>/dev/null; do sleep 60; done
say "runner exited; the boundary has arrived"

# RESUMABLE (SPEC 341). This script is itself unguarded -- its parent is /init and
# if it dies, nothing notices. Guarding the guard is infinite regress; making it
# IDEMPOTENT is not. Each stage drops a marker, so a relaunch continues instead of
# repeating -- which matters most for stage 3, a ~7 GPU-hour run (§374).
STATE=logs/after_grid.state
mkdir -p logs; touch "$STATE"
# §366: A REFUSAL IS "NOT YET", NOT "FAILED". Every guarded script exits 3 when a
# runner is live. Treating that as a failure and moving to the next stage is what
# emptied the queue: six stages refused in one second, each correctly, and the
# work was gone. Exit 3 now STOPS the sequence -- the boundary has not arrived,
# and nothing after this stage can be any readier than this one was.
# SPEC 427: THE STEP BANNERS WERE THE SAME FOSSIL §423 JUST FIXED, ONE FILE
# OVER. Each was typed "k/12" -- the total on the day it was written -- and the
# file already held 11 steps, not 12, before this iteration added one. §425's
# sentence, arriving on schedule: the fix lands on the instance that failed and
# not on its sibling, so the next divergence is already written. Derived from
# the file at run time now, the same way, so neither can be typed wrong.
_STEP_TOTAL=$(grep -cE '^step "' "$0")
_STEP_N=0
step() { _STEP_N=$((_STEP_N + 1)); say "$_STEP_N/$_STEP_TOTAL $*"; }

# SPEC 446: EVERY STAGE TIMES ITSELF. §445 could price one stage of thirteen,
# because a cost was only knowable if a human had typed it in a header -- and
# the first attempt to read those headers picked up a RETRACTED figure. The
# durable fix is not better scraping: it is for the queue to measure itself.
# Each run appends {stage, seconds, rc, ts} to results/stage_costs.json, so the
# next schedule is priced from HISTORY rather than from prose, and a stage that
# has never run is visibly unpriced rather than silently free.
_cost_record() {   # _cost_record <name> <seconds> <rc>
  python3 - "$1" "$2" "$3" <<'COSTPY' 2>/dev/null || true
import json, pathlib, sys, datetime
p = pathlib.Path("results/stage_costs.json")
try:
    d = json.loads(p.read_text()) if p.exists() else {}
except Exception:
    d = {}
name, secs, rc = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
runs = d.setdefault(name, [])
runs.append({"seconds": round(secs, 1), "rc": rc,
             "ts": datetime.datetime.now(datetime.UTC).isoformat()})
del runs[:-5]          # keep the last five; a cost that changes is worth seeing
p.write_text(json.dumps(d, indent=2, sort_keys=True))
COSTPY
}

stage() {   # stage <name> <command...>
  local name="$1"; shift
  if grep -qx "$name" "$STATE"; then say "  SKIP $name (already done)"; return 0; fi
  local rc=0
  local _t0=$SECONDS
  # SPEC 470: `9>&-` CLOSES THE LOCK FD IN THE STAGE. `exec 9>` opens it in this
  # shell and every child inherits it, so killing the successor mid-stage leaves
  # the CHILD holding the lock -- three minutes of "another successor holds the
  # lock" with no successor in `ps`, which reads as a stuck lock and is a working
  # one held by a process nobody thought to look for. A stage has no business
  # holding the queue's lock; closing it here means the lock lives exactly as
  # long as the shell that took it.
  "$@" >> "$LOG" 2>&1 9>&- || rc=$?
  _cost_record "$name" "$((SECONDS - _t0))" "$rc"
  if [ "$rc" -eq 0 ]; then echo "$name" >> "$STATE"; return 0; fi
  if [ "$rc" -eq 3 ]; then
    say "  $name REFUSED (exit 3): a runner is live. The boundary has NOT arrived."
    say "  STOPPING. The queue is intact — re-arm this script on the live pid:"
    say "    setsid nohup bash scripts/after_grid.sh \$(pgrep -f farm.bench.runner | head -1) &"
    exit 3
  fi
  say "  $name FAILED (exit $rc) -- see $LOG"
}

step "full audit (fixture tests included again -- SPEC 322's skip lifts here)"
stage audit bash scripts/audit_all.sh

step "live tests (12 deselected all session, need an idle daemon)"
stage live_tests python3 -m pytest tests/ -q --no-header -m live

step "controls at n=3 on the 18 unrun tasks (~7 GPU-h measured, §374)"
say "     (the runner resumes by config_hash, so a relaunch skips finished cells)"
stage controls bash scripts/controls_full_suite.sh

# SPEC 359: THE OTHER TWO MEASUREMENT RUNS WERE PREPARED AND UNSCHEDULED.
# Boundary items [3] and [4] need NO harness edit -- both are pure measurement,
# both have a written script, and both refuse at exit 3 while a runner is live.
# The only thing standing between them and the card was an interactive `read -p`
# in the boundary checklist, which this script runs with stdin redirected to a
# log: the prompt could only ever answer "no". Two GPU runs waiting on a question
# nobody would be asked.
# SPEC 398: REMOVED FROM THE QUEUE. `close_premium_gap.sh` EDITS
# `farm/bench/runner.py` -- it inserts four `_arm(...)` registrations before it
# runs -- so it MINTS A HARNESS BUILD. As stage 4 of 12 it would have changed the
# hash under every stage after it: §386's sparse cell was written to "pool with
# the other 89 rather than start a population of one", and at a new build it
# starts a population of one. The promise would have been broken by ORDERING, not
# by anything in the script.
# It also violates §339 directly: seven boundary items edit runner.py and must
# land in ONE edit, and this would mint a second build beside that batch. An
# unattended stage must never modify a hash-covered file -- checked now, not
# remembered. It stays in the boundary checklist as item [3], where a person
# batches it.
step "(removed) baselines for the 3 unmeasured models — SEE run_boundary [3]"
say "     it edits farm/bench/runner.py and must ride the single batched edit"

step "precision ladder at 32K (SPEC 192/193)"
say "     the sweep's top rung; the ladder stops at 16K without it"
stage precision_32k bash scripts/precision_at_32k.sh

step "re-probe the tool-protocol table against the live daemon (SPEC 361)"
say "     it says \"measured, not assumed\" and has never been re-measured"
stage protocol_reprobe bash scripts/protocol_reprobe.sh

step "re-measure the interior KV peak, n=3 (SPEC 360, boundary item 6)"
say "     one more single point cannot separate a real peak from noise; repeats can"
stage footprint_peak bash scripts/refit_footprint_peak.sh

step "the last sparse cell, on a clean card (SPEC 386)"
say "     refused by 60 MiB at 0.4% of the estimate; the ceiling clears it empty"
stage sparse_cell bash scripts/finish_sparse_cell.sh

step "the three context cells nobody attempted (SPEC 393)"
say "     qwen3-8b would fit at all three; no reason was ever recorded"
stage context_gap bash scripts/finish_context_sweep.sh

step "re-take the gateway proof-of-service (SPEC 394)"
say "     the current one predates the gateway source it certifies"
stage gateway_ckpt bash scripts/gateway_checkpoint.sh

step "li power cycle: up loads, down unloads (SPEC 354)"
say "     the brief's own sentence, and only its REFUSAL was ever exercised"
stage li_power bash scripts/li_power_cycle.sh

step "the 2x2 precision cross the sweep's name promises (SPEC 442)"
say "     three marginals cannot answer an interaction, however many rungs each has"
stage precision_cross bash scripts/precision_cross.sh

step "fire Phase 3's detectors ON PURPOSE (SPEC 432)"
say "     the marker counted INCIDENTAL firings; the plan's bar is deliberate"
stage prove_detectors bash scripts/prove_detectors.sh

step "re-run the li acceptance sweep (SPEC 429)"
say "     the ledger detects it going stale and NOTHING scheduled the re-run"
stage li_acceptance bash scripts/li_acceptance.sh --boundary

step "PyCharm client wiring proved end to end (SPEC 427)"
say "     PLAN Phase 7's one unchecked box under a row that already reads DONE"
stage pycharm_wiring bash scripts/verify_pycharm_wiring.sh

# SPEC 464: LAST BEFORE THE CHECKLIST, deliberately. It is the heaviest stage
# on the queue (~6.7 GPU-h) and the ones above it are what close named
# deliverables, so it runs when they are done rather than ahead of them.
step "every competitor to n=2, so the common depth can leave 1 (SPEC 464)"
say "     the depth run deepened 8 arms; `min` over 29 pins k at 1 regardless"
stage deepen_all bash scripts/deepen_all_competitors.sh

step "boundary checklist (it stops refusing now)"
bash scripts/run_boundary.sh >> "$LOG" 2>&1

say "done. The fifteen code edits are NOT applied -- seven touch runner.py and"
say "must land in one edit (SPEC 339). Read the checklist above and batch them."
