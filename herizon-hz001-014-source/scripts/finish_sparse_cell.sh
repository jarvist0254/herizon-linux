#!/bin/bash
# SPEC 386 — the last cell of the sparse deliverable, closed by measurement.
#
# The ledger's only remaining PARTIAL is ONE cell: `19-TDR` on
# `testing.flaky_alerts`, refused before it ran with
#
#   VRAMError: recipe needs 14557 MiB but only 14497 MiB is schedulable
#
# SIXTY MiB. 0.4% of the estimate, against an admission model whose worst
# measured error is 368 MiB (§263). §372 established it is an ADMISSION decision,
# not an arm result, and pointed at boundary item [14].
#
# BUT IT DOES NOT NEED THE CODE FIX. The ceiling is 15,103 MiB and the need is
# 14,557: on a CLEAN card it fits with 546 MiB to spare. The refusal happened
# because ~1.8 GB was resident at that instant. Evict first and the same gate,
# unchanged, admits it. A measurement run closes this, and it closes it WITHOUT
# minting a harness build -- so the new row pools with the other 89 rather than
# starting a population of one.
#
# Settings copied from a completed `19-TDR` row so the cell is comparable:
#   ctx 16384 · timeout-scale 0.35 · vram-state dirty · repeats 1
set -uo pipefail
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This needs the card EMPTY --"
  echo "  the whole point is that the cell fits when nothing else is resident."
  exit 3
fi

echo "[sparse] evicting everything so the gate sees a clean card"
python3 - <<'PY'
import sys; sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm.bench.measure_models import unload_all
from farm.runtime import plan_fits
unload_all(settle_s=3.0)
ok, d = plan_fits(['moe-30b-a3b'])
print(f"  need {d['need_mib']:,} MiB · budget {d['budget_mib']:,} MiB · fits={ok}")
# SPEC 408: PROVE THE CARD IS CLEAN BEFORE CONCLUDING ANYTHING ABOUT THE GATE.
# The first run reported "budget 6,208 MiB" AFTER unload_all -- roughly ten GB
# still held by the previous stage's models -- and then printed "STILL REFUSED
# on a clean card", which was a finding about a card that was not clean. A
# precondition asserted in a message rather than measured.
_CLEAN_FLOOR = 14_000
if d["budget_mib"] < _CLEAN_FLOOR:
    print(f"  THE CARD IS NOT CLEAN: {d['budget_mib']:,} MiB free, below the "
          f"{_CLEAN_FLOOR:,} MiB this test needs to mean anything.")
    print("  unload_all() did not release it -- another stage's models are still")
    print("  resident. This says NOTHING about the admission gate. Exit 5.")
    raise SystemExit(5)
if not ok:
    print("  STILL REFUSED on a clean card — then it IS the gate, not the card,")
    print("  and boundary item [14] is the only way through. Not running.")
    # §408: NOT exit 3. `after_grid`'s `stage` reads 3 as "a runner is live, the
    # boundary has not arrived" and STOPS THE WHOLE QUEUE -- it printed exactly
    # that while no runner existed. One exit code cannot carry two meanings.
    raise SystemExit(4)
PY
rc=$?
[ "$rc" -ne 0 ] && exit "$rc"

date -u +%Y-%m-%dT%H:%M:%SZ > logs/finish_sparse_cell.started
echo "[sparse] running the one cell, at the settings the other 89 used"
# SPEC 408: `--no-resume`. The first run reported `plan=1 cells, pending=0` and
# executed NOTHING -- `completed_cells()` counts a cell as satisfied when a row
# exists at the same config_hash, WHATEVER ITS STATUS. The cell's row is an
# `error`, so resume treated a failure as a completion and skipped it. "Has a
# row" is not "has a result" (§372, in the runner's resume path). The plan is one
# cell, so re-running everything IS re-running that cell.
python3 -m farm.bench.runner --arms 19-TDR --tasks testing.flaky_alerts \
  --repeats 1 --contexts 16384 --vram-state dirty --no-resume \
  --out results/tournament.jsonl --timeout-scale 0.35 2>&1 \
  | tee -a logs/finish_sparse_cell.log

echo "[sparse] verdict:"
python3 - <<'PY'
import json, pathlib
rows = [json.loads(l) for l in open('/mnt/e/python_gpu/local_ai_farm/results/tournament.jsonl')
        if l.strip()]
c = [r for r in rows if str(r.get('arm')) == '19-TDR'
     and r.get('task') == 'testing.flaky_alerts']
if not c:
    print("  no row written — the cell did not run")
    raise SystemExit(1)
# §408: THE VERDICT MUST KNOW WHETHER ANYTHING RAN. The first version read the
# last matching row without asking whether it was NEW, so it reported the stale
# error as this run's outcome -- a verdict that cannot tell a fresh result from
# an old one is not a verdict.
import datetime as _dt
_started = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/logs/'
                        'finish_sparse_cell.started').read_text().strip()
_fresh = [r for r in c if (r.get('ts') or '') >= _started]
if not _fresh:
    print(f"  NOTHING RAN. {len(c)} pre-existing row(s) for this cell, newest "
          f"status={c[-1].get('status')}; none written since {_started}.")
    print("  The runner planned the cell and skipped it -- that is a resume "
          "decision, not a measurement. Do not read the old row as a result.")
    raise SystemExit(6)
last = _fresh[-1]
print(f"  status={last.get('status')} success={last.get('success')} "
      f"reason={str(last.get('reason'))[:60]}")
print("  the sparse deliverable now has a result for every one of its 90 cells"
      if last.get('status') == 'done' else
      "  still not a result — record WHY, do not retry blindly")
PY
