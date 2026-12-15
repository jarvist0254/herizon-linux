#!/usr/bin/env bash
# Everything deferred to the next run boundary, in one place and in order.
#
# Six separate fixes are waiting on the grid finishing, each blocked for the
# same reason: they edit a measurement-affecting module or evict a resident
# model, so running them mid-grid mints a new harness build (SPEC 154) or
# corrupts a cell. Held as four memories they get done partially, in the wrong
# order, or not at all -- SPEC 165's rule was "written, costed, executable and
# unable to run early", and that has to include the SET, not just each item.
#
# This script only ORCHESTRATES. Every step keeps its own refusal guard, so
# running this early is as safe as running any one of them early.
set -uo pipefail

# SPEC 423: the item labels were a FOSSIL RECORD. Each was typed "[k/N]" with N
# the total ON THE DAY IT WAS WRITTEN and never revisited, so an 18-item list
# printed TEN different denominators -- and the first line a reader sees said
# "[1/5]". §331 and §335 are this defect in FINDINGS.md; this is its third
# generation, inside the one script whose whole job is to say what is
# outstanding. Derived from the file at run time now, so it cannot be typed.
_ITEM_TOTAL=$(grep -cE '^item "' "$0")
_ITEM_N=0
item() { _ITEM_N=$((_ITEM_N + 1)); echo "[$_ITEM_N/$_ITEM_TOTAL] $*"; }
cd /mnt/e/python_gpu/local_ai_farm

live() { ps -eo pid,args | awk '/python3 -m farm\.bench\.runner/ && !/awk/ {print $1; exit}'; }
if [ -n "$(live)" ]; then
  echo "REFUSING: a runner is live (pid $(live)). This is the boundary checklist;"
  echo "the boundary has not arrived. Nothing was run."
  exit 3
fi

# SPEC 362: THIS BANNER SAID "Derived from the EDITS: lines below" AND WAS TYPED.
# It read "15 deferred items" when there were 16, and listed the measurement-only
# items as "3, 4, 6, 15" when §361 had made it five. A claim of derivation is
# WORSE than a typed number, because a reader stops checking it -- and this is the
# one summary someone reads to plan a seven-concern edit to runner.py.
# Now actually derived, from the same file, at run time.
python3 - "$0" <<'BANNERPY'
import re, sys, collections
src = open(sys.argv[1]).read()
_hdr = re.compile(r'^item "')
_ed = re.compile(r'echo "\s*' + 'EDITS' + r': (.+?)"')
items, cur = collections.OrderedDict(), None
for line in src.splitlines():
    if _hdr.match(line):
        # §423: the label no longer carries the number -- the script counts.
        cur = str(len(items) + 1); items.setdefault(cur, None); continue
    if cur and items.get(cur) is None:
        e = _ed.search(line)
        if e:
            items[cur] = e.group(1).strip()
by_file = collections.OrderedDict()
for n, ed in items.items():
    if ed is None:
        by_file.setdefault("(no EDITS: line — unclassified)", []).append(n)
    elif ed.startswith("(none"):
        by_file.setdefault("no code (measurement runs)", []).append(n)
    else:
        # §423: the EDITS: value is PROSE with a path in it, not a path. Item 3
        # reads "farm/bench/runner.py -- SPEC 398 CORRECTS THIS. The item was..."
        # and formed its OWN bucket, so the one item already mis-staged once on a
        # wrong label fell out of the runner.py group -- the group whose entire
        # purpose is "land these in ONE edit". Two others carry parentheticals
        # ("farm/runtime.py (require_fit)") that would split the same way the
        # moment a second item touched the same file. Take the PATH, by its
        # shape, and let the prose stay in the item body where it is already
        # printed.
        for f in re.split(r"\s*\+\s*", ed):
            m2 = re.search(r"[\w./_-]+\.py", f)
            _k = m2.group(0) if m2 else re.split(r"\s+[-\u2014]{1,2}\s+", f.strip())[0]
            by_file.setdefault(_k, []).append(n)
print(f'=== run boundary: {len(items)} deferred items ===')
print("=== BATCHING: EVERY EDIT TO A HASH-COVERED FILE MINTS A HARNESS BUILD ===")
print("Group the items by the file they touch and land each group in ONE edit.")
print("Derived from the EDITS: lines below at run time (SPEC 339/362):")
for f, ns in by_file.items():
    print(f"  {f:<28}  items {', '.join(ns)}")
# SPEC 440: GROUPING BY FILE IS THE WRONG UNIT, and the banner marked a file
# that costs nothing. `harness_hash()` is a content hash over EVERY
# `farm/**/*.py` except the analysis-only set -- so the unit is not the file, it
# is the WINDOW BETWEEN RUNS. Ten files edited with no measurement in between
# mint exactly ONE build; the same ten edited around a run mint ten. And
# `farm/bench/report.py` is analysis-only: item 5 touching it mints nothing at
# all, while the banner listed it beside files that do.
try:
    sys.path.insert(0, ".")
    from farm.bench.runner import _ANALYSIS_ONLY as _AO
    _exempt = {f"farm/{x}" for x in _AO}
except Exception:                                              # noqa: BLE001
    _exempt = set()
_code = {f: ns for f, ns in by_file.items()
         if f.endswith(".py") and f not in _exempt}
_free = {f: ns for f, ns in by_file.items() if f in _exempt}
_n_items = len({n for ns in _code.values() for n in ns})
print()
print(f"BUILDS: run as listed, {_n_items} item(s) touch hash-covered files and "
      f"mint {_n_items} builds.")
print("Landed in ONE window with no measurement between them they mint ONE,")
print("because the hash covers every farm/**/*.py at once -- the unit is the")
print("window between runs, not the file (SPEC 440).")
if _free:
    for f, ns in _free.items():
        print(f"  {f} is ANALYSIS-ONLY: items {', '.join(ns)} mint no build.")

worst = max(((f, ns) for f, ns in by_file.items() if not f.startswith("no code")),
            key=lambda kv: len(kv[1]), default=None)
if worst and len(worst[1]) > 1:
    print(f"{len(worst[1])} items touch {worst[0]}. Running them in listed order mints")
    print(f"{len(worst[1])} builds and orphans every row measured between them (SPEC 154/243).")
    print(f"THE SINGLE BATCHED EDIT IS {len(worst[1])} CONCERNS, not the seven §339 typed "
          f"when it was written: {', '.join(worst[1])}.")
BANNERPY
echo


echo

