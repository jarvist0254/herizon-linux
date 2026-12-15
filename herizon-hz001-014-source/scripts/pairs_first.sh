#!/bin/bash
# Chained off the LEGACY runner's PID, in a NEW file -- never by editing a script
# bash is currently executing. Bash reads scripts by byte offset, so inserting
# lines into a running script can make it resume mid-statement.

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
TASKS=$(python3 -c "import json;print(','.join(json.load(open('results/screening_subset.json'))['tasks']))")
while kill -0 444226 2>/dev/null; do sleep 20; done
echo "[pairs] legacy leg done: $(wc -l < results/legacy_slate.jsonl) rows"

# Arms 8, 10, 11, 13 have legacy rows and no new-slate counterpart. An unpaired
# legacy row is spent GPU time that answers nothing until its pair exists, so
# these run before arms whose pair is not waiting.
echo "[pairs] screening the PAIRING arms first"
python3 -m farm.bench.runner --arms 8,10,11,13 --tasks "$TASKS" --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35

echo "[pairs] KV-quant axis"
python3 scripts/kv_sweep.py

echo "[pairs] remaining screening arms"
python3 -m farm.bench.runner --arms 5,6,7,12,3,4,9,23,24,1,2,25 --tasks "$TASKS" --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35

echo "[pairs] reports"
python3 -m farm.routing_policy --src results/tournament.jsonl results/baselines.jsonl results/legacy_slate.jsonl
python3 -m farm.bench.report --src results/tournament.jsonl --md results/REPORT.md --json results/pareto.json
echo "[pairs] DONE"
