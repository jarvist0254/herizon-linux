# The single batched `farm/bench/runner.py` edit — prepared, not applied

SPEC 439. §339 requires the runner.py concerns to land in **one edit**, because each one mints a
harness build and orphans every row measured between them (§154/§243). §423 then found the
batching banner had **8** concerns, not the seven that was typed — item 3 had fallen out of the
group because its `EDITS:` line carries prose after the path.

Improvising an eight-concern edit at the boundary is the riskiest single action left in the
programme. This is the plan, written while there is time, with the anchors read from the file
rather than remembered. **Nothing here has been applied.**

Order is irrelevant *within* the edit — that is the point of batching — but the verification is
per item, and each must pass before the file is saved once.

| # | SPEC | shape | anchor (read 2026-08-29) |
|---|---|---|---|
| 1 | 198 | exclude unbuildable arms from `every` | `runner.py:1353` `if args.arms.strip().lower() == "every": arms = list(ARMS)` |
| 2 | 200/202 | **decide, do not edit blind** | mechanism already in place; retire on evidence |
| 3 | 165 | four `_arm()` registrations | the `_arm(...)` table |
| 5 | 224 | retry only when the cell did not pass | `runner.py:1242` `if (self.retry_on_overflow and row.get("ctx_outcome") == CTX_OVERFLOW` |
| 9 | 295 | field names disagree across a boundary | `runner.py:810,815` read `cloud_used`/`escalations`; `escalation.py:87,89` write `escalated`/`cloud_avoided` |
| 10 | 296 | write the arm's residency, not the planner's | `runner.py:808` `getattr(result, "residency", None) or notes.get("residency_mode")` |
| 11 | 300 | an infra crash is not an arm failure | `recipes/base.py` `Recipe._guarded` + the status write |
| 13 | 311 | `error`/`done` means excluded/counted | `runner.py:1062` `row["status"] = ST_KILLED if payload.get("killed") else ST_ERROR` |

## Item-by-item

**[1] SPEC 198 — `--arms every` attempts an arm with no recipe.**
`arms = list(ARMS)` takes every *registered* arm, and `Q-SWEEP` has no recipe, so all 30 of its
cells error `RecipeUnavailable`. Change: filter `every` through `resolve_recipe`, keeping the
unbuildable names out rather than erroring 30 times.
*Verify:* `python3 -c "from farm.bench.runner import ARMS, resolve_recipe; ..."` — the list of
unbuildable arms must be non-empty and none of them may appear in an `every` expansion.

**[2] SPEC 200/202 — eviction before admission. RE-MEASURE, DO NOT EDIT.**
Measured three times, each answer different (§258). The mechanism is already in place. At the time
of writing: 0 refusals in 629 cells; of 71 admissions under 10,000 MiB free, 70 followed the same
arm (the deliberate skip). **Only 1 of 7 heavy arms had run.** This item retires on evidence when
the heavy arms finish — or becomes a real edit if refusals appear. It is on this list so the
decision is made *inside* the single edit window, not so a change is made.

**[3] SPEC 165 — baselines for 3 unmeasured models.**
Filed as "(none — a measurement run)" and mis-staged on that label (§398): the preparing script
**inserts four `_arm()` registrations**, which mints a build like any other runner.py edit. The
registrations ride this edit; the measurement run happens after it.

**[5] SPEC 224 — the retry trigger ignores success.**
`runner.py:1242` retries on `ctx_outcome == CTX_OVERFLOW` without asking whether the cell
**passed**. A passing cell that also overflowed is re-run for nothing. Change: add the success
condition. Touches `report.py` too, so that file joins this edit.
*Verify:* the RETRYCOST block's retry count must not include a cell whose first attempt succeeded.

**[9] SPEC 295 — `escalations` and `cloud_used` have no writer.**
`runner.py` reads `notes.get("escalations")` and `notes.get("cloud_used")`; `escalation.py` writes
`escalated` and `cloud_avoided` — different names, and `cloud_avoided` has **inverted polarity**.
`RunContext.note` is a plain dict assignment: no aliasing, no fallback, so both fields are
**unwritable**, not merely unexercised. Change: agree on one name per fact and fix the polarity.
*Verify:* a cell that escalates must produce a non-zero `escalations`; `cloud_used` must be true
only when the cloud was used. Cloud is descoped (§97), so this is testable only through the
escalation recipe's own unit tests.

