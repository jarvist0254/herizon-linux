#!/bin/bash
# Wait for the in-flight sparse validation cell, then relaunch the full grid.
# Chained rather than run concurrently: two runners against
# OLLAMA_MAX_LOADED_MODELS=4 was measured to drop the GPU to 3% paging weights.

# SPEC 396: REFUSE WHILE A RUNNER IS LIVE. Ten scripts written this session carry
# this guard and nine older launchers did not -- each able to start a SECOND
# runner on a busy card, which §86 measured as collapsing the GPU to 3% paging
# weights. The guard was a habit applied to new work, not a property of the
# class. Added mechanically, identically, to every launcher.
live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). Two runners contend for the"
  echo "  card and for workspaces/_run; §86 measured the collapse to 3%."
  exit 3
fi
cd /mnt/e/python_gpu/local_ai_farm
# Match only REAL python runner processes. `pgrep -f` matches ANY command line
# containing the string -- including the shell wrapper that launched it, and
# including a `pgrep`/`until` loop written to watch for it. Two such wrappers
# self-matched their own `until ! pgrep -f "arms 19"` loops, span forever, and
# this chain waited on them: the grid never started and the GPU sat IDLE.
# Same trap the harness hit with `pgrep -f measure_models` (SPEC 91).
while ps -o pid,cmd -e | awk '/python3? -m farm\.bench\.runner/ && !/awk/' \
        | grep -q .; do
    sleep 20
done
sleep 10
exec python3 -m farm.bench.runner --arms every --tasks all --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35
