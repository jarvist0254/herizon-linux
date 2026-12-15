#!/bin/bash
# Keep a VRAM gate alive across the GAPS BETWEEN RUNS, not just within one run.
#
# SPEC 497. vram_gate.sh has now failed the same way THREE times, and its own
# header records the first two:
#
#   - the PID was hardcoded, so the gate exited on every grid restart
#     ("runner gone; exiting") and "the grid then ran unprotected. Three
#     restarts happened in one session before anyone noticed."
#   - fix: RE-DISCOVER the runner instead of exiting when the subject goes away.
#   - third failure (§496): re-discovery gives up after ~5 minutes
#     ("no runner for ~5 min; exiting"). The boundary gap between the depth run
#     and the widened pass was longer than five minutes, so the gate exited --
#     CORRECTLY, by its own rule -- and ~11.9 GPU-h then ran unprotected.
#
# Each fix WIDENED THE WINDOW instead of REMOVING THE EXIT. Five minutes is not
# a property of anything: it is a guess about how long a gap lasts, and gaps are
# set by whatever the queue does next.
#
# The census that settles it: 15 scripts EXECUTE `farm.bench.runner`, and ZERO
# of them arm the gate. It has always been started by hand, out of band, which
# is why its absence is invisible -- there is no launcher to notice.
#
# (That number was 18 in the first draft of this comment, from grepping for the
# string. Three of the 18 never launch anything -- this file and the gate carry
# the name inside an `awk` pattern that FINDS a runner, the opposite of starting
# one. SPEC 497.3.)
#
# So this process owns liveness and the gate owns policy. It never exits on
# runner-absence; it waits. When a runner exists and no gate guards it, it
# starts one. That is the whole job.
#
# Deliberately NOT an edit to vram_gate.sh: that file is executing right now,
# and SPEC 470 cost a queue restart when a running script's byte offsets moved
# under it. A new file disturbs nothing.
set -u
cd "$(dirname "$0")/.." || exit 1
LOG=logs/vram_gate.log
echo "[gate-sup] $(date -Is) supervising; will not exit on runner absence" >> "$LOG"
while true; do
  runner=$(ps -o pid,cmd -e | awk '/python3? -m farm\.bench\.runner/ && !/awk/ {print $1; exit}')
  # SPEC 497.1: COUNT THE GATE, NOT EVERY SHELL THAT MENTIONS IT.
  # The first draft used `grep -c "[v]ram_gate.sh"` over full args, which matched
  # my own inspection shells (`bash -c ... vram_gate.sh ...`) and read 4 gates
  # when exactly ONE was running. That is not cosmetic: with a stray shell alive
  # the supervisor sees gate>0, skips the restart, and does nothing -- silently,
  # which is the precise failure it exists to prevent.
  # vram_gate.sh's own header warns of this ("never a bare `pgrep -f` substring
  # that would match this script itself", SPEC 91). I quoted that lesson in the
  # comments above and broke it four lines later. Anchor on the INVOCATION.
  gate=$(ps -eo args --no-headers | grep -cE '^(/bin/)?bash +scripts/vram_gate\.sh( |$)')
  if [ -n "$runner" ] && [ "$gate" -eq 0 ]; then
    echo "[gate-sup] $(date -Is) runner $runner unguarded -- starting gate" >> "$LOG"
    setsid nohup bash scripts/vram_gate.sh "$runner" >> "$LOG" 2>&1 < /dev/null &
  fi
  sleep 30
done