# SPEC 439: THE EIGHT-CONCERN EDIT IS PLANNED, NOT IMPROVISED.
# `docs/BOUNDARY_RUNNER_PATCH_PLAN.md` carries, per item, the anchor read from
# the file rather than remembered, the shape of the change, and what must be
# true before the file is saved once. Improvising an eight-concern edit at the
# boundary is the riskiest single action left in this programme, and it is the
# one thing on this list nobody could do in a hurry.
#
# 1. ORDER MATTERS. The registry fix comes first: it changes farm/bench/runner.py
#    and therefore the harness hash, so anything measured before it would be
#    orphaned by it. Cheapest change, largest blast radius, goes first.
item "Q-SWEEP registry fix (SPEC 198) — MANUAL"
echo "      EDITS: farm/bench/runner.py"
echo "      EVIDENCE: tournament.jsonl · RE-VERIFIED 2026-08-28 (30 cells, all RecipeUnavailable)"
echo "      \`--arms every\` attempts an arm with no recipe; all 30 cells error"
echo "      RecipeUnavailable. Either register a recipe or exclude unbuildable"
echo "      arms from 'every'. Edits runner.py -> new harness build."
echo "      Verify after: python3 -c \"from farm.bench.runner import ARMS, resolve_recipe;"
echo "      print([a for a in ARMS if not (lambda: resolve_recipe(a))()])\""
echo

# 2. Same file, so it rides the same build change rather than minting a second.
item "eviction before admission (SPEC 200/202) — MANUAL"
echo "      EDITS: farm/bench/runner.py"
echo "      EVIDENCE: tournament.jsonl · NOT RE-VERIFIED since written — recompute before acting"
echo "      RE-MEASURED THREE TIMES; each answer changed the last (SPEC 258)."
echo "      The MECHANISM is already in place: settle_gpu runs BEFORE the executor"
echo "      and polls until the driver releases, so admission reads a settled card."
echo "      It is skipped only for consecutive cells of the SAME arm — deliberate,"
echo "      so a daemon arm keeps its router — and plan_fits credits that residency."
echo "      Measured at this build: 0 refusals in 629 cells, and of 71 admissions"
echo "      under 10,000 MiB free, 70 followed the same arm (the deliberate skip)."
echo "      Exactly 1 followed a different arm: 11 after 10, 6,500 MiB free."
echo ""
echo "      DO NOT CONCLUDE THIS ITEM IS DONE. Only 1 of 7 heavy arms has run"
echo "      (19-TDR); 21, 19, 20, 17, 18 and 22 are all still ahead, and they are"
echo "      the population where admission pressure would bite. A denominator that"
echo "      excludes the risky cases proves nothing — the same trap SPEC 240 hit."
echo "      DECIDE AFTER the heavy arms run: if refusals stay at 0 through them,"
echo "      this item retires on evidence rather than on argument."
echo

# 3. Analysis-only inputs: safe once nothing is running, no build implications.
item "baselines for the 3 unmeasured models (SPEC 165)"
echo "      EDITS: farm/bench/runner.py — SPEC 398 CORRECTS THIS. The item was"
echo "             filed as \"(none — a measurement run)\" and the script that"
echo "             prepares it INSERTS FOUR _arm() REGISTRATIONS before running,"
echo "             so it mints a harness build like any other runner.py edit."
echo "             It was staged in after_grid.sh on the strength of that wrong"
echo "             label; unstaged now. It must ride the SINGLE batched edit"
echo "             with items 1, 2, 5, 9, 10, 11 and 13 (SPEC 339)."
# §359: a prompt read from a redirected stdin answers "no" without being asked.
# `after_grid.sh` runs this checklist with stdin on a log file, so this item was
# permanently declined by a question nobody saw. It now runs as a STAGE there;
# here, say which it is rather than silently defaulting.
if [ -t 0 ]; then
  read -r -p "      run close_premium_gap.sh now? [y/N] " a
  [ "${a:-N}" = "y" ] && bash scripts/close_premium_gap.sh
else
  echo "      not a terminal — not prompting. after_grid.sh runs this as stage 4/7."
fi
echo

item "precision ladder at 32K (SPEC 192/193)"
echo "      EDITS: (none — a measurement run)"
if [ -t 0 ]; then
  read -r -p "      run precision_at_32k.sh now? [y/N] " a
  [ "${a:-N}" = "y" ] && bash scripts/precision_at_32k.sh
else
  echo "      not a terminal — not prompting. after_grid.sh runs this as stage 5/7."
fi
echo

# 5. Same file as [1] and [2], so it must ride the SAME edit. Listed last
#    because it is the smallest and the only one that saves time rather than
#    fixing a wrong number -- but it is NOT optional to sequence: a third
#    separate runner.py edit would mint a third build.
item "retry trigger ignores success (SPEC 224) — MANUAL, SAME EDIT as [1]+[2]"
echo "      EDITS: farm/bench/runner.py + farm/bench/report.py"
echo "      runner.py:1242 retries on ctx_outcome == CTX_OVERFLOW without asking"
echo "      whether the cell PASSED."
echo ""
echo "      THE NUMBERS IN THIS ITEM WERE TYPED AND WENT STALE (SPEC 331). It read"
echo "      \"6 retries, 9.0 GPU-min, 1.37% of wall, and both verdicts agreed"
echo "      every time\". As of 2026-08-28 it is TEN retries and the verdicts do"
echo "      NOT agree: SIX replaced a success with a failure, and because"
echo "      select_canonical prefers the un-clipped row -- the retry -- THE"
echo "      FAILURE WINS. Live figures are computed in FINDINGS' RETRYCOST block;"
echo "      do not re-type them here."
echo ""
echo "      So this is not a cost item. Six cells the arms SOLVED are recorded as"
echo "      failures: arm 7 x2, and one each for 8, 9, 15, 22."
echo "      Fix (cause): add \`and not row.get(\"success\")\` to the trigger."
echo "      Fix (rows already written): select_canonical must prefer a SUCCESS"
echo "      over an un-clipped failure. Separate line, same edit window."
echo "      Verify after: no row with overflow_retry_of whose immediately-prior"
echo "      row of the same cell_id has success=True."
echo

