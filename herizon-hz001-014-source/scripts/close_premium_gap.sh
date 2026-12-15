#!/usr/bin/env bash
# Add solo baselines for the three models that block SPEC 164's premium table,
# then run them. PREPARED NOW, RUNS LATER — see the guard below.
#
# Why it exists: §164 can compare only 8 of 13 arms against their best single
# model, because `coder-14b`, `llama-3b` and `router-1.7b` have no solo run. A
# missing baseline is not a zero (that mistake handed three arms an unearned
# +0.18 premium), so those five arms are held out entirely — including `1-TDR`
# at n=99, the largest arm in the table. 143 already-measured arm cells are
# sitting uncomparable for want of 108 baseline cells, about 0.6 GPU-hours.
#
# Why it is not already done: the arm registry lives in `farm/bench/runner.py`,
# which is measurement-affecting. Adding an arm mints a new harness build (§86)
# and orphans every row the live grid has written. So this script REFUSES to run
# while a runner is live — the same constraint §154's drift guard enforces from
# the other side.
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

# Match the interpreter invocation, never a bare `pgrep -f` substring: an earlier
# wait loop matched ITSELF and two zombie loops idled the card for 30 minutes.
live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live))."
  echo "Adding an arm would mint a new harness build and orphan its rows (SPEC 86/154)."
  echo "Run this at a run boundary, when the grid has finished or been stopped."
  exit 3
fi

python3 - <<'PY'
import pathlib, re
p = pathlib.Path("farm/bench/runner.py")
s = p.read_text()
anchor = '''    _arm("base-xlam",    "C0", "1x 3B",  "single agent, no orchestration", ("xlam-3b-fc",), "single", core=False,
         notes="TOOL-CALL SPECIALIST -- is the tool-executing seat better filled by a specialist?"),'''
add = anchor + '''
    _arm("base-14b",     "C0", "1x 14B", "single agent, no orchestration", ("coder-14b",),  "single", core=False,
         notes="unblocks the premium comparison for arms 1, 2 and 1-TDR (SPEC 164)"),
    _arm("base-llama3b", "C0", "1x 3B",  "single agent, no orchestration", ("llama-3b",),   "single", core=False,
         notes="unblocks the premium comparison for arm 10 (SPEC 164)"),
    _arm("base-router",  "C0", "1x 1.7B","single agent, no orchestration", ("router-1.7b",),"single", core=False,
         notes="unblocks the premium comparison for arm 8 (SPEC 164)"),'''
if "base-14b" in s:
    print("arms already present; skipping the edit")
else:
    assert s.count(anchor) == 1, "anchor not unique -- registry changed, re-derive the patch"
    p.write_text(s.replace(anchor, add, 1))
    print("added base-14b, base-llama3b, base-router")
PY

TASKS='c-01-implement-to-spec,c-05-cli-entry-point,d-01-diagnose-traceback,d-05-dependency-upgrade-launch,ops.bash_pipeline,ops.security_audit,refactor.deadcode_jobs,refactor.rename_ledgerd,ru-01-architecture-discovery,ru-05-summarize-subsystem,testing.edgecase_duration,testing.untested_billing'
echo "[gap] running 3 models x 12 tasks x 3 repeats at the NEW harness build"
exec python3 -m farm.bench.runner \
  --arms base-14b,base-llama3b,base-router --tasks "$TASKS" --repeats 3 \
  --contexts 8192 --vram-state dirty --out results/baselines.jsonl \
  --timeout-scale 0.35 >> logs/baselines_gap.log 2>&1
