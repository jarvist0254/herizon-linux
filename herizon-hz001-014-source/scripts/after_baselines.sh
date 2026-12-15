#!/bin/bash
# Wait on a specific PID, never a pattern: `pgrep -f measure_models` matched its
# own command line in Iteration 4 and deadlocked, and `pkill -f` killed the shell
# running it in Iteration 6.  kill -0 on a known PID cannot self-match.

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
while kill -0 316369 2>/dev/null; do sleep 15; done
echo "[after] baseline runner $([ -f results/baselines.jsonl ] && wc -l < results/baselines.jsonl) rows; measuring anchor KV"
python3 -m farm.bench.measure_models --models coder-7b coder-14b polaris-4b qwen35-4b xlam-3b-fc --contexts 4096,8192,16384,32768 --keep-going
echo "[after] deriving floors from the completed pass"
python3 -m farm.bench.ctx_floors --apply
echo "[after] report"
python3 -m farm.bench.report --src results/baselines.jsonl --md results/REPORT_baselines.md --json results/pareto_baselines.json
