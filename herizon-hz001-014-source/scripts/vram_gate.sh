#!/bin/bash
# Hold the tournament while the DESKTOP owns the card; resume when it does not.
#
# Free VRAM fell to 455 MiB and 348 cells were refused at admission and recorded
# as errors. The cause was not the harness: Chrome/Edge appeared and the desktop
# grew from ~1,700 MiB to ~14,900. This is the "desktop-dirty" condition SPEC 1
# anticipated, at a severity that blocks the run entirely.
#
# The operator's session is not mine to close. reclaim_vram.ps1 exists and is
# deliberately NOT called here -- closing someone's browser to free a benchmark
# is the wrong trade, and it is their call, not the harness's.
#
# So: SIGSTOP the runner, poll, SIGCONT when the card comes back. A paused runner
# loses nothing; a running one loses a cell per refusal.
# The PID was HARDCODED, so this guard exited silently on every grid restart
# ("runner gone; exiting") and the grid then ran unprotected. Three restarts
# happened in one session before anyone noticed the gate was not there.
# Takes a PID argument, else discovers the runner -- matching the interpreter
# invocation, never a bare `pgrep -f` substring that would match this script
# itself (SPEC 91, Amendment CD).
GPID="${1:-}"
if [ -z "$GPID" ]; then
  GPID=$(ps -o pid,cmd -e | awk '/python3? -m farm\.bench\.runner/ && !/awk/ {print $1; exit}')
fi
if [ -z "$GPID" ]; then echo "[vram-gate] no runner found; exiting"; exit 1; fi
echo "[vram-gate] guarding PID $GPID"

# RE-DISCOVER instead of exiting when the subject goes away.
#
# §91.2 fixed a hardcoded PID; this is the same failure one level up. The gate
# binds to one runner, and the runner is restarted constantly -- for a harness
# fix, to switch from the grid to a control, to pick up a chained job. Every one
# of those left the gate watching a dead pid, and its loop condition
# (`while kill -0 $GPID`) made it exit quietly. It has now died twice this way,
# both times leaving the work it guards running unprotected.
#
# A guard whose lifetime is shorter than the thing it guards is not a guard.
rediscover() {
  local pid=""
  for _ in $(seq 1 60); do          # up to ~5 min of runner-less quiet
    pid=$(ps -o pid,cmd -e | awk '/python3? -m farm\.bench\.runner/ && !/awk/ {print $1; exit}')
    [ -n "$pid" ] && { echo "$pid"; return 0; }
    sleep 5
  done
  return 1
}
NEED=6000     # enough for the largest single-model arm plus headroom
cd /mnt/e/python_gpu/local_ai_farm
paused=1
while kill -0 $GPID 2>/dev/null; do
  free=$(/mnt/c/Windows/System32/cmd.exe /c "nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits" 2>/dev/null | tr -d ' \r')
  case "$free" in ''|*[!0-9]*) sleep 30; continue ;; esac
  if [ "$free" -ge "$NEED" ] && [ "$paused" -eq 1 ]; then
    echo "[vram-gate] $(date -Is) free=${free} MiB >= ${NEED} -- RESUMING runner"
    kill -CONT $GPID; paused=0
  elif [ "$free" -lt 2000 ] && [ "$paused" -eq 0 ]; then
    echo "[vram-gate] $(date -Is) free=${free} MiB -- PAUSING runner (desktop owns the card)"
    kill -STOP $GPID; paused=1; paused_at=$SECONDS
  fi
  # DEADLOCK BREAKER. The gate assumes the runner is the victim of whoever took
  # the card. It can also be the CAUSE: a legacy three-model arm legitimately
  # holds ~14 GiB, so free drops under the pause threshold, the runner is
  # SIGSTOPped *while still holding that memory*, free can never recover, and the
  # resume condition is unreachable. Pausing forever is worse than the contention
  # it was guarding against, and it would look exactly like a slow run.
  if [ "$paused" -eq 1 ] && [ -n "${paused_at:-}" ] \
     && [ $((SECONDS - paused_at)) -gt 900 ]; then
    held=$((SECONDS - paused_at))
    echo "[vram-gate] $(date -Is) PAUSED ${held}s with free=${free} MiB and no recovery --"
    echo "[vram-gate] the runner is probably holding the memory itself; RESUMING and standing down"
    kill -CONT $GPID; paused=0; unset paused_at
  fi
  sleep 30
done
# The subject exited. Look for its replacement before giving up: a restart is
# the NORMAL case here, not the end of the work.
if NEW_PID="$(rediscover)"; then
  echo "[vram-gate] $(date -Is) runner $GPID gone; re-binding to $NEW_PID"
  exec "$0" "$NEW_PID"
fi
echo "[vram-gate] no runner for ~5 min; exiting"
