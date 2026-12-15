# Harness freeze — 2026-08-29

**The harness is frozen as of build `sha256` at this commit. No further changes to
`farm/bench/runner.py`, `farm/bench/report.py`, `farm/recipes/*` or `farm/client.py` except to fix a
defect that would *invalidate results*.**

## Why now

Every harness change moves the config hash, and the config hash is what makes the tournament
resumable. A changed hash means prior cells cannot be pooled with new ones — correctly, since they
were produced by different machinery (SPEC §30.1). The consequence compounds:

```
tournament.jsonl:  141 rows across several harness builds
full grid at the current build:  resume: 0 already on disk, 1200 would run
                                 ~22 GPU-hours
```

**Each further harness fix costs another 22 hours**, because it restarts the grid.

## What justified the churn until now

Sixty-two iterations of harness work found **seven instrument defects**, every one of which would
have corrupted published results:

`/v1` dropping `num_ctx` · attributable VRAM collapsing to 0 · `ctx_override` write-only ·
overflow reported `OK` · an outage counted as cloud avoidance · retries counted as extra samples ·
the planner sizing arms it was not running

That work was worth restarting the grid for, repeatedly, because a fast wrong answer is worth less
than a slow right one. **That trade inverts once the defects are found.** The bounded deliverables
are complete (13/14 artifacts); what remains is coverage, and coverage is the thing churn destroys.

## The freeze rule

A change is permitted only if, without it, **numbers already collected would be wrong** — not merely
less precise, less convenient, or less elegant. Specifically:

| change | permitted? |
|---|---|
| a defect that makes recorded values incorrect | **yes** — the grid is worthless otherwise |
| a new detector for a condition that has occurred | **no** — record it as a known gap and detect post hoc |
| a reporting or presentation improvement | **yes** — `report.py` reads rows, it does not produce them |
| a new metric derived from fields already recorded | **yes** — derivable post hoc, no re-run |
| a new metric needing a new recorded field | **no** — that is a new experiment, run separately |

The asymmetry is the point: **anything computed from stored rows is free to change; anything that
changes what gets stored is not.** That is why every raw input has been recorded alongside every
derived verdict throughout (SPEC §26.2) — it is what makes a freeze survivable.

## Unfrozen

`report.py`, `routing_policy.py`, `noop_floor.py`, `ctx_floors.py`, `verify_findings.py` and all
analysis are **not** frozen. They consume rows and never produce them, so they can be improved
indefinitely without costing a cell.