**[10] SPEC 296 — `residency_mode` is the planner's answer.**
`runner.py:808` writes it from the admission planner's strategy; `declared_residency` is the arm's
architecture. They agree on 645 of 702 completed cells — which is why every spot-check confirmed
the field — and disagree on 57, where the row keeps the planner's answer. Change: write the arm's,
and keep the planner's under its own name if it is wanted.
*Verify:* on a cell where the planner deviates, the row's `residency_mode` must match the arm.

**[11] SPEC 300 + [13] SPEC 311 — two halves of one thing, and they must be reasoned about together.**
`Recipe._guarded` catches every exception, notes it, and returns the partial answer. For a
**timeout** that is right: an arm too slow to finish did fail the task. The same clause also
catches `ollama 500: llama-server process has terminated` — an infrastructure crash, which is not
the arm failing.
Meanwhile 113 cells carry `status: error` and sit **outside every denominator**, 77 of them
`TimeoutError`; and 78 cells carry `status: done`, invoked **no model at all**, and are counted as
that arm failing. SPEC 9.5 says the opposite of both: **a timeout is a result about the arm; a
crashed server is not.**
Change: classify by *what happened*, not by which except-clause caught it. A timeout is a graded
failure inside the denominator; an infrastructure crash is excluded and named.
*Verify:* the INFRA block's counts must move in both directions — timeouts into the denominator,
crashes out of it — and the totals must still sum.

## The edit window, not the file (§440)

The eight above are *one file*. The checklist as a whole touches **thirteen** items across
hash-covered files, and `harness_hash()` is a content hash over **every** `farm/**/*.py` outside
the analysis-only set. So the unit is not the file — it is the **window between runs**. Thirteen
edits made with no measurement in between mint **one** build; the same thirteen made around a run
mint thirteen, and orphan the rows in each gap.

That widens this plan's scope: if the other code items (7, 8, 12, 14, 17) are ready, they belong
in the *same window*, not in a later one. `farm/bench/report.py` is analysis-only and mints
nothing, so item 5's second file is free.

## ALSO AT THE BOUNDARY — arm the VRAM gate in `deepen_all_competitors.sh` (SPEC 496)

That script launches a runner and does **not** start `scripts/vram_gate.sh` beside it. The depth
run's launcher did, so the gate happened to be up when the script was written and the omission was
invisible. It exited during the boundary gap (*"no runner for ~5 min; exiting"* — correct
behaviour), leaving the widened pass unguarded for hours.

The gate exists because free VRAM once fell to 455 MiB and **348 cells were refused at admission**
when a browser opened. One line, next to the runner launch.

## AT THE BOUNDARY — run `prove_detectors.sh` (SPEC 498, closes Phase 3)

Phase 3 is the only phase PARTIAL for a reason nothing is currently working on. Its bar is that
each detector has fired **on purpose**: the 314 truncations and 2 offloads on record are all
*incidental*, and counting natural occurrences is not provoking one.

The probe existed and was broken — `LocalClient.chat` is async, called synchronously, dead on
`cannot unpack non-iterable coroutine object`. **Now fixed** (one loop, `await`, `aclose_pools`).
It cannot run yet because it over-commits the card on purpose and refuses a live runner (§396,
verified: exit 3, receipt untouched). Run it at the boundary; Phase 3 goes DONE if both fire.

## AT THE BOUNDARY — a cell that produced nothing must not read `done` (SPEC 499, corrected by 506)

**Do not implement the version this section used to carry.** It said *"`status` must not read
`done` when `notes.failed` is true"*, and that patch would silently discard 54 real measurements.

`notes.failed` is an **any-slot** flag. In a multi-model arm one slot can die while the arm still
produces a graded answer — one such cell generated **30,566 tokens at 148 tok/s**. Of the 203
flagged cells, **54 generated** and **149 produced nothing.**