# 6. NOT a code change — a re-measurement. Analysis-only until it lands, so it
#    does not ride the runner.py edit; it does need an idle card.
item "re-measure coder-14b footprint at 8K and 16K (SPEC 263)"
echo "      EDITS: (none — a re-measurement)"
echo "      EVIDENCE: results/model_footprints.json by_context static_mib ·"
echo "                rates derived in scripts/render_vram.py, not typed here"
echo "      The admission estimate is a straight line through two anchors:"
echo "      weights_mib IS the measured static footprint at 4,096, and"
echo "      kv_mib_per_1k is the 4K->32K slope. Exact at both ends by"
echo "      construction; at 16,384 — THE CONTEXT THIS GRID RUNS AT — the worst"
echo "      case is coder-14b at -368 MiB, derived BELOW measured, which"
echo "      under-reserves: admission believes the arm fits in less than it takes."
echo ""
echo "      The obvious fix does not work. Holding 16K out and interpolating from"
echo "      8K and 32K improves the MEAN error 97.2 -> 74.6 MiB and leaves the MAX"
echo "      essentially alone, 368 -> 350. coder-14b resists every fit."
echo ""
echo "      WHY, and why this is a measurement task and not a formula task:"
echo "        coder-14b marginal cost per 1K ctx: 176.2 -> 212.1 -> 146.5 MiB"
echo "        qwen35-4b  (well-behaved, for contrast):  36.5 ->  23.0 ->  23.0"
echo "      KV cache is LINEAR in context. A rate that rises then falls is not a"
echo "      KV curve, so at least one of coder-14b's three points is wrong, or"
echo "      something non-KV (allocator granularity, a different KV quant at that"
echo "      size) moves with context. No interpolation can fix points that are"
echo "      mutually inconsistent — re-measure before re-fitting."
echo ""
echo "      ACCEPTANCE CORRECTED (SPEC 264). The first version demanded the three"
echo "      marginal rates come back MONOTONE NON-INCREASING. That test fails 10"
echo "      of 12 models, so it was wrong about the physics, not about coder-14b:"
echo "      pure linear KV gives a CONSTANT marginal rate, and a rate that RISES"
echo "      with context is the norm here — consistent with a compute buffer that"
echo "      grows alongside KV. Rising is not the anomaly."
echo "      Nor is falling-then-flat (polaris-4b, qwen35-4b: 36.5 -> 23.0 -> 23.0);"
echo "      the first segment is inflated because weights_mib at 4K already carries"
echo "      base overhead."
echo "      PREPARED (SPEC 360): bash scripts/refit_footprint_peak.sh"
echo "      Re-measures coder-14b AND a well-behaved control at all four"
echo "      contexts, n=3 each, and reports the marginal rates NEXT TO the"
echo "      repeat spread -- a peak smaller than the spread is not a peak, and"
echo "      one more single measurement could never have said which. It writes"
echo "      results/footprint_refit.json and does NOT promote: model_footprints"
echo "      is an INPUT to admission, so adopting a new curve is a separate"
echo "      written decision. after_grid.sh runs it as stage 6/8."
echo ""
echo "      THE ANOMALY IS AN INTERIOR PEAK — a rate that rises and then falls."
echo "      Exactly two models show one: coder-14b (176.2 -> 212.1 -> 146.5, a"
echo "      65.6 MiB/1K drop, MATERIAL) and gemma-4b (2.0 -> 4.0 -> 2.9, 1.1, noise"
echo "      at that scale). Verify after: coder-14b'\''s rates must be monotone in"
echo "      ONE direction — no interior peak. Any monotone sequence is acceptable."
echo

# 7. A ONE-LINE DOCSTRING, and it still cannot run early: farm/tools.py is not
#    in _ANALYSIS_ONLY, so editing it mints a harness build (SPEC 154/243). The
#    text is wrong, not the code -- deferred because the cost of being wrong in a
#    comment is lower than the cost of orphaning a running grid.
item "two docstrings assert a property SPEC 15 retracted (SPEC 289)"
echo "      EDITS: farm/tools.py + farm/bench/tasks_a.py"
echo "      EVIDENCE: source grep · RE-VERIFIED 2026-08-28 (SPEC 289 guard is green)"
echo "      _parse_pytest_summary's docstring justifies parsing the summary line"
echo "      rather than the exit code because \"test_pass_rate is a headline"
echo "      quality metric\". SPEC 15 rule 1 binds the opposite: it is NEVER a"
echo "      headline number and never enters a derived ratio."
echo "      THE CODE IS RIGHT AND STAYS. Collapsing '1 of 40 failed' and '40 of"
echo "      40 failed' into one value is bad for a diagnostic too. Only the stated"
echo "      REASON is retracted. Replace with: a metric that cannot tell those"
echo "      apart diagnoses nothing. (INTERFACES.md carried the same sentence and"
echo "      was fixed immediately -- docs are not hashed.)"
echo "      SECOND SITE, found by the guard and not by reading: it is in"
echo "      farm/bench/tasks_a.py:123, whose _pass_rate docstring opens with"
echo "      the single word Headline. Same retracted property, different"
echo "      file, and no shared wording -- which is why a grep for the"
echo "      tools.py sentence would never have found it."
echo "      FIX BOTH IN ONE EDIT: they are hash-covered, so two edits mint"
echo "      two builds for what is one correction."
echo "      Verify after: grep -rn 'headline' farm/tools.py  -> no claim that"
echo "      test_pass_rate is one; scripts/verify_findings.py SPEC 289 goes GREEN."
echo

# 8. MEASUREMENT-AFFECTING, and the only item here that could corrupt a NUMBER
#    rather than a document. Hash-covered, so it waits.
item "a pytest timeout is graded as 'failed every test' (SPEC 293)"
echo "      EDITS: farm/bench/fixtures_b/_util.py"
echo "      farm/bench/fixtures_b/_util.py:run_pytest returns a PytestRun on"
echo "      TimeoutExpired too -- rc=124, '<<TIMEOUT>>' appended to stdout, and"
echo "      whatever outcomes it parsed, which under load is NONE. PytestRun."
echo "      pass_rate then returns 0.0 for an EMPTY outcome map, and tasks_b"
echo "      writes that into test_pass_rate. NOTHING checks rc==124."
echo ""
echo "      So a grading timeout is indistinguishable from a suite that ran and"
echo "      failed everything. SPEC 15 already ruled that 'could not run' and"
echo "      'ran and failed' must not collapse; this is that collapse arriving"
echo "      through the timeout path, which the exit-code argument never covered."
echo ""
echo "      LATENT, NOT REALIZED: zero occurrences across every graded cell on"
echo "      disk, and each of the 57 zero-pass-rate rows carries substantive"
echo "      grade_detail. Verifier SPEC 293 is the tripwire holding that true."
echo ""
echo "      FIX: give PytestRun a timed_out flag; pass_rate returns None (not"
echo "      0.0) when the run did not complete; graders propagate None so the"
echo "      cell reads 'not measured' rather than 'scored zero'."
echo "      Verify after: a forced 1-second timeout on a real fixture yields"
echo "      test_pass_rate None, not 0.0."
echo

# 9. Two dead consumers. Hash-covered (runner.py AND escalation.py), and the
#    only reason this is not urgent is that the deliverable they serve is
#    descoped -- which is also why it would have been found too late.
item "escalations and cloud_used have no writer at all (SPEC 295)"
echo "      EDITS: farm/bench/runner.py + farm/recipes/escalation.py"
echo "      runner.py reads notes.get(\"escalations\") -- escalation.py writes"
echo "      \"escalated\". runner.py reads notes.get(\"cloud_used\") --"
echo "      escalation.py writes \"cloud_avoided\" (and with inverted polarity)."
echo "      RunContext.note is a plain dict assignment: no aliasing, no fallback."
echo ""
echo "      NOT unexercised (SPEC 294) -- UNWRITABLE. Both fields would stay at"
echo "      their defaults with the cloud fully enabled and arm 24 running. The"
echo "      other two cloud fields, cloud_unavailable and cloud_failure_class,"
echo "      ARE wired, which is why the family reads as coherent: half of it"
echo "      works and the half that does not is the half SPEC 6 calls a"
echo "      first-class result."
echo ""
echo "      DOWNSTREAM: report.py:204 counts successes-without-the-cloud off"
echo "      cloud_used. Correct today only because nothing uses the cloud; it"
echo "      would silently count cloud-assisted successes as local ones."
echo "      No data to correct -- arm 24 has never run a cell."
echo ""
echo "      FIX: settle on ONE name per concept. Suggest the recipe write"
echo "      cloud_used (bool) and escalations (int count) directly, keeping"
echo "      cloud_avoided as the human-facing note; or have the row builder read"
echo "      the names the recipe actually writes. Do not add a translation layer:"
echo "      a third name for the same thing is how this happened."
echo "      Verify after: run arm 24 with a stub cloud agent and confirm the row"
echo "      shows escalations>=1 and cloud_used=true; SPEC 295's expected list"
echo "      shrinks to []."
echo

