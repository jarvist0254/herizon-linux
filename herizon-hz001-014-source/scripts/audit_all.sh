#!/bin/bash
# One command to check everything that can be checked without the GPU.
#
# Three guards grew separately and were run separately, which means each was run
# when someone remembered it. Consolidated because the failure mode they all
# defend against -- a check falling behind its subject (SPEC 74) -- applies to
# the habit of running them too.
#
# Exits non-zero if anything fails, so it can gate a refresh.
cd /mnt/e/python_gpu/local_ai_farm
rc=0
# `cmd | tail` exits with TAIL's status, so `|| rc=1` never fires on a failing
# cmd. The first version of this script printed "AUDIT CLEAN" while displaying
# two test failures and five stale figures -- an audit that reports clean when it
# is not is worse than no audit, and it is the exact overclaim the tool exists to
# catch (SPEC 75).
set -o pipefail


# SPEC 315: one place that decides what a step prints.
# §314 fixed `pytest | tail -3` and left three more of the same shape in this
# file. `run_step <tail-on-success> <cmd...>` captures the output, shows the
# summary when the step passes, and shows the WHOLE thing when it does not --
# because the case being logged against is the failure, and a summary chosen for
# the happy path is a summary of the wrong run.
run_step() {
  local _keep="$1"; shift
  local _f; _f="$(mktemp)"
  local _rc=0
  "$@" > "$_f" 2>&1 || _rc=$?
  if [ "$_rc" -ne 0 ]; then
    echo "--- step failed (rc=$_rc): $* ---"
    tail -120 "$_f"
    echo "--- end ---"
    rc=1
  else
    tail -"$_keep" "$_f"
  fi
  rm -f "$_f"
  return 0
}

echo "=== 1/4  unit + integration tests (no GPU) ==="
# `| tail -3` on a PASS is right -- three lines is the whole story. On a FAILURE
# it throws away the only thing that matters: the assertion message. SPEC 293 was
# an intermittent failure whose cause had to be re-derived from scratch because
# the log kept the summary and dropped the diagnosis; SPEC 314 is the same test
# suite doing it again, this time discarding `grade.detail`, which the assertion
# passes explicitly so a reader would not have to guess.
#
# So: capture, tail on success, and on failure print the FAILURES section.
_pt="$(mktemp)"
_ptargs=(tests/ -q --no-header --tb=short -m "not live")
if ps -eo args | grep -q '[f]arm\.bench\.runner'; then
  # See SPEC 322 below: these two files rebuild live workspaces.
  _ptargs=(tests/ -q --no-header --tb=short -m "not live"
           --ignore=tests/test_tasks_a.py --ignore=tests/test_tasks_b.py)
fi
python3 -m pytest "${_ptargs[@]}" > "$_pt" 2>&1 || rc=1
if [ "${rc:-0}" -ne 0 ]; then
  echo "--- pytest FAILURES (the assertion messages, not just the count) ---"
  sed -n '/=\+ FAILURES/,/=\+ \(short test summary\|warnings summary\)/p' "$_pt" | head -80
  echo "--- end failures ---"
fi
tail -3 "$_pt"
rm -f "$_pt"
# tests/test_tasks_{a,b}.py are NO LONGER excluded. They are the grader's
# positive control -- "a known-good reference solution grades as SUCCESS, a
# no-op grades as FAILURE" -- and every `success: False` in the corpus is only
# meaningful because that holds. Skipping it meant a grader regression could
# fill the corpus with zeros unnoticed, which is precisely the shape of result
# the legacy slate produces. They are CPU-only and cost ~70 s (SPEC 118).
# Say what was NOT run. A deselected count buried in pytest's summary reads as
# coverage; naming the gap is the difference between "clean" and "clean, of the
# part I looked at". The live tests need an idle daemon -- run them with
# `pytest -m live` when no tournament is in flight (SPEC 88).
echo "  NOT RUN here: -m live (needs an idle Ollama daemon)"
# The local_intelligence layer ships with the repo and must not rot silently.
# Pure-Python (BM25, chunking, citation validation) -- no GPU, no daemon.
run_step 2 python3 -m pytest tests/test_li_rag.py tests/test_li_power.py -q --no-header

# SPEC 322: the fixture tests and the LIVE RUNNER materialise into the SAME
# directory. `make_fixture(task)` writes `workspaces/_run/<task.id>` and "wipes
# and regenerates"; runner.py:749 calls the same function for every cell. So a
# test that calls fresh("testing.mock_sync") can wipe the workspace of a cell
# running that task right now.
#
# Measured: cells within 3 min of an audit are NOT more likely to fail (20.2% vs
# 29.8%), so there is no evidence this has damaged the run -- but the hazard is
# structural and the direction that matters (test destroys a live cell) would be
# invisible in the rows. The tests are excluded while a runner is live and the
# skip is ANNOUNCED, because a silently narrower suite is how a grader
# regression gets in.
if ps -eo args | grep -q '[f]arm\.bench\.runner'; then
  echo "  SKIPPED tests/test_tasks_{a,b}.py: a runner is live and they wipe"
  echo "          workspaces/_run/<task>, which the runner is using (SPEC 322)."
  echo "          Re-run them at the boundary: python3 -m pytest tests/test_tasks_a.py tests/test_tasks_b.py"