The defect is the empty ones: **146 charged to an arm as a wrong answer and 3 credited as a right
one, in cells where nothing was produced**, across 29 arms. Until `status` distinguishes them,
success rate, CAR, the Pareto front and the fitted routing policy all read an empty cell as a
graded one.

**The condition is `failed AND no output`, never `failed` alone.** A crash beside 30,000 generated
tokens is a reliability event to record alongside the grade, not a reason to void it.

Scale, on the corrected population: arm 19 swings `0.037` → `1.000` **on one surviving cell**;
outside it the largest movement is **+0.055**. The routing conclusion (arm 25, 19/29) is unchanged
either way.

Disclosed meanwhile in FINDINGS.md's generated CRASHCLASS block, with checks on the disclosure.

## AT THE BOUNDARY — correct `model_footprints.json` (SPEC 501)

`moe-30b-a3b` is declared **13,977 MiB** and the daemon serves **17,697 MiB** — 3,720 MiB more
than declared, and **more than the 16,303 MiB card holds.** It can never be resident.
`require_fit` approves it on 2,326 MiB of headroom that does not exist, llama-server terminates,
and the arm is charged with a wrong answer. That is the mechanism behind the 96.2% crash rate.

`qwen35-4b` (+308 MiB) and `gemma-4b` (+289 MiB) are understated too — and `qwen35-4b` is the
winning arm's model.

Correcting the table changes admission, so it must not happen under a live run. Two decisions
belong with it: whether arms 19/20/19-TDR should be scheduled at all against a model that cannot
fit, and whether `require_fit` should refuse rather than warn — SPEC 500 measured **216 cells
admitted at negative headroom**, so today it does neither reliably.

Validator: `scripts/check_footprints.py` (read-only, safe beside a runner), receipt at
`results/footprint_audit.json`, wired into `audit_all.sh`.

## AT THE BOUNDARY — refuse fast, and stop scheduling the unservable arms (SPEC 502)

A cell against a model larger than the card does not fail fast. It **times out**: 147, 147, 147,
210, 210, 315 s and climbing, at 9–11% GPU and ~55 W, because the model is running on CPU.

Priced over this pass, on the WHOLE arm rather than its first six cells (SPEC 511.1):
arm 19-TDR alone cost **2.51 GPU-hours** — 30 cells, mean timeout **302 s**, max 525 s, still
escalating throughout. Three such arms is **≈7.5 GPU-hours**, not the 4.4 first projected from
a mean that had not settled. The same measurement also revises the pass's
own cost: **20.5 h at the observed pace, not the 11.9 h projected** (§492's family — a projection
from a mean that does not hold).

Two changes, both here rather than mid-run:

1. `require_fit` should **refuse** a model whose served size exceeds the card, in seconds, instead
   of admitting it and letting the cell hold the card until timeout. Today it admits on declared
   arithmetic and §500 measured 216 cells admitted at negative headroom, so it neither refuses
   nor warns reliably.
2. Arms whose slots name an unservable model should not be scheduled at all until the footprint
   is corrected (SPEC 501) — 97 prior cells already establish the reliability result; repeating
   it costs 4.4 h and adds nothing.

**Not done mid-run deliberately.** The pass is producing valid data for the other 26 arms, and
SPEC 470 cost a queue restart the last time a running script was disturbed. The decision belongs
with the footprint correction above, made once, at the boundary.

## WHY THESE WAIT — the cost, priced (SPEC 505)

Not "do not disturb a running queue". That rule (§470) is about editing a script while it
executes, and it does not cover this. The actual accounting:

| fix | resumes cleanly? | stops the 4.4 h waste? |
|---|---|---|
| correct `model_footprints.json` (data, under `results/`) | **yes** — `config_hash` does not carry it | **no** — §500 measured 216 cells admitted at negative headroom, so `require_fit` warns rather than refuses |
| make `require_fit` refuse / skip unservable arms (code, under `farm/`) | **no** — mints a new harness hash, and `config_hash` carries the harness | yes |