# 10. A RENAME, and the least urgent item here -- nothing reads the field yet.
#     Listed because "nothing reads it yet" is exactly the state in which a
#     conflation is cheap to fix and invisible to everyone.
item "residency_mode is the planner's answer, not the arm's (SPEC 296)"
echo "      EDITS: farm/bench/runner.py"
echo "      EVIDENCE: tournament.jsonl · computed live in FINDINGS DEPLOY — figures here may lag"
echo "      runner.py:808 writes residency_mode from fit.get(\"mode\", ...) --"
echo "      the ADMISSION PLANNER's strategy. declared_residency is the arm's"
echo "      architecture. They agree on 645 of 702 completed cells, which is why"
echo "      any spot-check confirms the field; on 57 they disagree and the row"
echo "      keeps the planner's answer:"
echo "        23-TDR  declares hybrid      row records concurrent   32 cells"
echo "        19-TDR  declares sequential  row records concurrent   25 cells"
echo ""
echo "      BEHAVIOUR IS FINE. 23-TDR carries router_pinned, hybrid_pinned,"
echo "      specialist_loaded and specialist_released on 31 of 32 cells -- the"
echo "      daemon really ran. This is a REPORTING conflation."
echo ""
echo "      COST WHEN IT BITES: the daemon candidate's cells file as concurrent,"
echo "      flattening the comparison SPEC 6 deliberately keeps separate -- the"
echo "      daemon shape against the both-resident one (arm 23 vs arm 5). No"
echo "      error would appear; the groups would just be wrong."
echo ""
echo "      FIX: rename the row field to fit_mode and add a separate"
echo "      residency_mode carrying the arm's architecture, or drop the row field"
echo "      and read declared_residency. NOT a translation layer (see item 9)."
echo "      Verify after: no completed cell has declared_residency !="
echo "      residency_mode; SPEC 296's expected count goes to 0 of N."
echo

# 11. THE BIGGEST ITEM ON THIS LIST. Everything above is a document or a name;
#     this one changes what every success rate means.
item "an infrastructure crash is scored as an arm failing (SPEC 300)"
echo "      EDITS: farm/recipes/base.py + farm/bench/runner.py"
echo "      EVIDENCE: tournament.jsonl · computed live in FINDINGS INFRA — figures here may lag"
echo "      Recipe._guarded catches EVERY exception, notes it, returns the"
echo "      partial answer. For a TIMEOUT that is right: an arm too slow to"
echo "      finish did fail the task, and SPEC 9.5 says an arm that could not"
echo "      run records why. The same except-clause also catches"
echo "        RuntimeError: ollama 500: llama-server process has terminated"
echo "        ResidencyError: eviction did not take"
echo "      which are not results about an architecture."
echo ""
echo "      MEASURED: 74 of 739 completed cells (10.0%) invoked NO model at all"
echo "      -- zero input tokens, zero output tokens -- and all 74 carry a"
echo "      failure note the row never promotes. status done, success false,"
echo "      counted in the denominator."
echo ""
echo "      UNEVEN, WHICH IS WHY IT IS A LEADERBOARD PROBLEM:"
echo "        19-TDR  24 of 25 cells dead   published 0.040"
echo "        21      12 of 28              published 0.000"
echo "        25       2 of 28              published 0.643 -> 0.692 over live"
echo "      Every published rate is a FLOOR, and the arms that crashed most are"
echo "      penalised most."
echo ""
echo "      THE HARNESS ALREADY KNOWS: _guarded sets timeout on one branch and"
echo "      failed on the other. The difference between 'too slow' and 'the"
echo "      model server died' exists at the moment it happens and is gone by"
echo "      the time it reaches a row."
echo ""
echo "      FIX: promote the distinction. A cell whose failure note is an"
echo "      infrastructure fault AND which invoked no model gets its own status"
echo "      (ST_INFRA), is excluded from success denominators, and is re-queued."
echo "      Keep timeouts exactly as they are -- they ARE results."
echo "      THE CORRECTION IS A RE-RUN, NOT A RECOMPUTATION: a cell where"
echo "      nothing ran holds no measurement to recover."
echo "      Verify after: no completed cell has model_invocations==0; SPEC 300"
echo "      reports 0 dead cells; leaderboard rates rise and 19-TDR is re-run."
echo

# 12. The suspected CAUSE of item 11, and a trade nobody priced.
item "evict-then-load may be what kills the daemon (SPEC 302)"
echo "      EDITS: farm/recipes/base.py"
echo "      EVIDENCE: tournament.jsonl · computed live in FINDINGS INFRA — figures here may lag"
echo "      MEASURED: sequential arms lose 52.8% of their cells (38/72);"
echo "      concurrent lose 5.7% (37/654); hybrid 3.1%. Cells recording an"
echo "      eviction die at 29.8% against 8.7% for cells that do not."
echo ""
echo "      MECHANISM THAT FITS: evict_all returns as soon as the daemon accepts"
echo "      the unload; swap_to starts the load immediately; the driver has not"
echo "      finished releasing. settle_gpu exists for exactly this and is"
echo "      DELIBERATELY NOT CALLED inside evict_all -- the comment says a fixed"
echo "      nap there would inflate swap_s with time the architecture does not"
echo "      actually spend. That keeps a 1.9 s number honest. The apparent bill"
echo "      is the cells that produce no number at all."
echo ""
echo "      RESOLVED 2026-08-28 (SPEC 305). Arm 22 looked like a refutation --"
echo "      also sequential, also swapping, 1 of 22 cells lost. Holding the FIRST"
echo "      MODEL fixed and varying only the eviction separates the two factors:"
echo "        qwen35-4b first : 6.8% (14/207) -> 43.8% (14/32) when it evicted"
echo "                          z=+6.05, p=1.4e-09"
echo "        router-0.6b     : 3.1% (1/32)   ->  4.5% (1/22)   z=+0.27, p=0.79"
echo "      EVICTION IS HARMFUL ONLY WHEN A BIG ENOUGH COLD LOAD FOLLOWS IT."
echo "      Arm 21 loads a 4B planner first; arm 22 loads a 0.6B router. The"
echo "      counterexample was the CONTROL, not a refutation."
echo ""
echo "      FIX IF CONFIRMED: settle OUTSIDE the timed region. Measure unload,"
echo "      wait for free VRAM to stop rising, THEN start the load clock. swap_s"
echo "      keeps its meaning (unload + cold load, no driver wait) and the load"
echo "      no longer races the release. Do NOT put a fixed nap in the measured"
echo "      path -- the original comment is right about that."
echo "      Verify after: with the first model held fixed, the evict/no-evict"
echo "      gap for qwen35-4b closes (it is 6.8% vs 43.8% today); swap_s stays"
echo "      ~1.9 s rather than jumping. Checking the pooled sequential rate is"
echo "      NOT sufficient -- pooling is what hid this for a day."
echo

