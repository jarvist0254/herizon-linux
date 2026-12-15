#!/usr/bin/env bash
# Carve a clean window for the `-m live` tests and run them.
#
# Those 12 tests validate the MEASUREMENT instruments -- real token counts, TTFT
# from the stream, whether num_ctx actually reached the model, context-truncation
# detection. S/kTok and the whole context sweep rest on them, and they have never
# run in this session: they need a daemon that is not swapping models underneath
# them, and a tournament has been running continuously (SPEC 119).
#
# So: wait for the legacy control to finish, let the chained grid start, then
# SIGSTOP it for the ~60 s the tests need and SIGCONT it afterwards. A stopped
# runner loses nothing -- it is between HTTP calls, not mid-write.
#
# Written as a SEPARATE file rather than an edit to legacy_then_grid.sh, which is
# currently executing: bash reads a running script by byte offset, and editing it
# mid-run corrupts the parse.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm
LOG=logs/live_tests.log

runner() { ps -o pid,cmd -e | awk '/python3? -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }

# 1. wait for the legacy control to end and the grid to take over
until [ -s results/legacy_slate_fixed.jsonl ] \
      && [ "$(wc -l < results/legacy_slate_fixed.jsonl)" -ge 72 ]; do sleep 20; done
echo "[live] legacy control complete" > "$LOG"
sleep 30                       # let the chain exec the grid
GRID="$(runner)"
if [ -n "$GRID" ]; then
  echo "[live] pausing grid pid $GRID for the live suite" >> "$LOG"
  kill -STOP "$GRID"
fi
# Give the daemon a moment to settle before measuring anything on it.
sleep 5
python3 -m pytest tests/ -m live -q --no-header >> "$LOG" 2>&1
rc=$?
if [ -n "$GRID" ]; then
  kill -CONT "$GRID" 2>/dev/null && echo "[live] grid resumed" >> "$LOG"
fi
echo "[live] pytest -m live exit $rc" >> "$LOG"
exit $rc
