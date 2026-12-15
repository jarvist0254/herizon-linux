#!/bin/bash
# SPEC 414 — the headline is unresolvable for want of repeats, and the card is idle.
#
# 957 of 1,050 (arm,task) pairs at the current build have n=1. Only 93 have n=2.
# The tournament is essentially single-shot, and §363 measured what that costs:
# arm 25 leads the runner-up by 0.61 CELLS on the timeout-corrected metric --
# under the one-cell floor, so the document has to say "first, not resolvably
# first". A sub-cell margin cannot be resolved by one sample per cell. It is not
# a modelling problem or an analysis problem; it is a depth problem, and depth is
# GPU-time.
#
# EVERY OTHER REMAINING TASK IS BLOCKED BEHIND A DECISION. Boundary items 17 and
# 3 edit farm/bench/runner.py or farm/toolproto.py -- both mint a build and both
# must ride §339's single batched edit, which is judgement, not automation. This
# is the one piece of work left that needs the card and not a person.
#
# SCOPE: the five arms that can plausibly hold the top -- the leader, the three
# within 0.2 of it, and the strongest control -- at repeats 2 and 3, on the same
# settings the grid used, so the rows POOL rather than start a new population.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). Two runners contend for the"
  echo "  card and for workspaces/_run; §86 measured the collapse to 3%."
  exit 3
fi

# SPEC 415: arms 4, 5-TDR and 9 were LEFT OUT of the first pass and are within
# 0.06 of the leader at n=1. Depth on some arms and not others does not resolve a
# ranking -- it CONFOUNDS it: as repeats landed, arm 25 fell 0.643 -> 0.580 while
# arm 4 stayed at its single-shot 0.565, and for a moment the audit read "arm 4
# leads". That was not a result, it was an artefact of unequal n.
ARMS='25,10,12,3,base-qwen35,4,5-TDR,9'
echo -n "[resolve] 5 arms x 30 tasks x 2 more repeats = "
python3 scripts/schedule_estimate.py 300 results/tournament.jsonl 2>/dev/null | head -1 \
  || echo "300 cells (no elapsed-time sample)"

# SPEC 421: BREADTH-FIRST OVER REPEATS, NOT DEPTH-FIRST OVER ARMS. The runner
# works arm by arm, so a single `--repeats 3` pass spends its whole first stretch
# on one arm: 40 rows in, every one of them arm 25. If the run is interrupted at
# the halfway mark it leaves four arms deep and four shallow -- which is exactly
# the unequal-n confound §415 caught, arriving this time by ORDERING rather than
# by my arm selection.
# Two passes instead. After pass one EVERY arm is at n=2 and comparable; pass two
# takes them all to n=3. Resume makes this free: nothing is recomputed, and each
# pass is a usable stopping point rather than a partial state.
# NOT BREADTH-FIRST, and worth saying so: within a pass the runner is still
# arm-major, so an interruption can leave one arm a repeat ahead. What this
# bounds is the SIZE of the imbalance created BY THIS DESIGN -- at most one
# repeat, where a single
# --repeats 3 pass allowed two.
#
# SPEC 434: AND THE BOUND IS ABOUT NEW IMBALANCE, NOT THE STATE OF THE FILE.
# Arm 25 carries a TWO-repeat residue from the interrupted single-pass launch --
# 60 rows at r1, 30 at r2, 13 at r3 -- while five arms are still r1-only. The
# design cannot create that; it inherited it, and pass n=3 absorbs it. Saying
# "at most one repeat" without saying which imbalance it bounds would describe
# a file that does not exist. §424 makes the routing fit immune either way: it
# runs at the COMMON depth, so a deeper arm cannot buy itself the default.
for _r in 2 3; do
  echo "[resolve] pass to n=$_r across all arms"
  python3 -m farm.bench.runner --arms "$ARMS" --repeats "$_r" \
    --contexts 16384 --vram-state dirty \
    --out results/tournament.jsonl --timeout-scale 0.35 2>&1 \
    | tee -a logs/resolve_the_lead.log
done

echo "[resolve] depth after this run:"
python3 - <<'PY'
import json, collections, sys
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm.bench.report import latest_build
rows = [json.loads(l) for l in
        open('/mnt/e/python_gpu/local_ai_farm/results/tournament.jsonl') if l.strip()]
cur = latest_build(rows)
done = [r for r in rows if str(r.get('harness_git_sha_or_hash')) == cur
        and r.get('status') == 'done']
pair = collections.Counter((str(r.get('arm')), r.get('task')) for r in done)
for a in ('25', '10', '12', '3', 'base-qwen35'):
    d = collections.Counter(v for (arm, _t), v in pair.items() if arm == a)
    print(f"  {a:12} repeat depth {dict(sorted(d.items()))}")
PY