So the only effective fix restarts the pass from zero: every completed cell's identity moves
with the build. **That is what the freeze is protecting** — not process, but the comparability
of the first 71 cells with the 739 that follow. At the boundary the effective fix is free.

Priced either way: intervening now costs re-running what is done to save ≈4.4 h; waiting costs
the 4.4 h and keeps one build across the whole pass.

## RESOLVED WITHOUT THE BOUNDARY — struck from the queue (SPEC 508)

Five amendments said "queued at the boundary" and were queued **nowhere**: the plan named none of
them. They were sentences in an append-only log that nothing reads at a boundary. Audited:

| amendment | state |
|---|---|
| §471 competitor flip rate never published | **done** — `flip_rate.py` now runs the same analyser over `tournament.jsonl`; competitors flip about twice as often as the baselines, and the most unstable arm is the winner |
| §484 RAG index caches itself empty | **done** — `save()` refuses an empty index; the caller catches it narrowly and keeps the query |
| §485 sparse row blamed the margin | **done** — corrected and computed (SPEC 499/500) |
| §487 li acceptance FULL-mode label | **obsolete** — SPEC 504 measured the label true (the sweep finished 1m50s before the runner started) |
| §489 gateway drops `routed_by` | **was NOT done** — struck off on a grep that found the string in the ROUTER while the field was absent from the response envelope. Fixed and measured against a live request: `arm 25, routed_by dpe_default` (SPEC 515) |
| §488 power-cycle proof on a clean card | still needs a clean card; **genuinely** at the boundary |

None of them needed the boundary. Four were already fixable, and the fifth was already fixed.
The audit now checks that an amendment claiming to be queued is named here.

## AT THE BOUNDARY — re-run 16 arm-2 cells I destroyed (SPEC 516)

At `02:43:40–02:43:49Z`, **16 arm-2 cells failed with `VRAMError: recipe needs 11740 MiB`** —
sixteen distinct `cell_id`s, in nine seconds, all one arm.

**I caused it.** `scripts/gateway_checkpoint.sh` refuses to make a `farm/auto` request while a
runner is live, and says why in the refusal it printed to me minutes later:

> *"REFUSING: a runner is live (pid 1545714). A farm/auto request would evict the tournament's
> model or be answered by the wrong one."*

I made two such requests by hand to verify `routed_by`, without reading the guard that exists for
exactly that action. The gateway loaded `qwen35-4b`, arm 2's recipe could not fit beside it, and
admission refused sixteen cells.

The VRAM gate did not save it: its last action was at `21:51` local, and these cells died in a
nine-second window an hour later — faster than its poll.

**Recovery:** re-run with `--rerun-failures` for arm 2 at the boundary. The cells are error rows,
so a plain resume will skip them and the pass will finish with a hole in one arm.

## AT THE BOUNDARY — verify the gateway's shared-card notice end to end (SPEC 517)

`server/gateway.py` now logs a warning and returns `served_during_run: <pid>` when it serves while
a bench runner holds the card. **Only the non-loading half is verified**: `/health` and
`/v1/models` return 200 and the module imports with `_runner_live()` returning the live pid.

The field itself needs a completion request — which is precisely what §516 forbids while a runner
is live, at a measured cost of sixteen cells. So it stays **unverified by declaration** until the
card is free, rather than assumed working because the code reads correctly.

Also worth knowing: the one hand-made `farm/auto` request left a `FileNotFoundError` for its
workspace checkpoint path in `logs/gateway.log` — it returned 200 with an answer and still failed
server-side. Another thing the guard would have prevented.

## AT THE BOUNDARY — decide the gateway's policy, since `li` already has a better one (SPEC 518)

Two doors put a model on the card while a tournament runs, and they behave differently:

| door | policy while a runner is live |
|---|---|
| `li ask` / `li chat` | **substitutes** — answers with the largest model already resident, evicts nothing, and says it substituted |
| the gateway | **announces** — serves normally, logs a warning, returns `served_during_run` |