fi

echo
echo "=== 2/4  refresh analysis from current rows ==="
# Row counts at RENDER time. Renderers and the verifier read the same growing
# files ~90 s apart, so a correct block and a correct check can disagree purely
# because the grid appended (SPEC 213). Recording the counts here turns any such
# failure from "mysterious, passes on re-run" into an attributable one -- which
# is what four accepted "transients" cost before the cause was found.
python3 - <<'PYSTAMP'
import json, pathlib
root = pathlib.Path('/mnt/e/python_gpu/local_ai_farm')
stamp = {}
for f in ('results/tournament.jsonl', 'results/baselines.jsonl'):
    p = root / f
    stamp[f] = sum(1 for l in p.read_text().splitlines() if l.strip()) if p.exists() else 0
(root / 'results/render_stamp.json').write_text(json.dumps(stamp, indent=2) + '\n')
PYSTAMP

if _out="$(python3 -m farm.bench.report --src results/tournament.jsonl \
  --md results/REPORT.md --json results/pareto.json 2>&1)"; then
  echo "  REPORT.md + pareto.json refreshed"
else
  echo "  REPORT FAILED"; printf '%s\n' "$_out" | tail -30; rc=1
fi
if _out="$(python3 -m farm.routing_policy --src results/tournament.jsonl \
  results/baselines.jsonl results/legacy_slate.jsonl 2>&1)"; then
  echo "  routing policy refit (per-domain + default-plus-exceptions)"
else
  echo "  POLICY FAILED"; printf '%s\n' "$_out" | tail -30; rc=1
fi
# The routing figures move with every grid cell, so FINDINGS.md generates them
# from the fresh fit rather than quoting a snapshot (SPEC 86).
python3 scripts/render_routing.py || { echo "  ROUTING RENDER FAILED"; rc=1; }
python3 scripts/render_sparse.py  || { echo "  SPARSE RENDER FAILED"; rc=1; }
python3 scripts/render_vram.py    || { echo "  VRAM RENDER FAILED"; rc=1; }
python3 scripts/render_legacy.py  || { echo "  LEGACY RENDER FAILED"; rc=1; }
python3 scripts/render_status.py  || { echo "  STATUS RENDER FAILED"; rc=1; }
python3 scripts/render_crashclass.py  || { echo "  CRASHCLASS RENDER FAILED"; rc=1; }
python3 scripts/check_footprints.py  || { echo "  FOOTPRINT CHECK FAILED"; rc=1; }
python3 scripts/render_timeoutcost.py  || { echo "  TIMEOUTCOST RENDER FAILED"; rc=1; }
python3 scripts/render_defects.py  || { echo "  DEFECTS RENDER FAILED"; rc=1; }
python3 scripts/render_routingprov.py  || { echo "  ROUTINGPROV RENDER FAILED"; rc=1; }
python3 scripts/render_failuremode.py  || { echo "  FAILUREMODE RENDER FAILED"; rc=1; }
python3 scripts/render_ladder.py  || { echo "  LADDER RENDER FAILED"; rc=1; }
python3 scripts/render_li_spec.py || { echo "  LI SPEC RENDER FAILED"; rc=1; }
python3 scripts/render_precision.py || { echo "  PRECISION RENDER FAILED"; rc=1; }
python3 scripts/render_coverage.py  || { echo "  COVERAGE RENDER FAILED"; rc=1; }
python3 scripts/route_cv.py        || { echo "  ROUTECV RENDER FAILED"; rc=1; }
python3 scripts/render_kv.py       || { echo "  KVQUANT RENDER FAILED"; rc=1; }
python3 scripts/render_ctxfloors.py || { echo "  CTXFLOORS RENDER FAILED"; rc=1; }
python3 scripts/render_boundary.py  || { echo "  BOUNDARY RENDER FAILED"; rc=1; }
python3 scripts/render_util.py     || { echo "  GPUUTIL RENDER FAILED"; rc=1; }
python3 scripts/render_baselines.py || { echo "  BASELINES RENDER FAILED"; rc=1; }
python3 scripts/render_premium.py  || { echo "  PREMIUM RENDER FAILED"; rc=1; }
python3 scripts/render_matched.py  || { echo "  MATCHED RENDER FAILED"; rc=1; }
python3 scripts/render_retry.py    || { echo "  RETRYCOST RENDER FAILED"; rc=1; }
python3 scripts/render_coercion.py || { echo "  COERCION RENDER FAILED"; rc=1; }
python3 scripts/render_partial.py   || { echo "  PARTIAL RENDER FAILED"; rc=1; }
python3 scripts/render_infra.py      || { echo "  INFRA RENDER FAILED"; rc=1; }
# SPEC 469: TEMP AND PROMOTE. `>` truncates BEFORE the probe runs, so every
# audit had a window where `results/rag_recall.txt` was empty or partial -- and
# a check reading it in that window fails on nothing at all (it just did). If
# the probe FAILS, the redirect leaves the receipt destroyed with no
# replacement, which is the evidence the li deliverable's recall figures rest
# on. §438 fixed this exact shape in `li_acceptance.sh`; this is the same defect
# in the audit's own script, found because a check flaked rather than because
# anyone looked.
_rr_tmp="$(mktemp results/rag_recall.txt.XXXXXX)"
if python3 scripts/rag_recall.py > "$_rr_tmp" 2>&1 && [ -s "$_rr_tmp" ]; then
  mv -f "$_rr_tmp" results/rag_recall.txt