# 13. The other half of item 11, and it changes the ORDER of the leaderboard.
item "status error/done means excluded/counted, not arm/not-arm (SPEC 311)"
echo "      EDITS: farm/bench/runner.py"
echo "      EVIDENCE: tournament.jsonl · computed live in FINDINGS INFRA — figures here may lag"
echo "      113 cells carry status: error and sit OUTSIDE every denominator in"
echo "      the document -- 77 of them TimeoutError. Meanwhile 78 cells carry"
echo "      status: done, invoked NO model, and are counted as that arm failing."
echo "      SPEC 9.5 says the opposite of both: a timeout IS a result about the"
echo "      arm; a crashed server is NOT."
echo ""
echo "      AND THE DOCUMENTED BRANCH HAS NEVER FIRED. Recipe._guarded catches"
echo "      asyncio.TimeoutError, notes it and returns the partial answer so it"
echo "      is \"never swallowed into a missing row\". ZERO completed cells carry"
echo "      that timeout note. Every timeout in this build takes the other path"
echo "      and becomes exactly the missing row the docstring forbids."
echo ""
echo "      UNEVEN, SO IT MOVES THE ORDER:"
echo "        arm 4      7 of 30 excluded   0.565 -> 0.433"
echo "        arm 5-TDR  7 of 30            0.522 -> 0.400"
echo "        arm 25     2 of 30            0.643 -> 0.600"
echo "        arms 1-TDR, 2, 5, 21, 23: no timeouts, lose nothing"
echo ""
echo "      FIX: classify by WHO produced the outcome, not by where the"
echo "      exception was caught. A cell the ARM failed (timeout, bad output)"
echo "      counts. A cell the INFRASTRUCTURE failed (server died, eviction did"
echo "      not take) is excluded and re-queued. That single rule fixes items 11"
echo "      and 13 together and makes _guarded's timeout branch reachable."
echo "      Verify after: zero completed cells with model_invocations==0; the"
echo "      timeout note appears on completed cells; per-arm rates move and the"
echo "      published order is recomputed ONCE, not per-reader."
echo

# 14. The gate that decides whether a cell runs at all, admitting inside its
#     own error bars. Costs GPU-hours right now, every hour the MoE arms run.
item "require_fit admits inside its own estimation error (SPEC 319)"
echo "      EDITS: farm/runtime.py (require_fit)"
echo "      EVIDENCE: tournament.jsonl · computed live in FINDINGS INFRA — figures here may lag"
echo "      MEASURED, by headroom band at admission:"
echo "        negative (admitted in DEFICIT)   3/142 dead =  2.1%  4 arms"
echo "        0-250 MiB                       24/ 25 dead = 96.0%  19-TDR"
echo "        250-1,000                       29/ 37 dead = 78.4%  19, 20"
echo "        1,000-4,000                     15/222 dead =  6.8%"
echo "        4,000+                          36/418 dead =  8.6%"
echo "      THE SIGN OF THE HEADROOM IS THE OPPOSITE OF A SAFETY SIGNAL."
echo ""
echo "      CONFOUND STATED: the tight-positive bands are almost entirely the MoE"
echo "      arms. The DEFICIT row is not -- four arms, 142 cells -- and on its own"
echo "      it settles that a negative headroom is not dangerous, which is enough"
echo "      to retire the number as a gate."
echo ""
echo "      FOR SCALE: moe-30b-a3b is admitted with 163 MiB of headroom on a"
echo "      14,557 MiB requirement (1.1%), while item 6 records the footprint"
echo "      model reading 368 MiB BELOW measured for coder-14b at this context."
echo ""
echo "      FIX: (a) a MINIMUM HEADROOM FLOOR -- refuse admission below the"
echo "      footprint model's own worst measured error, not below zero; (b) make"
echo "      need_mib honest, since it is pessimistic by GIGABYTES for multi-model"
echo "      arms (142 cells ran fine in deficit) and optimistic for the MoE."
echo "      Do (a) first: it is one comparison and it stops the bleeding."
echo "      Verify after: no cell is admitted with headroom below the floor; the"
echo "      0-250 and 250-1,000 bands empty rather than dying."
echo

# 15. NOT a code fix -- a MEASUREMENT the brief asked for and nobody ran.
item "the controls never ran 18 of the 30 tasks (SPEC 325/326/329)"
echo "      EDITS: (none — a measurement run)"
echo "      EVIDENCE: baselines+tournament · derived list asserted by SPEC 329 each audit"
echo "      The brief asks for 9 controls on the 30-task suite. They ran TWELVE."
echo "      432 rows = 9 arms x 12 tasks x 4, and PLAN Phase 4 reads DONE because"
echo "      its bar is 108 (arm,task) pairs -- 9 x 12, the plan's own subset."
echo ""
echo "      THE BASELINES ARE THE DENOMINATORS. Every \"better than what?\" in the"
echo "      report resolves to them, so every arm-vs-best-constituent comparison"
echo "      is confined to those twelve BY DESIGN -- including §288's premium,"
echo "      which read the 28-vs-12 mismatch as a scheduling artefact."
echo ""
echo "      PREPARED: bash scripts/controls_full_suite.sh"
echo "      9 arms x 18 tasks x 3 repeats = 486 cells, ~7 GPU-h at the measured"
echo "      baseline pace (median 8.6 s/cell). Settings match the existing"
echo "      baselines exactly so the rows pool into one 30-task control set."
echo "      It refuses at exit 3 while a runner is live."
echo ""
echo "      UPDATED 2026-08-28 (SPEC 338): --arms every INCLUDES the base-*"
echo "      controls, and the grid has already written 32 control rows into"
echo "      tournament.jsonl at 16,384 context. So the TASK gap is closing by"
echo "      itself, at the ARMS OWN CONTEXT, which also closes the context caveat"
echo "      this item used to carry."
echo ""
echo "      WHAT THIS SCRIPT STILL UNIQUELY GIVES: n=3 at 8,192, poolable with the"
echo "      existing baselines. What the grid gives: n=1 at 16,384, directly"
echo "      comparable with the arms. TWO CONTROL SETS, TWO QUESTIONS — run this"
echo "      one for repeat depth, not for coverage."
echo "      Verify after: baselines.jsonl holds 30 distinct tasks; SPEC 325/326"
echo "      rows close; the premium can be recomputed on a shared 30-task suite."
echo

echo "=== after all fifteen: bash scripts/audit_all.sh ==="
echo "Expect: the precision ceiling to move off 8/10 rungs, 5 more arms to become"
echo "comparable in the premium table, and Q-SWEEP to leave the excluded list."