`li`'s comment gives the reasoning that beat refusing: *"The tournament runs for a day; a tool that
declines to answer for a day is not a tool."* Substitution keeps the tool useful **and** protects
the run; announcing only makes the damage attributable after it happens — which is what §516 cost
sixteen cells to learn.

The gateway is not `li`, though: it is an OpenAI-compatible endpoint feeding an editor, and
silently answering with a different model than `farm/auto` routed to would misreport what the
routing policy chose. That is the operator's call, not mine, and the options are:

1. substitute like `li`, with `substituted_for` in the envelope;
2. keep announcing;
3. refuse only when the routed arm's models are not resident.

Not decided under a live run, and not changed unilaterally in the operator's editor integration.

## AT THE BOUNDARY — this plan and `run_boundary.sh` must agree (SPEC 532/533)

Everything above is prose. **`scripts/run_boundary.sh` is what executes**, and this session's ten
items were in this file and in none of it until item 16–25 were added there. The audit now checks
that every SPEC number in a boundary heading here appears in that script.

Ordering is part of the queue, not a footnote to it: **a re-run of cells from a completed pass must
precede every harness-minting edit in the same boundary** (SPEC 533). `harness_hash()` covers every
`farm/**/*.py` that is not analysis-only, `runner.py` is not, and `config_hash` carries the harness
— so re-running arm 2 after the runner edits would land 16 cells at a new build beside 14 at the
old one, and `resolve_by_task` is newest-wins-outright.

## THE BATCHED runner.py EDIT — the 2026-08-30 concerns (SPEC 558)

These ride the same single edit to `farm/bench/runner.py`, so they mint **one** build between them.
Cited by list position because `run_boundary.sh` numbers them; the stable name is the SPEC number
beside each.

| | concern | SPEC |
|---|---|---|
| **[19]** | a cell that produced nothing must not read `done` | 499 / 506 |
| **[21]** | `require_fit` must refuse an unservable model in seconds | 502 |
| **[22]** | the outer `wait_for` must keep the sampler summary and the partial | 512 / 537 |
| **[30]** | the rerun status map must filter on `self.harness` | 540 |
| **[31]** | `load_baselines` must key on the harness too | 539 |

Five concerns, one edit, one build. Running them separately mints five builds and orphans every row
measured between them — which is the rule this section exists to enforce, and the reason the audit
refuses a batched item that is not listed here.

## URGENT ORDERING — item [13] gates a running experiment (SPEC 494)

The widened depth pass now burning **~11.9 GPU-h** exists to lift the routing fit's **common
depth** off k=1. That depth is a `min` over every competitor for a task, so **one pair stuck at a
single repeat pins its task**.

Measured from the pass's own first forty rows: **97.5% of cells complete**, and the one failure is

```
arm: 1-TDR | task: refactor.dedupe_loaders | status: error | reason: TimeoutError:
```

A `TimeoutError` is exactly what item [13] reclassifies. **If a timeout counts as a result, that
pair has two measurements and reaches depth 2. If it stays an error, the pair has one, and pins
that task at k=1 however long the pass runs.** Projecting the remaining pairs, roughly a dozen will
land this way, concentrated on the error-prone arms (`19-TDR`, `24`, `14`, `18`).

**So apply [13] BEFORE reading the pass's result.** Otherwise the published common depth is an
artefact of an unfixed classification rather than of the depth the run just bought — and the run is
the most expensive thing on the machine.

The two were designed six amendments apart and their dependency exists only because §424 made the
fit take a `min`. Nothing in the queue knows about it; this paragraph is the only place it is
written down where someone applying the patch will meet it.

## What must be true when the file is saved

1. `python3 -m pytest tests/ -q` green.
2. `harness_hash()` changes **once**. Two hashes between the first and last save means the batch
   was not a batch (§154/§243).
3. `bash scripts/audit_all.sh` clean, and the blocks that move (INFRA, RETRYCOST, DEPLOY) re-render
   from rows rather than being edited.
4. Every row measured before the edit belongs to the **previous** build; §422's breadth claim
   ("every comparison is single-harness") resets and must be re-earned by re-running the grid.
   **That is the real cost of this edit, and it is why it waits for the depth run to finish.**