else
  echo "  RAG RECALL FAILED — keeping the previous receipt"; rc=1; rm -f "$_rr_tmp"
fi
python3 scripts/render_recall.py    || { echo "  RECALL RENDER FAILED"; rc=1; }
python3 scripts/render_deployment.py || { echo "  DEPLOY RENDER FAILED"; rc=1; }
python3 scripts/render_timeout_bias.py || { echo "  TIMEOUTBIAS RENDER FAILED"; rc=1; }
python3 scripts/render_confidence.py || { echo "  CONFIDENCE RENDER FAILED"; rc=1; }
python3 scripts/render_constants.py || { echo "  CONSTANTS RENDER FAILED"; rc=1; }
python3 scripts/render_convergence.py || { echo "  CONVERGENCE RENDER FAILED"; rc=1; }
python3 scripts/render_pull_report.py || { echo "  PULL REPORT: models missing without a reason"; rc=1; }
python3 scripts/render_plan.py    || { echo "  PLAN RENDER FAILED"; rc=1; }
python3 scripts/flip_rate.py      || { echo "  FLIP RATE RENDER FAILED"; rc=1; }

echo
echo "=== 3/4  FINDINGS.md figures vs results/ (with coverage) ==="
# tail -5 truncated the STALE CLAIM list at four items: the header and the
# first failures fell off exactly when there were most to read.
# SPEC 357: verify against the population the RENDERERS saw. The stamp above was
# written and never read -- an artifact with no reader (the launch-gate rule),
# and the cost was a red audit every time the live grid appended a row between
# step 2 and step 3. AUDIT_STAMPED=1 is what makes the stamp binding, and it is
# set ONLY here, by the run that just wrote it.
AUDIT_STAMPED=1 run_step 5 python3 scripts/verify_findings.py

echo
echo "=== 4/4  retracted claims not asserted anywhere live ==="
run_step 3 python3 scripts/retraction_audit.py

# SPEC 375: RE-ARM THE SUCCESSOR IF IT IS MISSING. §340 checks that a successor
# is running while a grid is; it caught a dead one twice today, and both times
# the remedy was a human noticing a red line. The audit already runs regularly
# and already knows the condition -- so it repairs it.
# Safe against duplication two ways: it arms only when NONE is running, and
# after_grid holds an flock so a second instance exits 4 (§366). When after_grid
# itself runs this audit as stage 1, after_grid IS running, so nothing happens.
_runner="$(pgrep -f 'farm\.bench\.runner' | head -1 || true)"
_succ="$(ps -eo args | grep -c '[a]fter_grid\.sh [0-9]' || true)"
if [ -n "$_runner" ] && [ "${_succ:-0}" -eq 0 ]; then
  echo
  echo "  NO SUCCESSOR while runner $_runner is live — arming one (SPEC 375)."
  # SPEC 386: REAP AN ORPHAN HOLDING THE LOCK FIRST. Killing a successor leaves
  # its `sleep 60` child alive with fd 9 inherited, so the flock stays held for
  # up to a minute by a process that is not a successor. Arming then exits 4 and
  # the repair silently does nothing -- a self-heal defeated by its own guard.
  for _p in $(fuser logs/after_grid.lock 2>/dev/null); do
    if ! ps -o args= -p "$_p" 2>/dev/null | grep -q after_grid; then
      kill "$_p" 2>/dev/null && echo "  reaped orphan $_p holding the lock"
    fi
  done
  setsid nohup bash scripts/after_grid.sh "$_runner" >/dev/null 2>&1 < /dev/null &
  sleep 2
  if ps -eo args | grep -q "[a]fter_grid\.sh $_runner"; then
    echo "  armed: the nine boundary stages will run when the grid ends."
  else
    echo "  ARMING FAILED — the boundary will arrive with nothing queued."
    rc=1
  fi
fi

echo
if [ "$rc" -eq 0 ]; then
  echo "AUDIT CLEAN — every non-GPU check passed"
else
  echo "AUDIT FAILED — see above"
fi
exit $rc
