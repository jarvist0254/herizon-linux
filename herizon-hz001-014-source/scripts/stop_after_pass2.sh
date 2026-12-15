#!/usr/bin/env bash
# Stop the depth run when pass n=2 completes -- SPEC 468.
#
# §464 measured that pass n=3 CANNOT move the fitted routing default: the common
# depth is a `min` over 29 competitors, 637 pairs of which belong to arms the
# depth run never touches, so k stays 1 whatever the eight deepened arms reach.
# Pass 3 costs ~3.5 GPU-h and buys tighter Wilson bounds on eight arms; the
# widened pass (§465, every competitor to n=2, ~3.8 GPU-h) buys k=2, which is
# what the fitted-policy deliverable actually needs. Running pass 3 first delays
# the one that unblocks the deliverable.
#
# So: wait for the launcher to announce pass n=3, then stop the runner. RESUME
# MAKES THIS FREE -- a row's existence satisfies its cell, so nothing already
# measured is recomputed and pass 3 can be run later at no loss. The successor,
# armed on this pid, then fires and works the queue.
#
# NOT AN EDIT TO THE RUNNING SCRIPT. Editing `resolve_the_lead.sh` mid-run
# shifts byte offsets under bash, which this project has been bitten by; this
# touches nothing the runner reads.
set -uo pipefail
cd "$(dirname "$0")/.."
PID="${1:?usage: stop_after_pass2.sh <runner-pid>}"

# SPEC 470: THE PREMISE WAS WRONG. `resolve_the_lead.sh` starts ONE RUNNER PER
# PASS, so the pid handed to this watcher identifies a PASS, not the run: pass
# 2's process exited on its own, this watcher said "nothing to do", and pass 3
# started under a new pid. Watching a pid watches a process. The run was stopped
# by hand instead, and the right mechanism for a next time is to watch the
# SCRIPT's pid, not the runner's.
echo "[stop-after-2] watching pid $PID for the pass n=3 banner"
while kill -0 "$PID" 2>/dev/null; do
  if grep -q "pass to n=3" logs/resolve_launch.log 2>/dev/null; then
    echo "[stop-after-2] pass n=3 announced — stopping the runner (resume keeps every row)"
    kill "$PID" 2>/dev/null
    sleep 5
    kill -9 "$PID" 2>/dev/null
    echo "[stop-after-2] stopped; the successor armed on $PID now owns the queue"
    exit 0
  fi
  sleep 20
done
echo "[stop-after-2] pid $PID exited on its own; nothing to do"