# 16. NOT a code fix -- an ARTEFACT the controls cannot run without.
item "one of the nine controls cannot run at all (SPEC 355)"
echo "      EDITS: (none — a model re-pull, or a written retirement)"
echo "      EVIDENCE: 30 of 30 base-iquest cells status=blocked, 0 model_invocations"
echo ""
echo "      base-iquest is blocked deliberately and correctly:"
echo '        "broken runtime artifact for [iquest-7b] -- evidence about the'
echo '         quantized build, not the model"'
echo "      That reason is right. The consequence is that the brief's \"9 controls"
echo "      on the 30-task suite\" tops out at EIGHT until the artefact is replaced."
echo ""
echo "      Until §355 this cost nothing visible, because the coverage ledger"
echo "      counted its thirty pairs and published base-iquest as a control with"
echo "      the full suite. The pairs existed; the measurements did not."
echo ""
echo "      PREPARED (SPEC 361): bash scripts/protocol_reprobe.sh"
echo "      The block was measured ONCE and never re-measured. The re-probe"
echo "      asks the live daemon the same two questions -- does it accept the"
echo "      tools field, and can it answer 2+2 at all -- for every pulled"
echo "      model, and reports where the declared table disagrees. It decides"
echo "      this item either way: if the block reproduces, retire in writing"
echo "      with a fresh receipt; if it does not, 30 cells are being blocked"
echo "      by a classification that no longer holds. after_grid stage 6/9."
echo ""
echo "      TWO WAYS TO CLOSE IT, both acceptable, neither silent:"
echo "        (a) re-pull iquest-7b at a quant that loads, re-run its 30 cells"
echo "        (b) retire the control IN WRITING and restate the target as 8"
echo "      Silent absence is a launch blocker — a control that is missing for a"
echo "      known reason is fine; one that is missing and counted is not."

# 17. NOT a code fix I can make now -- a RECLASSIFICATION the re-probe earned.
item "two models are driven under stale, weaker protocols (SPEC 410)"
echo "      EDITS: farm/toolproto.py (the PROTOCOL dict)"
echo "      EVIDENCE: results/protocol_reprobe.json · 14 probed, 0 unreachable"
echo ""
echo "      §361's re-probe ran and found the table has aged:"
echo "        gemma-4b     declared 'prompted'  measured 'coerced'"
echo "        xlam-3b-fc   declared 'xlam'      measured 'coerced'"
echo "      Both now report tools_field=accepted with 1 extracted call. The"
echo "      runtime used to REFUSE the tools field for both -- HTTP 400 for"
echo "      gemma3 and HTTP 500 for xLAM's format -- and toolproto worked around"
echo "      it. Ollama has since gained that support; the workaround remains."
echo ""
echo "      WHY IT MATTERS: the file itself calls 'prompted' and 'xlam'"
echo "      \"strictly weaker: no grammar constrains the output, so malformed"
echo "      calls are likelier\". These two models have been SCORED under a"
echo "      handicap the runtime no longer imposes. xlam-3b-fc is the one §20"
echo "      records as \"a function-calling SPECIALIST that was scoring zero"
echo "      because the runtime rejected its output format\" -- the harness was"
echo "      the thing that could not speak, and now it is the only one still"
echo "      speaking the old way."
echo ""
echo "      NOT DONE HERE: farm/toolproto.py is hash-covered, so this mints a"
echo "      build and rides the batched edit with items 1, 2, 5, 9, 10, 11, 13."
echo "      Re-run the affected arms after it lands; the old rows are not"
echo "      comparable to the new ones (SPEC 154)."

# 18. NOT a code fix -- a MEASURED DEGRADATION with no owner yet.
item "the agent loop's context grew 38x on the same prompt (SPEC 413)"
echo "      EDITS: UNDECIDED — the fix is a design decision, not a line. This"
echo "             is deliberately NOT filed as \"(none)\": that label means a"
echo "             measurement run with a prepared script (§359/§399), and an"
echo "             undecided design question is a third thing. Classifying it"
echo "             as a measurement would put it in a queue nothing can run."
echo "      EVIDENCE: logs/gw_test.json vs the 2026-08-27 checkpoint"
echo ""
echo "      Same gateway, same arm, same one-word prompt \"ping\":"
echo "        2026-08-27   6,939 prompt tokens -> \"pong\""
echo "        2026-08-29 261,684 prompt tokens -> \"\" (empty, finish_reason stop)"
echo ""
echo "      arm 25 runs an agentic trajectory over THIS REPOSITORY, and this"
echo "      repository's own records are now most of what it reads: SPEC.md is"
echo "      930 KB and LOOP_STATE.md 579 KB, both grown by the work of"
echo "      documenting the work. THE PROJECT DOCUMENTING ITSELF DEGRADED THE"
echo "      DELIVERABLE IT DOCUMENTS, and the answer went from a word to nothing."
echo ""
echo "      §369 hit the same wall in the RAG index and solved it by tail-"
echo "      indexing. The agent loop has no equivalent bound: nothing caps what"
echo "      a trajectory may ingest, so the ceiling is the size of the tree."
echo ""
echo "      NOT DECIDED HERE. Options are a per-file cap, a skip-list for the"
echo "      project's own logs, or a context budget per trajectory -- each"
echo "      changes what the arm IS, so each mints a build and needs measuring"
echo "      against the existing corpus rather than being switched on."

echo ""
echo "=============================================================="
echo "=== ADDED 2026-08-30, THE WIDENED-PASS SESSION ==="
echo "=============================================================="
echo ""
echo "      SPEC 532. These were queued in docs/BOUNDARY_RUNNER_PATCH_PLAN.md"
echo "      and NOT here. SPEC 508 found five amendments that said 'queued at"
echo "      the boundary' while the PLAN named none of them; this is the same"
echo "      failure one level down -- the plan named ten and THE SCRIPT THAT"
echo "      RUNS AT THE BOUNDARY named none. A document is not a queue. This"
echo "      file is the queue, because this file executes."
echo ""
item "SPEC 499/506 — a cell that produced NOTHING must not read 'done'."
echo "      CONDITION IS \`failed AND no output\`, NEVER \`failed\` alone: 54 of"
echo "      the 203 flagged cells generated, one of them 30,566 tokens. The"
echo "      earlier wording would have voided those 54 real measurements."
echo "      EDITS: farm/bench/runner.py. Rides the batched edit."
echo ""
item "SPEC 501/503 — correct model_footprints.json for moe-30b-a3b."
echo "      EDITS: results/model_footprints.json (DATA, no build) + a re-measure decision."
echo "      Declared 13,977 MiB, served 17,697, LARGER THAN THE CARD. Its"
echo "      by_context entry reads OFFLOAD_SILENT: the number records how much"
echo "      FIT, not how much is needed."
echo ""
echo "      DO NOT 'RE-MEASURE WITH THE MODEL RESIDENT' — the first draft of"
echo "      this item said that and IT CANNOT BE DONE (SPEC 534). Served 17,697"
echo "      MiB against a 16,303 MiB card is a 1,394 MiB DEFICIT: this model is"
echo "      never resident on this hardware at any context. The three real"
echo "      options, and only the operator picks:"
echo "        (a) mark the entry UNFITTABLE so require_fit refuses in seconds"
echo "            instead of admitting and letting the cell time out (SPEC 502);"
echo "        (b) pull a smaller quant of the same model — the deficit is only"
echo "            1,394 MiB, so a Q3 variant fits, but it is a DIFFERENT MODEL"
echo "            and every sparse row already recorded is against this one;"
echo "        (c) retire the sparse arms on this card and say so in writing."
echo ""
echo "      qwen35-4b (+308) and gemma-4b (+289) are"
echo "      understated too, and qwen35-4b is the WINNING arm's model."
echo "      VERIFY: bash scripts/check_footprints.py -- 0 understated."
echo ""
item "SPEC 502 — refuse fast, and stop scheduling unservable arms."
echo "      EVIDENCE: logs/after_grid.log timeout lines + results/footprint_audit.json"
echo "      EDITS: farm/bench/runner.py — require_fit refusal path. Rides the batched edit."
echo "      A cell against a model larger than the card does not fail fast, it"
echo "      TIMES OUT: 19-TDR cost 2.51 GPU-h over 30 cells, mean 302 s."
echo "      Three such arms is ~7.5 h of a 20.5 h pass."
echo ""
item "SPEC 512 — a timeout must record what it spent. NOT A HOIST (SPEC 535)."
echo "      EVIDENCE: results/tournament.jsonl (185 timeout rows, zero priced fields)"
echo "      EDITS: farm/bench/runner.py — the outer wait_for at ~L758. Rides the batched edit."
echo "      wall_s is charged back by charge_timeouts(); gpu_seconds_active and"
echo "      power_wh are NOT, so S/GPU-min and S/Wh price 185 cells at zero."
echo "      Unevenly: arm 10 times out on 27% of its cells, arm 25 on 5%."
echo ""
echo "      TRACED BEFORE QUEUEING, because the obvious fix does not work:"
echo "      \`build_row\` returns early on \`not payload[\"ok\"]\` at ~L1069 and"
echo "      reads \`tele = payload[\"telemetry\"]\` at L1072, THREE LINES LATER."
echo "      That looks like a three-line hoist. It is not: the hard-kill path"
echo "      returns {ok: False, killed: True, error: ...} WITH NO TELEMETRY KEY"
echo "      AT ALL (~L892). The child was killed holding it; there is nothing"
echo "      in the payload to hoist above the branch."
echo ""
echo "      SCOPE UPDATED (SPEC 559): the hard-kill path had NEVER fired when"
echo "      the note below was written. ONE ROW NOW CARRIES status 'killed' --"
echo "      arm 13, d-04-race-ordering-bug, hard kill at 375s (315 + 60 grace),"
echo "      zero output, no gpu_seconds. So BOTH halves are in scope: the"
echo "      parent sampler for the outer timeout, AND the kill path, whose"
echo "      payload carries no telemetry at all. SPEC 535 was not wrong, early."
echo ""
echo "      TRACED AGAIN, ONE LAYER DEEPER (SPEC 536), AND IT IS SMALLER THAN"
echo "      THAT. The hard-kill path has NEVER FIRED: zero rows in the corpus"
echo "      carry status 'killed'. All 185 timeouts come from the runner's OUTER"
echo "      \`asyncio.wait_for\` at L758, and the code there is:"
echo ""
echo "          with Sampler(interval=0.5) as sampler:"
echo "              result = asyncio.run(_go())      # <-- raises here"
echo "          wall = time.time() - t0"
echo "          ..."
echo "          tele = inner or sampler.summary()    # never reached"
echo ""
echo "      THE PARENT SAMPLER IS ALREADY RUNNING AND ALREADY HAS THE DATA."
echo "      The raise propagates past the line that reads it. Nothing new has"
echo "      to be built and no child change is needed: catch the timeout around"
echo "      \`asyncio.run(_go())\`, keep \`sampler.summary()\`, and build the row"
echo "      with it."
echo ""
echo "      AND THE INNER HANDLER IS DEAD CODE (SPEC 537). It catches the"
echo "      timeout, notes it, and returns a PARTIAL ANSWER -- 'a timeout is a"
echo "      RESULT (SPEC 9.5)' in its own comment. It cannot fire: it uses the"
echo "      TASK's timeout_s and every task declares 900-1500s, while the"
echo "      runner's outer budget is 147-525s. THE OUTER GUARD IS 2-10x"
echo "      TIGHTER AND ALWAYS WINS, on every task, at every budget."
echo ""
echo "      So the 185 cells lost more than telemetry: they lost the PARTIAL"
echo "      ANSWER _best_partial(ctx) would have returned, ungraded and"
echo "      unrecorded. The right fix is therefore not just 'keep the sampler"
echo "      summary' -- it is to make the outer path do what the inner one was"
echo "      written to do: note the timeout, keep the partial, keep the"
echo "      telemetry, and record the cell as a RESULT rather than an error."
echo ""
item "SPEC 516 — re-run arm 2 with --rerun-failures."
echo "      EVIDENCE: results/tournament.jsonl 02:43:40-49Z, 16 VRAMError rows, arm 2"
echo "      EDITS: none — a RE-RUN: `--arms 2 --rerun-failures`, before any harness edit."
echo "      16 cells lost to VRAMError when a hand-made farm/auto request"
echo "      evicted the tournament's model. Arm 2 has 14 of 30 tasks."
echo ""
item "SPEC 498 — run scripts/prove_detectors.sh; closes PHASE 3."
echo "      EDITS: none — runs scripts/prove_detectors.sh once the card is free."
echo "      Fixed (async), refuses a live runner by design. Phase 3's bar is"
echo "      that each detector fired ON PURPOSE; 314 incidental truncations"
echo "      and 2 incidental offloads are not a provocation."
echo ""
item "SPEC 517 — verify the gateway's shared-card notice end to end."
echo "      EVIDENCE: logs/gateway.log + a live /v1/chat/completions response"
echo "      EDITS: none — a live request against server/gateway.py, card free."
echo "      served_during_run needs a completion request, which is what item"
echo "      20 cost 16 cells to learn. Only /health and /v1/models verified."
echo ""
item "SPEC 518 — decide the gateway's policy. li SUBSTITUTES (answers"
echo "      EDITS: server/gateway.py — only after the operator picks a policy."
echo "      with a resident model, evicts nothing); the gateway only ANNOUNCES."
echo "      Three options are written in the plan. OPERATOR'S CALL."
echo ""
item "SPEC 496/497 — arm the VRAM gate in deepen_all_competitors.sh."
echo "      EDITS: scripts/deepen_all_competitors.sh — a shell script, no build."
echo "      15 scripts execute a runner and ZERO arm the gate."
echo ""
item "SPEC 476 — stage settle_testing_routing.sh in after_grid.sh."
echo "      EDITS: scripts/after_grid.sh — a shell script, no build."
echo "      The audit's one standing red: guarded but unqueued."
echo ""
item "SPEC 541 — SPEC.md crossed MAX_BYTES today; the index is half"
echo "      EVIDENCE: results/rag_corpus_ab.json + LOCAL_INTELLIGENCE.md MEASURED block"
echo "      EDITS: li/rag/index.py — only after the operator picks (a), (b) or (c)."
echo "      paperwork. Measured: 46% code, 28% the project's own records,"
echo "      25% generated receipts. SPEC.md is 1,174,252 B against a"
echo "      1,000,000 B MAX_BYTES, so §369 tail-indexing has engaged."
echo "      The threshold was crossed by this session's own writing."
echo ""
echo "      WHAT IS ACTUALLY DROPPED (SPEC 545 — the first answer was wrong):"
echo "      the prefix is the FIRST 170,169 B and the earliest \`## §n\`"
echo "      heading is at 322,666 B, so EVERY AMENDMENT IS STILL INDEXED."
echo "      What is gone is the SPECIFICATION PROPER — the title, §0 Central"
echo "      hypothesis, §1 Hardware ground truth, §2 Model slate, through §71:"
echo "      216 headings. li ask can reach the amendments and not the"
echo "      document they amend."
echo ""
echo "      NOT DECIDED HERE — each option changes what li can answer:"
echo "        (a) skip results/*.json — BETTER ON BOTH MEASURED AXES, AND"
echo "            UNTESTED ON THE ONE IT REMOVES (SPEC 542 -> 547 -> 548)."
echo "            code@1 133->137, record@3 105->111, index 25% smaller."
echo "            §542 called this pointless from the code column alone and"
echo "            was wrong. BUT: neither axis asks about a RECEIPT, which is"
echo "            exactly what (a) deletes. Building a fair receipt query set"
echo "            was tried and abandoned -- keys yield \"keys present\","
echo "            \"no key\", \"real key\", which nobody would ask. So (a) is"
echo "            better on what was measured and UNMEASURED ON ITS OWN COST."
echo "        (b) split SPEC.md by amendment range — THE TARGETED ONE"
echo "            (SPEC 543). Measured ladder, n=161 docstring queries:"
echo "              full                       2,693 chunks   133  83%"
echo "              -receipts                  2,033          134  83%"
echo "              -SPEC.md+LOOP_STATE.md     2,008          137  85%"
echo "              -all .md                   1,891          139  86%"
echo "              -both records -receipts    1,348          141  88%"
echo "            TWO FILES ACCOUNT FOR TWO THIRDS of the prose penalty:"
echo "            dropping SPEC+LOOP alone gets +4 of the +6 that dropping"
echo "            EVERY .md gets, and keeps README, PLAN, FINDINGS and"
echo "            LOCAL_INTELLIGENCE reachable — which a user does ask about."
echo "        (c) raise MAX_BYTES — MEASURED AND IT COSTS (SPEC 544)."
echo "            1,000,000 -> 3,000,000 adds 73 chunks (the front of SPEC.md"
echo "            that tail-indexing currently drops) and LOSES THREE QUERIES:"
echo "            134/161 -> 131/161, 83% -> 81% on code retrieval."
echo "            BOTH HALVES NOW MEASURED (SPEC 546). The missing query set"
echo "            was built from the 181 headings in the DROPPED prefix:"
echo "              MAX_BYTES 1,000,000   SPEC.md in top-3 for 101/181  56%"
echo "              MAX_BYTES 3,000,000                       164/181  91%"
echo "            So (c) is +35 POINTS on record queries for -2 on code."
echo "            Not \"a trade, not a win\" as this item said an hour ago:"
echo "            A STRONGLY ASYMMETRIC TRADE. And note the floor is 56%, not"
echo "            zero -- the amendments discuss the same subjects, so the"
echo "            topics survive even where the original sections do not."
echo ""
echo "      (b) AND (c) ARE OPPOSITES. (b) improves code retrieval by removing"
echo "      the records; (c) improves record retrieval by indexing more of"
echo "      them. The decision is not about the index. IT IS ABOUT WHAT li IS"
echo "      FOR -- code assistance or project archaeology -- and that is the"
echo "      operator\'s call, now with both numbers on the table."
echo ""
item "SPEC 540 — LATENT, and item 20 depends on it. --rerun-failures"
echo "      EDITS: farm/bench/runner.py — filter the status map on self.harness."
echo "      builds {cell_id: status} from every row on disk with no build"
echo "      filter, so the LAST row written decides. 199 cell_ids exist at"
echo "      more than one build, 44 disagree about status -- and in ZERO"
echo "      cases does the last-written status differ from the current"
echo "      build's, because appends are chronological. IT IS CORRECT BY"
echo "      ACCIDENT, NOT BY RULE. One line: filter on self.harness."
echo ""
item "SPEC 539 — the offload baseline ignores the harness build."
echo "      EVIDENCE: results/tournament.jsonl harness fields (873 baseline keys, 120 cross-build)"
echo "      EDITS: farm/bench/runner.py — key load_baselines on the harness too."
echo "      \`load_baselines()\` scans EVERY row on disk and keys on"
echo "      (arm, task, vram_state) with NO build filter, taking the smallest"
echo "      num_ctx as the yardstick. Measured: 873 baseline keys, 120 (14%)"
echo "      sourced from a DIFFERENT build across 6 distinct builds, and 386"
echo "      rows carry one. Those cells' OFFLOAD_SILENT verdict was decided"
echo "      against throughput measured under different code."
echo ""
echo "      This matters because OFFLOAD_SILENT is not a cosmetic flag: SPEC 503"
echo "      is the footprint it corrupted. A detector whose yardstick drifts"
echo "      across builds is the SPEC 529 shape exactly -- a condition that"
echo "      occurred, was recordable (the harness is on every row), and was"
echo "      folded into a classification."
echo ""
echo "      FIX: key the baseline on the harness too, or record which build the"
echo "      baseline came from so a cross-build comparison is visible instead"
echo "      of silent. EDITS: farm/bench/runner.py — rides the batched edit."
echo ""
echo "      ORDER — AND ITEM 20 GOES FIRST, NOT AFTER 16 (SPEC 533):"
echo ""
echo "      The first draft of this list said '20 after 16 so the re-run records"
echo "      correctly'. THAT IS BACKWARDS. \`harness_hash()\` covers every"
echo "      farm/**/*.py that is not analysis-only, runner.py is not, and"
echo "      \`config_hash\` carries the harness -- so SPEC 499/506 and SPEC 512 MINT A NEW"
echo "      BUILD. Re-running arm 2's 16 cells after them lands those cells at a"
echo "      different build from the other 794 of the same pass, and"
echo "      \`resolve_by_task\` gives newest-wins outright: one arm would be"
echo "      resolved from 16 new cells and 14 old ones."
echo ""
echo "      RULE: a re-run of cells from a COMPLETED pass must precede every"
echo "      harness-minting edit in the same boundary. Otherwise the repair"
echo "      splits the thing it repairs."
echo ""
echo "      Cited by SPEC number, not list position (SPEC 557): converting these"
echo "      to the auto-numbering \`item\` function shifted every one of them by"
echo "      three, because there were eighteen prior items and not fifteen. A"
echo "      SPEC number is stable; a position in a list someone appends to is not."
echo ""
echo "      1. SPEC 516      re-run arm 2              — same build as the pass"
echo "      2. SPEC 501/503  footprints, then SPEC 502 — data first, the fix"
echo "                                                   informs the skip"
echo "      3. SPEC 499/506 + 512 + 496/497            — one batched runner edit"
echo "      4. SPEC 498, SPEC 517                      — need the card free"
echo "      5. SPEC 518, SPEC 476                      — decisions, no build effect"
