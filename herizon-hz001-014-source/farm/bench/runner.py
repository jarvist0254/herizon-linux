"""Tournament executor -- (arm x task x repeat x context x vram_state) -> one JSONL row each.

DESIGN RULES, and why each one exists:

* **One cell, one row, written immediately.**  The full grid is ~18,000 cells at
  minutes apiece; a tournament that has to restart from zero because the desktop
  rebooted is a tournament that never finishes.  The append-only JSONL *is* the
  checkpoint, so resume is "which cell_ids already exist at this config_hash".
* **A killed cell still writes a row.**  SPEC 9.5: silent absence is a failure.
  A hung arm that vanishes from the results file reads downstream as "this arm
  had fewer, better cells" -- which is exactly backwards.  Every non-result gets
  a status and a written reason.
* **Hard kill means a separate process.**  A wedged HTTP read inside an asyncio
  task cannot be cancelled from a thread; only SIGKILL on a child is honest.
* **Context outcome is classified on EVERY cell, never sampled.**  A result that
  depends on an undetected silent offload invalidates every VRAM number in the
  tournament (SPEC 3.1), so the classification is mandatory work, not an option.
* **Raw traces are stored.**  vram_seconds and power_wh are integrals; storing
  only the reduction means any later ratio needs the whole tournament re-run
  (SPEC 10.5 forbids that).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import traceback
from dataclasses import replace as _dc_replace, asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from farm import config
from farm.telemetry import integrals, trapezoid   # re-exported: report.py and tests use them

SCHEMA_VERSION = 1
DEFAULT_OUT = config.RESULTS_DIR / "tournament.jsonl"
CONTEXT_LADDER: tuple[int, ...] = (4096, 8192, 16384, 32768)
VRAM_STATES: tuple[str, ...] = ("dirty", "reclaimed")

# Context-sweep outcomes (SPEC 3.1), recorded verbatim.
OK = "OK"
OOM_HARD = "OOM_HARD"
OFFLOAD_SILENT = "OFFLOAD_SILENT"
CTX_TRUNCATED = "CTX_TRUNCATED"
CTX_OVERFLOW = "CTX_OVERFLOW"   # the CONVERSATION outgrew the window it was given

# Cell statuses.  Anything that is not `done` carries a `reason`.
ST_DONE = "done"
ST_KILLED = "killed"          # exceeded the hard per-cell deadline
ST_ERROR = "error"            # the arm raised
ST_INFRA = "infra"             # serving infrastructure failed before an arm result
ST_BLOCKED = "blocked"        # could not even start (no recipe, no fixture, VRAM gate)
ST_SKIPPED = "skipped"        # deliberately not attempted, with a reason

# The recipe guard owns the advertised task deadline.  This small outer grace
# is only for returning that guard's durable partial result through the child
# process; it never increases time available to generate a model answer.
RECIPE_RESULT_GRACE_S = 15


def recipe_timeout_with_grace(task_timeout_s: int) -> int:
    """Allow the inner recipe timeout to serialize its result before hard kill."""
    return max(1, int(task_timeout_s)) + RECIPE_RESULT_GRACE_S


# ==========================================================================
# Arm registry -- the 25 executable arms of SPEC 4, plus the declared extras
# ==========================================================================
@dataclass(frozen=True)
class ArmSpec:
    """One tournament contestant.  `klass` is the SPEC 10.4 reporting class."""

    id: str
    klass: str
    layout: str
    topology: str
    models: tuple[str, ...]
    residency: str                 # concurrent | sequential | hybrid | single
    sweep: bool = True
    sparse: bool = False           # arms 19/20: NEVER averaged into the dense board
    tdr: bool = False              # test-driven-repair modifier layered on
    core: bool = True              # part of the headline 25
    notes: str = ""
    profile_id: str | None = None
    selection_manifest_hash: str | None = None


def _arm(*a, **kw) -> ArmSpec:
    return ArmSpec(*a, **kw)


A7, A3, A4 = config.ANCHOR_7B, config.ANCHOR_SMALL_A, config.ANCHOR_SMALL_B

ARMS: dict[str, ArmSpec] = {a.id: a for a in [
    _arm("1",  "C1", "1x 14B",        "single agent",              ("coder-14b",), "single"),
    _arm("2",  "C2", "1x 14B",        "builder->review->repair",   ("coder-14b",), "single"),
    _arm("3",  "C3", "2x 7B",         "builder + critic",          (A7, "qwen3-8b"), "concurrent"),
    _arm("4",  "C3", "2x 7B",         "parallel panel",            (A7, "qwen3-8b"), "concurrent"),
    _arm("5",  "C4", "7B + 4B",       "small router->large worker", (A4, A7), "concurrent"),
    _arm("6",  "C4", "7B + 4B",       "small builder->large reviewer", (A4, A7), "concurrent"),
    _arm("7",  "C4", "7B + 4B",       "large planner->small executor", (A7, A4), "concurrent"),
    _arm("8",  "C5", "7B + 4B + 4B",  "router->worker->coder",     ("router-1.7b", A4, A7), "concurrent"),
    _arm("9",  "C6", "7B + 4B + 4B",  "two solvers->reviewer",     (A7, A4, "llama-3b"), "concurrent"),
    _arm("10", "C7", "7B + 4B + 4B",  "builder->critic->validator", (A7, A4, "llama-3b"), "concurrent"),
    _arm("11", "C7", "7B + 4B + 4B",  "planner->executor->validator", ("qwen3-8b", A3, A4), "concurrent"),
    _arm("12", "C5", "7B + 4B + 4B",  "router + two specialists",  ("router-1.7b", A7, A4), "concurrent"),
    _arm("13", "C8", "7B + 4B + 4B",  "two subagents->coordinator", (A7, A4, A3), "concurrent"),
    _arm("14", "C8", "3x 4B",         "planner + coder + reviewer", (A4, A3, "llama-3b"), "concurrent"),
    _arm("15", "C6", "3x 4B",         "three-way parallel panel",  (A4, "gemma-4b", "llama-3b"), "concurrent"),
    _arm("16", "C8", "3x 4B",         "specialist swarm",          (A4, A3, "llama-3b"), "concurrent"),
    _arm("17", "C8", "4x 3B",         "four-agent swarm",          (A3, "llama-3b", A4, "router-1.7b"), "concurrent"),
    _arm("18", "C8", "4x 3B",         "router + 3 specialists",    ("router-0.6b", A3, "llama-3b", A4), "concurrent"),
    _arm("19", "C11", "sparse MoE",   "single agent",              ("moe-30b-a3b",), "single", sparse=True,
         notes="3B active != 3B stored; PCIe + per-core CPU instrumented (SPEC 4.2)"),
    _arm("20", "C11", "sparse MoE",   "agentic tool loop",         ("moe-30b-a3b",), "single", sparse=True),
    _arm("21", "C10", "seq large+small", "plan->unload->execute",  ("coder-14b", A4), "sequential"),
    _arm("22", "C10", "sequential specialists", "load model per task", (A7, A4, A3, "coder-14b"), "sequential"),
    _arm("23", "C10", "resident small + seq large", "always-on router + on-demand specialist",
         ("router-0.6b", A7), "hybrid", notes="the daemon architecture"),
    _arm("24", "C11", "winning local topology", "local->tests->cloud", (A7, A4), "concurrent",
         notes="full production hierarchy; escalates to CLOUD_LADDER"),
    _arm("25", "C9", "any",           "test-driven repair loop",   (A7,), "single",
         notes="the test suite, not another LLM, is the critic"),
    # --- SPEC 4.1: TDR is a modifier, layered onto arms 1, 5, 8, 19, 23 -----
    _arm("1-TDR",  "C9", "1x 14B",       "single + tests-as-critic", ("coder-14b",), "single", tdr=True, core=False),
    _arm("5-TDR",  "C9", "7B + 4B",      "router->worker + tests",   (A4, A7), "concurrent", tdr=True, core=False),
    _arm("8-TDR",  "C9", "7B + 4B + 4B", "hierarchy + tests",        ("router-1.7b", A4, A7), "concurrent", tdr=True, core=False),
    _arm("19-TDR", "C9", "sparse MoE",   "sparse + tests",           ("moe-30b-a3b",), "single", tdr=True, sparse=True, core=False),
    _arm("23-TDR", "C9", "resident small + seq large", "daemon + tests", ("router-0.6b", A7), "hybrid", tdr=True, core=False),
    # --- SPEC 2.2: quantization is a variable ------------------------------
    _arm("Q-SWEEP", "C1", "1x 7B @ Q4/Q5/Q8", "single agent",       (A7,), "single", core=False,
         notes="does quantization or parameter count buy more per GiB?"),
    # --- C0: single-model CONTROLS (PLAN Phase 4) --------------------------
    # Not competitors.  These are the denominators: "better than a 7B alone" is
    # meaningless until a 7B alone has run the same tasks with the same tools
    # and the same grader.  Same topology as arm 1, only the weights change.
    _arm("base-3b",      "C0", "1x 3B",  "single agent, no orchestration", ("coder-3b",),   "single", core=False),
    _arm("base-4b",      "C0", "1x 4B",  "single agent, no orchestration", ("qwen3-4b",),   "single", core=False),
    _arm("base-gemma4b", "C0", "1x 4B",  "single agent, no orchestration", ("gemma-4b",),   "single", core=False,
         notes="sliding-window KV; hard-rejects tools (HTTP 400) -- read-only roles only"),
    _arm("base-7b",      "C0", "1x 7B",  "single agent, no orchestration", (A7,),           "single", core=False,
         notes="THE anchor control -- the denominator most claims are measured against"),
    _arm("base-8b",      "C0", "1x 8B",  "single agent, no orchestration", ("qwen3-8b",),   "single", core=False),
    _arm("base-iquest",  "C0", "1x 7B",  "single agent, no orchestration", ("iquest-7b",),  "single", core=False,
         notes="fourth lineage, CLI-agent targeted; vendor numbers carry a contamination flag"),
    _arm("base-polaris", "C0", "1x 4B",  "single agent, no orchestration", ("polaris-4b",), "single", core=False,
         notes="NEGATIVE CONTROL -- headline claim refuted by its own evidence file"),
    _arm("base-qwen35",  "C0", "1x 4B",  "single agent, no orchestration", ("qwen35-4b",),  "single", core=False,
         notes="polaris's own base -- without it a polaris result cannot be attributed to the finetune"),
    _arm("base-xlam",    "C0", "1x 3B",  "single agent, no orchestration", ("xlam-3b-fc",), "single", core=False,
         notes="TOOL-CALL SPECIALIST -- is the tool-executing seat better filled by a specialist?"),
]}

CORE_ARMS: tuple[str, ...] = tuple(a.id for a in ARMS.values() if a.core)
SPARSE_ARMS: frozenset[str] = frozenset(a.id for a in ARMS.values() if a.sparse)
# Historical rows for this control remain reportable, but its broken runtime
# artifact is not a candidate for a new measurement run. A fresh, successful
# protocol probe is required before removing it from this explicit retirement.
RETIRED_ARMS: frozenset[str] = frozenset({"base-iquest"})

CLASS_TITLES: dict[str, str] = {
    "C1": "Single large, high quant", "C2": "Single large + self-repair",
    "C3": "Twin mid", "C4": "Asymmetric pair", "C5": "Hierarchy", "C6": "Panel",
    "C7": "Critic/validator chain", "C8": "Small swarm", "C9": "Test-driven repair",
    "C10": "Sequential / on-demand", "C11": "Local->cloud escalation",
}

#: PLAN.md phase 5 ordering -- partial completion must still be useful.
#: C9 first (cheapest, and if tests-as-critic wins it reframes everything below);
#: C1-C3 next because they are the denominators every later claim is measured
#: against (PLAN phase 4); C11 last because sparse+cloud is the isolated arm.
CLASS_ORDER: tuple[str, ...] = ("C9", "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C10", "C11")


def class_of(arm_id: str) -> str:
    a = ARMS.get(arm_id)
    return a.klass if a else "unknown"


def arm_sort_key(arm_id: str) -> tuple[int, int, int, str]:
    """Class order first, then arm NUMBER -- "8" must not sort after "12"."""
    a = ARMS.get(arm_id)
    klass = a.klass if a else "unknown"
    ci = CLASS_ORDER.index(klass) if klass in CLASS_ORDER else len(CLASS_ORDER)
    core = 0 if (a and a.core) else 1
    head = arm_id.partition("-")[0]
    num = int(head) if head.isdigit() else 10_000
    return (ci, core, num, arm_id)


# ==========================================================================
# Provenance
# ==========================================================================
def harness_hash(root: Path | None = None) -> str:
    """Git sha of the harness, or a content hash when the tree is not a repo.

    Every row carries it so a mid-tournament code change becomes visible as a
    config_hash break instead of silently mixing two harnesses in one mean.
    """
    root = root or config.ROOT
    try:
        import subprocess
        p = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                           capture_output=True, text=True, timeout=10)
        if p.returncode == 0 and p.stdout.strip():
            dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain"],
                                   capture_output=True, text=True, timeout=15).stdout.strip()
            return p.stdout.strip()[:12] + ("-dirty" if dirty else "")
    except Exception:
        pass
    h = hashlib.sha256()
    for f in sorted((root / "farm").rglob("*.py")):
        if _analysis_only(f, root):
            continue
        try:
            h.update(f.name.encode())
            h.update(f.read_bytes())
        except OSError:
            continue
    return "sha256:" + h.hexdigest()[:12]


#: Modules that READ results but cannot change one. Editing these must not mint
#: a new harness build.
#:
#: The hash used to cover every file under `farm/`, so a change to `report.py` --
#: which only renders rows that already exist -- invalidated resume and minted a
#: build id. Arm 25 accumulated FIVE build ids that way, and SPEC 86 read them as
#: five different experiments when several were almost certainly analysis-only
#: edits with byte-identical measurement code. It also made every reporting fix
#: cost a 22-hour grid restart (HARNESS_FREEZE.md), which is the pressure that
#: makes people avoid fixing reports.
#:
#: DENY BY DEFAULT: anything not named here counts as measurement-affecting, so a
#: new module is conservatively treated as changing results until someone argues
#: otherwise. The failure this polarity prevents -- silently pooling rows from two
#: different measurement harnesses -- is far worse than an unnecessary rerun.
_ANALYSIS_ONLY = frozenset({
    "bench/report.py",          # renders rows; cannot produce one
    "routing_policy.py",        # fits a policy over finished rows
    "bench/offload_probe.py",   # side experiment, own artifacts
    "bench/sparse_probe.py",    # side experiment, own artifacts
    "bench/noop_floor.py",      # derives a floor FROM finished rows; imported
                                # only by report.py, never on the measurement
                                # path -- verified by grep, not assumed
})


def _analysis_only(f: Path, root: Path) -> bool:
    try:
        rel = f.relative_to(root / "farm").as_posix()
    except ValueError:
        return False
    return rel in _ANALYSIS_ONLY


# ==========================================================================
# Cells
# ==========================================================================
@dataclass(frozen=True)
class Cell:
    arm: str
    task: str
    repeat: int
    num_ctx: int
    vram_state: str

    @property
    def cell_id(self) -> str:
        return f"{self.arm}|{self.task}|r{self.repeat}|c{self.num_ctx}|{self.vram_state}"


def config_hash(cell: Cell, harness: str, extra: dict | None = None) -> str:
    """Identity of the *configuration* a cell was measured under.

    Resume skips a cell only when its config_hash also matches: a row produced
    by a different arm definition or a different harness is not a completed
    cell, it is a stale one, and reusing it would be the quiet kind of wrong.
    """
    arm = ARMS.get(cell.arm)
    payload = {
        "schema": SCHEMA_VERSION,
        "harness": harness,
        "cell": cell.cell_id,
        "arm": (asdict(arm) if arm else {"id": cell.arm, "unknown": True}),
        "extra": extra or {},
    }
    blob = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def arm_models(arm_id: str) -> tuple[str, ...]:
    """The models an arm ACTUALLY runs, from the recipe registry.

    `ARMS[...].models` is a hand-written declaration used for planning; the
    recipe is the thing that executes.  They had drifted on **12 of 31 arms** --
    e.g. arm 8 planned `(router-1.7b, polaris-4b, qwen35-4b)` and ran
    `(coder-3b, polaris-4b, qwen35-4b)`, and `base-7b` planned `qwen35-4b` after
    the re-seat while still running `coder-7b`.

    Everything sized off the declaration was therefore sized against the wrong
    set: the admission gate, the per-arm context, and the VRAM estimate.  The
    recorded rows were never wrong -- they carry the recipe's real models -- so
    this corrupted *scheduling*, not *results*.  Which is why it survived: a
    planning error that produces correct data leaves no trace in the data.

    Falls back to the declaration when the recipe cannot be resolved, so a
    half-built registry still plans rather than crashing.
    """
    try:
        r = resolve_recipe(arm_id)
        m = tuple(getattr(r, "models", ()) or ())
        if m:
            return m
    except Exception:
        pass
    spec = ARMS.get(arm_id)
    return tuple(spec.models) if spec else ()


def ctx_for_arm(arm_id: str, default_ctx: int) -> int:
    """Context this arm actually needs, from measured per-model floors.

    One global context is wrong in both directions at once, and expensively so:
    72% of a 60-minute sweep went on cells that clipped at 16K, thrashed and were
    discarded (SPEC 31 -- a too-small window causes the token growth that causes
    the clipping).  Meanwhile the 14B arm sat comfortably at 9K and does not even
    FIT at 32K.

    So context is a property of the ARM: the max measured floor over its models,
    but only if the arm can actually be ADMITTED at that size.  Falls back to the
    global value when no floor exists -- never guesses upward, because
    over-provisioning costs KV on every model in the arm.
    """
    try:
        import json as _json
        from farm import config as _cfg
        from farm import runtime as _rt

        fl = _cfg.RESULTS_DIR / "ctx_floors.json"
        if not fl.exists():
            return default_ctx
        floors = {f["model_key"]: f["proposed_floor"] for f in _json.loads(fl.read_text())}
        models = arm_models(arm_id)
        if not models:
            return default_ctx
        want = max((floors.get(m, default_ctx) for m in models), default=default_ctx)

        # A per-MODEL floor is the wrong unit.  Context demand is a property of the
        # ARM: arm25 runs a multi-round repair loop on the SAME model base-qwen35
        # uses single-shot, and clipped on 10 of 12 tasks at a window the model's
        # own floor calls sufficient.  Topology, not weights, sets how much history
        # accumulates.  So observed arm-level clipping overrides the model floor.
        obs = _cfg.RESULTS_DIR / "tournament.jsonl"
        if obs.exists():
            clipped_at = 0
            # Clipping is a property of (arm, MODELS), not of the arm alone.
            # The same arm id runs different fills under FARM_LEGACY_SLATE, and
            # taking the arm's observed clipping without checking the fill hands
            # the legacy run a window derived from the NEW slate's behaviour.
            # Over-provisioning is not a quality handicap, so this did not bias
            # the control -- but it costs VRAM and wall-clock for no reason, and
            # a future comparison where the fill needs MORE would be silently
            # under-provisioned in the same way.
            want_models = set(models)
            for line in obs.read_text().splitlines():
                if not line.strip():
                    continue
                r = _json.loads(line)
                if str(r.get("arm")) != arm_id or not r.get("ctx_consumed"):
                    continue
                if set(r.get("models") or ()) != want_models:
                    continue
                if int(r["ctx_consumed"]) >= int(r.get("num_ctx") or 0):
                    clipped_at = max(clipped_at, int(r.get("num_ctx") or 0))
            if clipped_at:
                want = max(want, min(32768, clipped_at * 2))
        for cand in sorted({want, default_ctx}, reverse=True):
            ok, _ = _rt.plan_fits(list(models), {m: cand for m in models})
            if ok:
                return cand
        return default_ctx
    except Exception:
        return default_ctx
def build_plan(arms: Sequence[str], tasks: Sequence[str], repeats: int,
               contexts: Sequence[int], vram_states: Sequence[str],
               *, domain_of: Callable[[str], str] | None = None,
                per_arm_ctx: bool = False) -> list[Cell]:
    """Expand the grid in execution order.

    Order is class -> arm -> vram_state -> task -> repeat -> ascending context.
    Contexts stay contiguous and ascending inside a (arm, task, repeat,
    vram_state) group because the sweep is a *ladder*: the 4K cell is the
    tok/s baseline the offload detector compares against, and an OOM at 16K
    means the 32K cell is a known-dead cell rather than an unrun one.
    vram_state groups above task because reclaiming the desktop is a machine
    state a human sets, not something to toggle per task.
    """
    ctxs = sorted(set(int(c) for c in contexts))
    cells: list[Cell] = []
    for arm in sorted(set(arms), key=arm_sort_key):
        arm_ctxs = ([ctx_for_arm(arm, max(ctxs))] if per_arm_ctx else ctxs)
        for state in vram_states:
            for task in tasks:
                for rep in range(1, repeats + 1):
                    for ctx in arm_ctxs:
                        cells.append(Cell(arm, task, rep, ctx, state))
    return cells


# ==========================================================================
# Context-sweep classification (SPEC 3.1)
# ==========================================================================
OOM_SIGNATURES = (
    "out of memory", "outofmemory", "cuda error", "cudamalloc", "oom",
    "failed to allocate", "insufficient memory", "no available memory",
    "unable to allocate", "cublas_status_alloc_failed",
)


def classify_context(*, requested_ctx: int, effective_ctx: int | None,
                     consumed_ctx: int | None = None,
                     gen_tok_s: float | None, vram_peak_mib: float | None,
                     baseline_gen_tok_s: float | None = None,
                     baseline_vram_peak_mib: float | None = None,
                     error: str | None = None,
                     offload_ratio: float = 2.0,
                     flat_vram_tol_mib: float = 256.0,
                     flat_vram_tol_frac: float = 0.05) -> tuple[str, str]:
    """Classify one cell's context outcome.  Returns (outcome, rule_that_fired).

    Precedence is deliberate and not arbitrary:

    1. A hard allocation refusal is unambiguous, so an OOM signature wins over
       everything -- there is no meaningful tok/s to interpret afterwards.
    2. A shrunken num_ctx is a *fact reported by the server*, and a truncated
       run is slow for a reason that has nothing to do with offload.  Checking
       it before the offload heuristic stops a truncation being mislabelled.
    3. OFFLOAD_SILENT is the only inferred class, and it is the dangerous one:
       >2x tok/s drop while VRAM stays flat means the layers went to system RAM
       and the arm is now lying about its footprint.  Flat is judged against
       BOTH an absolute MiB tolerance and a fraction, because 256 MiB is noise
       on a 9 GiB arm and a real move on a 500 MiB one.
    """
    err = (error or "").lower()
    if err and any(sig in err for sig in OOM_SIGNATURES):
        return OOM_HARD, "oom_error_signature"

    if effective_ctx is not None and effective_ctx > 0 and effective_ctx < requested_ctx:
        return CTX_TRUNCATED, "effective_num_ctx_below_requested"

    # 2b. The OTHER truncation, and the one that actually bites an agent loop:
    # the server honoured the window, but the CONVERSATION outgrew it, so the
    # oldest turns -- the earlier tool results the model is reasoning from --
    # were silently dropped mid-task.  CTX_TRUNCATED only ever asked "did I get
    # the window I asked for", never "did I stay inside it".  Measured on
    # qwen3-4b at 8K: consumed 9,526 of 8,192 (116%) and classified OK.
    _window = effective_ctx or requested_ctx
    if consumed_ctx and _window:
        if consumed_ctx > _window:
            return CTX_OVERFLOW, (
                f"conversation_consumed_{consumed_ctx}_exceeds_window_{_window}"
                f"_({consumed_ctx / _window:.0%})")
        if consumed_ctx == _window:
            # Landing EXACTLY on the window is the signature of clipping, not of
            # fitting: a real conversation does not terminate on a power of two by
            # chance.  The server truncated to fit, which hides how far over it
            # actually went -- so the worst overflows are precisely the ones that
            # look cleanest.  Measured: arm25/c-01 consumed exactly 16,384 and took
            # 241 s against a 15-61 s norm, and classified OK under a `>` test.
            return CTX_OVERFLOW, (
                f"conversation_consumed_exactly_the_window_{_window}"
                f"_-_clipped,_true_size_unknown")

    if (baseline_gen_tok_s and gen_tok_s is not None and baseline_gen_tok_s > 0
            and gen_tok_s > 0 and baseline_vram_peak_mib and vram_peak_mib is not None):
        drop = baseline_gen_tok_s / gen_tok_s
        delta = abs(vram_peak_mib - baseline_vram_peak_mib)
        tol = max(flat_vram_tol_mib, flat_vram_tol_frac * baseline_vram_peak_mib)
        if drop >= offload_ratio and delta <= tol:
            return OFFLOAD_SILENT, (
                f"tok_s_drop_{drop:.2f}x_ge_{offload_ratio}x_with_flat_vram_"
                f"delta_{delta:.0f}mib_le_tol_{tol:.0f}mib"
            )

    return OK, "no_rule_fired"


# ==========================================================================
# Row schema (SPEC 6, complete)
# ==========================================================================
def blank_row(cell: Cell, *, harness: str, cfg_hash: str, domain: str = "unknown") -> dict:
    """Every field SPEC 6 names, pre-populated with nulls.

    Written as one flat dict rather than nested sections so that a row is a
    self-describing record: `report.py` never has to know which section a
    metric lived in, and a null is visibly a null instead of a missing key
    that averages as zero.
    """
    arm = ARMS.get(cell.arm)
    return {
        "schema_version": SCHEMA_VERSION,
        # -- provenance --------------------------------------------------
        "cell_id": cell.cell_id,
        "config_hash": cfg_hash,
        "arm": cell.arm,
        "arm_class": arm.klass if arm else "unknown",
        "arm_topology": arm.topology if arm else None,
        "profile_id": arm.profile_id if arm else None,
        "selection_manifest_hash": arm.selection_manifest_hash if arm else None,
        "sparse": bool(arm.sparse) if arm else False,
        "tdr": bool(arm.tdr) if arm else False,
        "task": cell.task,
        "domain": domain,
        "repeat": cell.repeat,
        "num_ctx": cell.num_ctx,
        "vram_state": cell.vram_state,
        "free_vram_at_admission": None,
        "residency_mode": arm.residency if arm else None,
        "planner_residency_mode": None,
        "models": list(arm.models) if arm else [],
        "ts": None,
        "harness_git_sha_or_hash": harness,
        "status": ST_BLOCKED,
        "reason": None,
        # -- quality (SPEC 6) --------------------------------------------
        "success": False,
        "partial": 0.0,
        "test_pass_rate": None,
        "regressions": 0,
        "hallucinated": 0,
        "invalid_tool_calls": 0,
        "coerced_tool_calls": 0,
        "unnecessary_mods": 0,
        "grade_detail": None,
        # -- compute (SPEC 6) --------------------------------------------
        "vram_peak_mib": None,
        "vram_mean_mib": None,
        "vram_seconds": None,
        "vram_gb_seconds": None,
        "gpu_seconds_active": None,
        "cpu_mean_pct": None,
        "cpu_peak_pct": None,
        "ram_mib": None,
        "gpu_util_mean": None,
        "power_wh": None,
        "power_supported": None,
        # -- efficiency (SPEC 6) -----------------------------------------
        "wall_s": None,
        "ttft_ms": None,
        "gen_tok_s": None,
        "input_tokens": 0,
        "output_tokens": 0,
        "model_invocations": 0,
        "swap_s": 0.0,
        # -- context sweep (SPEC 3.1) ------------------------------------
        "ctx_requested": cell.num_ctx,
        "ctx_consumed": None,           # peak window occupancy actually reached
        # HOW each model had to be driven.  `prompted`/`xlam` are strictly weaker
        # than `native` (no grammar constrains the output), so a score is only
        # readable next to the protocol that produced it (SPEC 22).
        "protocol": None,
        "protocol_broken": False,
        "vram_shared": False,
        "overflow_retry_of": None,
        "timeout_scale": None,
        "cloud_unavailable": False,
        "cloud_failure_class": None,
        "ctx_effective": None,
        "ctx_outcome": None,
        "ctx_rule": None,
        "baseline_gen_tok_s": None,
        "baseline_vram_peak_mib": None,
        # -- escalation (SPEC 6 CAR) -------------------------------------
        "cloud_used": False,
        "escalations": 0,
        # -- raw trace, so ratios recompute without re-running -----------
        "trace": None,
        "telemetry_source": None,
        "notes": None,
    }


# ==========================================================================
# Result store
# ==========================================================================
class ResultStore:
    """Append-only JSONL.  The checkpoint IS the result file."""

    def __init__(self, path: Path = DEFAULT_OUT):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def existing(self) -> dict[str, str]:
        """{cell_id: config_hash} for every row already on disk.

        A truncated last line (power loss mid-write) is dropped, not fatal --
        the cell simply reruns, which is the whole point of cell-level rows.
        """
        out: dict[str, str] = {}
        if not self.path.exists():
            return out
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                cid = row.get("cell_id")
                if cid:
                    out[cid] = row.get("config_hash", "")
        return out

    def append(self, row: dict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def rows(self) -> Iterator[dict]:
        if not self.path.exists():
            return iter(())
        def _gen():
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
        return _gen()


def completed_cells(existing: dict[str, str], plan: Sequence[Cell],
                    hash_for: Callable[[Cell], str],
                    *, rerun_failures: bool = False,
                    statuses: dict[str, str] | None = None) -> set[str]:
    """Which planned cells are already satisfied by what is on disk."""
    done: set[str] = set()
    for cell in plan:
        cid = cell.cell_id
        if cid not in existing:
            continue
        if existing[cid] != hash_for(cell):
            continue                      # stale config -> not done
        if rerun_failures and statuses and statuses.get(cid) != ST_DONE:
            continue
        done.add(cid)
    return done


# ==========================================================================
# Cell execution
# ==========================================================================
class RecipeUnavailable(RuntimeError):
    pass


def resolve_recipe(arm_id: str):
    """Find the recipe implementing this arm.  Lazy import on purpose: the
    recipes are built by another agent and this module must import without
    them, or a half-finished harness cannot even print its own gaps."""
    if arm_id.startswith("current::"):
        from farm.bench.current_tournament import resolve_current_recipe
        return resolve_current_recipe(arm_id)
    try:
        import farm.recipes as recipes           # noqa: PLC0415
    except Exception as exc:
        raise RecipeUnavailable(f"farm.recipes not importable: {exc}") from exc
    candidates = _recipe_id_candidates(arm_id)
    getter = getattr(recipes, "get", None) or getattr(recipes, "get_recipe", None)
    failures: list[str] = []

    # Try the registry's own getter across EVERY spelling before giving up.  The
    # getter raises on an unknown id, and an earlier version let that first raise
    # escape -- which made the whole candidate mapping unreachable and failed
    # every cell with "unknown arm '5'" while `arm05` sat in the registry.
    if callable(getter):
        for cand in candidates:
            try:
                r = getter(cand)
            except Exception as exc:                       # noqa: BLE001
                failures.append(f"{cand}: {type(exc).__name__}")
                continue
            if r is not None:
                return r() if isinstance(r, type) else r

    registry = getattr(recipes, "RECIPES", None)
    if isinstance(registry, dict):
        for cand in candidates:
            if cand in registry:
                r = registry[cand]
                return r() if isinstance(r, type) else r
    raise RecipeUnavailable(
        f"no recipe registered for arm {arm_id!r} (tried {candidates}"
        + (f"; getter said {failures}" if failures else "") + ")")


def every_arms() -> list[str]:
    """Return only arms that a new full grid can actually measure.

    ``ARMS`` retains declared and historical controls for provenance; it is not
    a promise that each identifier can execute on the current harness.
    """
    selected: list[str] = []
    for arm_id in ARMS:
        if arm_id in RETIRED_ARMS:
            continue
        spec = ARMS[arm_id]
        # A model larger than the physical card cannot become runnable through
        # free-VRAM reclamation or sequential scheduling. Keep its historical
        # rows visible, but do not spend future grid cells rediscovering that.
        if any(config.MODELS[m].footprint_mib() + config.VRAM_SAFETY_MIB
               > config.GPU_TOTAL_MIB for m in spec.models if m in config.MODELS):
            continue
        try:
            resolve_recipe(arm_id)
        except RecipeUnavailable:
            continue
        selected.append(arm_id)
    return selected


def _recipe_id_candidates(arm_id: str) -> list[str]:
    """Arm ids here are SPEC 4 row numbers ("8", "8-TDR"); farm.recipes names
    classes `arm08`.  Spelling is not worth a contract amendment, so both are
    accepted and the mapping lives in exactly one place."""
    base, _, suffix = arm_id.partition("-")
    out = [arm_id, arm_id.lower(), f"arm{arm_id}", f"arm{arm_id.lower()}"]
    if base.isdigit():
        n = f"{int(base):02d}"
        stem = f"arm{n}"
        if suffix:
            tail = suffix.lower()
            out += [f"{stem}_{tail}", f"{stem}-{tail}", f"{stem}{tail}", f"{base}-{tail}"]
        else:
            out += [stem, n]
    seen, uniq = set(), []
    for c in out:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


def _child_entry(conn, cell_dict: dict, timeout_s: int) -> None:      # pragma: no cover
    """Child-process body.  Runs one cell and pipes back the measured payload.

    Runs in a child so the parent can SIGKILL a wedged arm.  Everything the
    parent needs to build a row is returned as plain data -- no live objects
    cross the pipe, because a half-dead arm's objects are exactly what would
    fail to pickle.
    """
    payload: dict[str, Any] = {"ok": False, "error": "child produced nothing"}
    try:
        payload = _run_cell_inproc(Cell(**cell_dict), timeout_s=timeout_s)
    except BaseException as exc:
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                   "traceback": traceback.format_exc()[-4000:]}
    finally:
        try:
            conn.send(payload)
        except Exception:
            pass
        conn.close()


def _run_cell_inproc(cell: Cell, *, timeout_s: int) -> dict:          # pragma: no cover
    """Actually run one cell: fixture -> sandbox -> recipe -> grade -> telemetry.

    Not unit-tested (it needs a GPU and the recipes); the pure functions it
    feeds -- classification, integration, resume, ratios -- are.
    """
    import asyncio

    from farm.bench import tasks as tasksmod
    from farm.sandbox import Sandbox
    from farm.telemetry import Sampler, free_vram_mib

    task = tasksmod.by_id(cell.task)
    recipe = resolve_recipe(cell.arm)
    # Pin the CELL's context onto the arm.  Without this the arm runs at each
    # model's ctx_default and the context sweep measures nothing (see
    # base.RunContext.num_ctx_for).  `__all__` covers every slot; an arm that
    # deliberately pins one role keeps its own per-model entry.
    _ov = dict(getattr(recipe, "ctx_override", None) or {})
    _ov["__all__"] = cell.num_ctx
    recipe.ctx_override = _ov
    ws = tasksmod.make_fixture(task)
    audit = config.LOG_DIR / "audit" / f"{cell.cell_id.replace('|', '_')}.jsonl"
    audit.parent.mkdir(parents=True, exist_ok=True)
    sb = Sandbox(ws, audit)

    free_at_admission = free_vram_mib()
    t0 = time.time()

    async def _go():
        return await asyncio.wait_for(
            recipe.run(task, sb), timeout=recipe_timeout_with_grace(timeout_s),
        )

    with Sampler(interval=0.5) as sampler:
        result = asyncio.run(_go())
    wall = time.time() - t0

    # The recipe's OWN sampler brackets generation only; the outer one also
    # spans fixture build and grading.  The inner window is the honest one for
    # a per-arm VRAM/power number, so it wins when present -- and the row says
    # which was used rather than leaving the reader to guess.
    notes = dict(getattr(result, "notes", {}) or {})
    inner = dict(getattr(result, "telemetry", {}) or {})
    tele = inner or sampler.summary()
    tele_source = "recipe_sampler" if inner else "runner_sampler"

    grade = task.grade(sb, getattr(result, "answer", ""))
    stats = list(getattr(result, "stats", []) or [])

    def _sum(attr: str) -> float:
        return sum(float(getattr(s, attr, 0) or 0) for s in stats)

    gen_tok = _sum("output_tokens")
    gen_wall = _sum("wall_s") or wall
    ctx_used = max((int(getattr(s, "num_ctx", 0) or 0) for s in stats), default=0)

    return {
        "ok": True,
        "free_vram_at_admission": notes.get("free_vram_at_admission_mib", free_at_admission),
        "telemetry": tele,
        "telemetry_source": tele_source,
        "outer_telemetry": sampler.summary(),
        "trace": sampler.raw_trace(),
        "dense": bool(getattr(result, "dense", True)),
        "notes": notes,
        "wall_s": round(wall, 3),
        "ttft_ms": (min(float(getattr(s, "ttft_ms", 0) or 0) for s in stats) if stats else None),
        "gen_tok_s": (round(gen_tok / gen_wall, 3) if gen_wall > 0 else None),
        "input_tokens": int(_sum("input_tokens")),
        "output_tokens": int(gen_tok),
        "model_invocations": int(_sum("invocations")) or len(stats),
        "invalid_tool_calls": int(_sum("invalid_tool_calls")),
        "coerced_tool_calls": int(_sum("coerced_tool_calls")),
        # SPEC 6 lists "context length consumed" as a hardware-efficiency metric
        # and it was declared-but-never-populated on every row.  MAX, not sum:
        # this is peak window OCCUPANCY, and summing it across invocations would
        # report a number larger than any context that ever existed.
        "ctx_consumed": (max((int(getattr(st_, "ctx_consumed", 0) or 0) for st_ in stats),
                             default=0) or None),
        "swap_s": float(notes.get("swap_s", 0.0) or 0.0),
        "ctx_effective": ctx_used or None,
        "residency_mode": notes.get("residency_mode") or getattr(result, "residency", None),
        "planner_residency_mode": notes.get("planner_residency_mode"),
        "models": list(getattr(result, "models", []) or []),
        "cloud_used": bool(notes.get("cloud_used", False)),
        # An arm that TRIED to escalate and was denied did not "avoid" the cloud.
        # Without this, a billing lapse would read as perfect cloud avoidance.
        "cloud_unavailable": bool(notes.get("cloud_unavailable", False)),
        "cloud_failure_class": notes.get("cloud_failure_class"),
        "escalations": int(notes.get("escalations", 0) or 0),
        "infra_failure": bool(notes.get("infra_failure", False)),
        "failure": notes.get("failure"),
        "grade": {
            "success": bool(grade.success), "partial": float(grade.partial),
            "test_pass_rate": grade.test_pass_rate, "regressions": int(grade.regressions),
            "hallucinated": int(grade.hallucinated),
            "unnecessary_mods": int(grade.unnecessary_mods), "detail": grade.detail,
        },
    }


def settle_gpu(*, reason: str = "between cells") -> dict:
    """Evict every model and WAIT for the driver to actually release the VRAM.

    `stop_all_models()` returns before the memory comes back: measured 4,481 MiB
    free at t+0.5s against 14,267 MiB at t+4s on this box.  A cell that reads
    free-VRAM in that window sees a card that looks nearly full, and the
    admission gate refuses an arm that fits perfectly well -- which is exactly
    how a tournament silently loses its most expensive arms.

    Deliberately NOT folded into the recipes' own `evict_all`: a fixed nap there
    would be charged to `swap_s` and inflate the sequential arms' measured cost
    with time the architecture does not actually spend.  The wait belongs to the
    harness, between cells, where it is nobody's result.
    """
    from farm import runtime
    from farm.telemetry import free_vram_mib

    before = free_vram_mib()
    still_loaded: list[dict] = []
    attempts = 0
    for attempts in range(1, 4):
        try:
            runtime.stop_all_models()
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": reason, "error": f"{type(e).__name__}: {e}",
                    "free_before_mib": before, "eviction_attempts": attempts}
        try:
            from farm.recipes.base import wait_for_vram_release
            wait_for_vram_release(timeout_s=25.0)
        except Exception:
            # No recipes package (or an older one): poll directly rather than
            # proceeding on a number we know is wrong.
            import time as _t
            deadline = _t.time() + 25.0
            last = before
            while _t.time() < deadline:
                _t.sleep(0.5)
                cur = free_vram_mib()
                if cur <= last + 32:
                    break
                last = cur
        # `ollama stop` is acknowledged before `/api/ps` necessarily drops the
        # model.  Poll the authoritative roster before retrying the command;
        # three immediate stop requests only reproduce the same cleanup race.
        still_loaded = runtime.loaded_models()
        for _poll in range(12):
            if not still_loaded:
                break
            time.sleep(0.5)
            still_loaded = runtime.loaded_models()
        if not still_loaded:
            break
    after = free_vram_mib()
    still_names = [m.get("name") or m.get("model") for m in still_loaded]
    return {"ok": not still_names, "reason": reason, "free_before_mib": before,
            "free_after_mib": after, "released_mib": after - before,
            "still_loaded": still_names, "eviction_attempts": attempts,
            "error": (None if not still_names else
                      f"models remained after {attempts} eviction attempts: {still_names}")}


def subprocess_executor(cell: Cell, timeout_s: int) -> dict:          # pragma: no cover
    """Run a cell in a child process with a hard kill at the deadline.

    The grace period exists so the child gets a chance to report its OWN
    timeout (which yields a far more useful reason string) before the parent
    resorts to SIGKILL and can only say "no response".
    """
    import multiprocessing as mp

    ctx = mp.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child_entry, args=(child_conn, asdict(cell), timeout_s))
    proc.start()
    child_conn.close()
    deadline = timeout_s + 60      # grace for load, fixture build, grading
    payload: dict | None = None
    if parent_conn.poll(deadline):
        try:
            payload = parent_conn.recv()
        except EOFError:
            payload = None
    if payload is None:
        proc.kill()
        proc.join(timeout=10)
        return {"ok": False, "killed": True,
                "error": f"hard kill: no result within {deadline}s "
                         f"(cell timeout {timeout_s}s + 60s grace)"}
    proc.join(timeout=15)
    if proc.is_alive():
        proc.kill()
    return payload


# ==========================================================================
# Runner
# ==========================================================================
class Runner:
    """Executes a plan, one durable row at a time."""

    def __init__(self, *, out: Path = DEFAULT_OUT, repeats: int = 3,
                 contexts: Sequence[int] = CONTEXT_LADDER,
                 vram_states: Sequence[str] = ("dirty",),
                 timeout_scale: float = 1.0,
                 executor: Callable[[Cell, int], dict] | None = None,
                 settle_between: bool = True,
                 retry_on_overflow: bool = False,
                 per_arm_ctx: bool = False,
                 shared_gpu: bool = False,
                 harness: str | None = None,
                 resume: bool = True,
                 rerun_failures: bool = False,
                 task_timeout: Callable[[str], int] | None = None,
                 domain_of: Callable[[str], str] | None = None):
        self.store = ResultStore(out)
        self.repeats = repeats
        self.contexts = tuple(sorted(set(int(c) for c in contexts)))
        self.vram_states = tuple(vram_states)
        self.timeout_scale = timeout_scale
        self.executor = executor or subprocess_executor
        # Evict + wait for the driver between arms.  Off for synthetic
        # executors in tests, which never touch the GPU.
        self.settle_between = settle_between
        # Card usage with ZERO models resident, refreshed by every settle_gpu().
        # `vram_attributable_mib` is peak-minus-baseline where the baseline is
        # taken when the recipe's Sampler starts -- which, on a WARM cell whose
        # model is already resident, ALREADY CONTAINS the model.  That reported
        # vram_peak_mib = 0 for every warm cell and made S/GB unmeasurable.
        # Attributing against the model-free floor instead fixes it.
        self._desktop_floor_mib: int | None = None
        # A cell whose conversation outgrew its window measured a TRUNCATED
        # architecture, not the architecture (SPEC 18.2).  Discarding it loses the
        # cell; keeping it pollutes the arm.  Re-running it once at the next
        # context up converts a wasted cell into a valid one -- and BOTH rows are
        # kept, because "this arm needs more than 16K" is itself a result.
        self.retry_on_overflow = retry_on_overflow
        # Each arm gets the window ITS topology needs (see ctx_for_arm).
        self.per_arm_ctx = per_arm_ctx
        # Concurrency trades ONE metric for throughput, and says so.  With two
        # runners on the card, `vram_peak - desktop_floor` attributes BOTH arms'
        # memory to each, so S/GB from these rows would be wrong -- while success,
        # partial, wall, tokens and CPU stay valid because they are per-process.
        # The controlled per-model footprints from measure_models remain the
        # authority for VRAM either way (SPEC 12), so this costs the secondary
        # measure, not the primary one.
        self.shared_gpu = shared_gpu
        if shared_gpu:
            self.settle_between = False
        self.harness = harness or harness_hash()
        self.resume = resume
        self.rerun_failures = rerun_failures
        self._task_timeout = task_timeout or self._default_task_timeout
        self._domain_of = domain_of or self._default_domain_of
        # (harness, arm, task, vram_state) -> lowest clean-context baseline.
        self._baselines: dict[tuple[str, str, str, str], dict] = {}

    # -- lookups that must not hard-require the task halves ---------------
    @staticmethod
    def _default_task_timeout(task_id: str) -> int:
        try:
            from farm.bench import tasks as tasksmod
            return int(tasksmod.by_id(task_id).timeout_s)
        except Exception:
            return 600

    @staticmethod
    def _default_domain_of(task_id: str) -> str:
        try:
            from farm.bench import tasks as tasksmod
            return tasksmod.domain_of(task_id)
        except Exception:
            return "unknown"

    def hash_for(self, cell: Cell) -> str:
        return config_hash(cell, self.harness)

    def plan(self, arms: Sequence[str], tasks: Sequence[str]) -> list[Cell]:
        return build_plan(arms, tasks, self.repeats, self.contexts, self.vram_states,
                          per_arm_ctx=self.per_arm_ctx)

    def pending(self, plan: Sequence[Cell]) -> list[Cell]:
        if not self.resume:
            return list(plan)
        existing = self.store.existing()
        statuses = {}
        if self.rerun_failures:
            statuses = {r["cell_id"]: r.get("status") for r in self.store.rows()
                        if r.get("cell_id")
                        and r.get("harness_git_sha_or_hash") == self.harness}
        done = completed_cells(existing, plan, self.hash_for,
                               rerun_failures=self.rerun_failures, statuses=statuses)
        return [c for c in plan if c.cell_id not in done]

    # -- baselines for the offload detector --------------------------------
    def _baseline_key(self, cell: Cell) -> tuple[str, str, str, str]:
        """A context baseline belongs to its measurement harness, not its name."""
        return (self.harness, cell.arm, cell.task, cell.vram_state)

    def note_baseline(self, cell: Cell, row: dict) -> None:
        """The lowest context that produced a clean OK is the sweep reference.

        Deliberately first-writer-wins on the smallest context: a later, larger
        context must be compared against a run that was definitely resident,
        otherwise a slow-because-offloaded cell becomes the yardstick and the
        detector goes permanently blind.
        """
        key = self._baseline_key(cell)
        if key in self._baselines:
            return
        if row.get("status") != ST_DONE or row.get("ctx_outcome") != OK:
            return
        if not row.get("gen_tok_s") or not row.get("vram_peak_mib"):
            return
        self._baselines[key] = {"num_ctx": cell.num_ctx,
                                "gen_tok_s": row["gen_tok_s"],
                                "vram_peak_mib": row["vram_peak_mib"]}

    def load_baselines(self) -> None:
        """Rebuild sweep baselines from disk so a resumed tournament keeps its
        yardstick.  Without this, cells run after a restart would be classified
        against nothing and silently all read OK."""
        best: dict[tuple[str, str, str, str], dict] = {}
        for row in self.store.rows():
            if row.get("harness_git_sha_or_hash") != self.harness:
                continue
            if row.get("status") != ST_DONE or row.get("ctx_outcome") != OK:
                continue
            if not row.get("gen_tok_s") or not row.get("vram_peak_mib"):
                continue
            key = (self.harness, row.get("arm"), row.get("task"), row.get("vram_state"))
            cur = best.get(key)
            if cur is None or row.get("num_ctx", 0) < cur["num_ctx"]:
                best[key] = {"num_ctx": row.get("num_ctx", 0),
                             "gen_tok_s": row["gen_tok_s"],
                             "vram_peak_mib": row["vram_peak_mib"]}
        self._baselines.update(best)

    # -- row assembly ------------------------------------------------------
    def build_row(self, cell: Cell, payload: dict) -> dict:
        row = blank_row(cell, harness=self.harness, cfg_hash=self.hash_for(cell),
                        domain=self._domain_of(cell.task))
        row["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        row["timeout_scale"] = self.timeout_scale
        row["vram_shared"] = self.shared_gpu
        try:
            from farm import toolproto as _tp                # noqa: PLC0415
            _arm = ARMS.get(cell.arm)
            _protos = {m: _tp.protocol_for(m) for m in (_arm.models if _arm else [])}
            row["protocol"] = _protos
            row["protocol_broken"] = any(v == "broken" for v in _protos.values())
        except Exception:
            pass
        base = self._baselines.get(self._baseline_key(cell))
        if base:
            row["baseline_gen_tok_s"] = base["gen_tok_s"]
            row["baseline_vram_peak_mib"] = base["vram_peak_mib"]

        if not payload.get("ok"):
            row["status"] = ST_KILLED if payload.get("killed") else ST_ERROR
            row["reason"] = payload.get("error") or "unknown failure"
            outcome, rule = classify_context(
                requested_ctx=cell.num_ctx,
                    consumed_ctx=row.get("ctx_consumed"), effective_ctx=None, gen_tok_s=None,
                vram_peak_mib=None, error=row["reason"])
            row["ctx_outcome"] = outcome
            row["ctx_rule"] = rule
            return row

        tele = payload.get("telemetry") or {}
        vram = dict(tele.get("vram_attributable_mib") or {})
        vram_abs = tele.get("vram_mib") or {}
        # Re-attribute against the model-free desktop floor.  A warm cell's own
        # Sampler baseline already contains its model, so its attributable peak
        # collapses to ~0; the floor does not move between cells and does not.
        _floor = self._desktop_floor_mib
        if _floor is not None and vram_abs.get("peak"):
            for _k in ("peak", "avg"):
                if vram_abs.get(_k) is not None:
                    _re = max(0, vram_abs[_k] - _floor)
                    if _re > (vram.get(_k) or 0):
                        vram[_k] = _re
            vram["attribution"] = "desktop_floor"
            vram["desktop_floor_mib"] = _floor
        elif vram:
            vram["attribution"] = "sampler_baseline"
        cpu = tele.get("cpu_pct") or {}
        util = tele.get("gpu_util_pct") or {}
        grade = payload.get("grade") or {}

        row.update({
            "status": ST_DONE,
            "free_vram_at_admission": payload.get("free_vram_at_admission"),
            # The manifest's `residency_mode` is the arm architecture. Keep a
            # cell-specific admission downgrade in its own field instead of
            # relabelling the architecture with the planner's choice.
            "residency_mode": row["residency_mode"],
            "planner_residency_mode": payload.get("planner_residency_mode"),
            "models": payload.get("models") or row["models"],
            # quality
            "success": bool(grade.get("success", False)),
            "partial": float(grade.get("partial", 0.0) or 0.0),
            "test_pass_rate": grade.get("test_pass_rate"),
            "regressions": int(grade.get("regressions", 0) or 0),
            "hallucinated": int(grade.get("hallucinated", 0) or 0),
            "unnecessary_mods": int(grade.get("unnecessary_mods", 0) or 0),
            "grade_detail": grade.get("detail"),
            "invalid_tool_calls": int(payload.get("invalid_tool_calls", 0) or 0),
            "coerced_tool_calls": int(payload.get("coerced_tool_calls", 0) or 0),
            # compute
            "vram_peak_mib": vram.get("peak", vram_abs.get("peak")),
            "vram_mean_mib": vram.get("avg", vram_abs.get("avg")),
            "vram_seconds": tele.get("vram_seconds"),
            "vram_gb_seconds": tele.get("vram_gb_seconds"),
            "gpu_seconds_active": tele.get("gpu_seconds_active"),
            "cpu_mean_pct": cpu.get("avg"),
            "cpu_peak_pct": cpu.get("peak"),
            "ram_mib": tele.get("ram_mib"),
            "gpu_util_mean": util.get("avg"),
            "power_wh": tele.get("power_wh"),
            "power_supported": tele.get("power_supported"),
            # efficiency
            "wall_s": payload.get("wall_s", tele.get("wall_s")),
            "ttft_ms": payload.get("ttft_ms"),
            "gen_tok_s": payload.get("gen_tok_s"),
            "input_tokens": int(payload.get("input_tokens", 0) or 0),
            "output_tokens": int(payload.get("output_tokens", 0) or 0),
            "model_invocations": int(payload.get("model_invocations", 0) or 0),
            "ctx_consumed": payload.get("ctx_consumed"),
            "cloud_unavailable": bool(payload.get("cloud_unavailable", False)),
            "cloud_failure_class": payload.get("cloud_failure_class"),
            "swap_s": float(payload.get("swap_s", 0.0) or 0.0),
            "ctx_effective": payload.get("ctx_effective"),
            "cloud_used": bool(payload.get("cloud_used", False)),
            "escalations": int(payload.get("escalations", 0) or 0),
            "trace": payload.get("trace"),
            "telemetry_source": payload.get("telemetry_source"),
            "notes": payload.get("notes"),
        })
        if (payload.get("infra_failure") and not row["model_invocations"]
                and not row["output_tokens"]):
            row["status"] = ST_INFRA
            row["reason"] = payload.get("failure") or "infrastructure failure"
        if payload.get("dense") is False:
            row["sparse"] = True
        if row["power_wh"] is None and not row["reason"]:
            row["reason"] = "power.draw unsupported on this device -> power_wh null, never estimated"

        outcome, rule = classify_context(
            requested_ctx=cell.num_ctx,
                    consumed_ctx=row.get("ctx_consumed"),
            effective_ctx=row["ctx_effective"],
            gen_tok_s=row["gen_tok_s"],
            vram_peak_mib=row["vram_peak_mib"],
            baseline_gen_tok_s=row["baseline_gen_tok_s"],
            baseline_vram_peak_mib=row["baseline_vram_peak_mib"],
            error=None,
        )
        row["ctx_outcome"] = outcome
        row["ctx_rule"] = rule
        return row

    def skip_row(self, cell: Cell, reason: str, *, outcome: str | None = None) -> dict:
        row = blank_row(cell, harness=self.harness, cfg_hash=self.hash_for(cell),
                        domain=self._domain_of(cell.task))
        row["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        row["status"] = ST_SKIPPED
        row["reason"] = reason
        row["ctx_outcome"] = outcome
        row["ctx_rule"] = "not_attempted"
        return row

    # -- the loop ----------------------------------------------------------
    def run(self, arms: Sequence[str], tasks: Sequence[str],
            *, progress: Callable[[str], None] = print) -> dict:
        plan = self.plan(arms, tasks)
        if self.resume:
            self.load_baselines()
        todo = self.pending(plan)
        progress(f"[runner] plan={len(plan)} cells, pending={len(todo)}, "
                 f"harness={self.harness}")

        # An OOM at 8K makes 16K/32K known-dead for that ladder, but they still
        # need rows -- an unrun cell and a cell that cannot run are different
        # facts and SPEC 9.5 refuses to let the second look like the first.
        dead_ladders: dict[tuple[str, str, int, str], int] = {}
        counts = {"done": 0, "killed": 0, "error": 0, "infra": 0, "skipped": 0, "blocked": 0}
        prev_arm: str | None = None
        prev_state: str | None = None

        for i, cell in enumerate(todo, 1):
            ladder = (cell.arm, cell.task, cell.repeat, cell.vram_state)
            floor = dead_ladders.get(ladder)
            if floor is not None and cell.num_ctx > floor:
                row = self.skip_row(
                    cell, f"ladder dead above {floor} ctx (OOM_HARD at {floor})",
                    outcome=OOM_HARD)
            else:
                # Refuse to run a model whose runtime artifact is broken: its
                # output is evidence about the GGUF conversion, not the model,
                # and a scored row would libel the model (SPEC 22.2).
                try:
                    from farm import toolproto as _tp0       # noqa: PLC0415
                    _a0 = ARMS.get(cell.arm)
                    _bad = [m for m in (_a0.models if _a0 else []) if not _tp0.is_usable(m)]
                except Exception:
                    _bad = []
                if _bad:
                    row = self.skip_row(
                        cell, f"blocked: broken runtime artifact for {_bad} -- evidence "
                              f"about the quantized build, not the model")
                    row["status"] = ST_BLOCKED
                    self.store.append(row)
                    counts["blocked"] = counts.get("blocked", 0) + 1
                    continue

                timeout = int(self._task_timeout(cell.task) * self.timeout_scale)
                progress(f"[{i}/{len(todo)}] {cell.cell_id} (timeout {timeout}s)")
                # Hand the cell a card that is actually free.  Skipped when the
                # previous cell was the same arm at the same residency -- a
                # hybrid/daemon arm pins its router on purpose, and evicting
                # between its own cells would measure a different architecture.
                settle: dict | None = None
                if self.settle_between and (prev_arm, prev_state) != (cell.arm, cell.vram_state):
                    settle = settle_gpu(reason=f"before {cell.cell_id}")
                    if settle.get("ok") and not settle.get("still_loaded"):
                        self._desktop_floor_mib = (
                            config.GPU_TOTAL_MIB - settle["free_after_mib"])
                    if settle.get("released_mib", 0) > 0:
                        progress(f"      settled: +{settle['released_mib']} MiB free "
                                 f"({settle['free_after_mib']} MiB)")
                    if not settle.get("ok") or settle.get("still_loaded"):
                        row = self.skip_row(
                            cell,
                            "blocked: GPU settlement did not produce a model-free card -- "
                            + str(settle.get("error") or settle.get("still_loaded")),
                        )
                        row["status"] = ST_BLOCKED
                        row["gpu_settle"] = settle
                        self.store.append(row)
                        counts["blocked"] = counts.get("blocked", 0) + 1
                        continue
                prev_arm, prev_state = cell.arm, cell.vram_state
                try:
                    payload = self.executor(cell, timeout)
                except Exception as exc:
                    payload = {"ok": False,
                               "error": f"executor raised {type(exc).__name__}: {exc}"}
                row = self.build_row(cell, payload)
                if settle:
                    row["gpu_settle"] = settle
                if row["ctx_outcome"] == OOM_HARD:
                    dead_ladders[ladder] = cell.num_ctx
                self.note_baseline(cell, row)

            self.store.append(row)
            counts[row["status"]] = counts.get(row["status"], 0) + 1

            if (self.retry_on_overflow and not row.get("success")
                    and row.get("ctx_outcome") == CTX_OVERFLOW
                    and cell.num_ctx < 32768):
                bigger = min(32768, cell.num_ctx * 2)
                progress(f"      overflow at {cell.num_ctx} -> retrying at {bigger}")
                retry = _dc_replace(cell, num_ctx=bigger)
                try:
                    rpayload = self.executor(retry, int(self._task_timeout(cell.task)
                                                        * self.timeout_scale))
                except Exception as exc:                      # noqa: BLE001
                    rpayload = {"ok": False,
                                "error": f"retry raised {type(exc).__name__}: {exc}"}
                rrow = self.build_row(retry, rpayload)
                # Mark the lineage so neither row can be mistaken for an
                # independent sample of the same configuration.
                rrow["overflow_retry_of"] = cell.cell_id
                row_id = rrow.get("cell_id")
                self.store.append(rrow)
                counts[rrow["status"]] = counts.get(rrow["status"], 0) + 1
                progress(f"      retry {row_id}: {rrow['status']} "
                         f"ctx_used={rrow.get('ctx_consumed')} "
                         f"outcome={rrow.get('ctx_outcome')}")

        progress(f"[runner] finished: {counts}")
        return {"planned": len(plan), "attempted": len(todo), **counts}


# ==========================================================================
# CLI
# ==========================================================================
def _parse_list(raw: str | None, all_values: Sequence[str]) -> list[str]:
    if not raw or raw.strip().lower() == "all":
        return list(all_values)
    return [x.strip() for x in raw.split(",") if x.strip()]


def _all_task_ids() -> list[str]:
    try:
        from farm.bench import tasks as tasksmod
        return [t.id for t in tasksmod.TASKS]
    except Exception:
        return []


def dry_run_report(plan: Sequence[Cell], *, sec_per_cell: float = 60.0,
                   sample: int = 20) -> str:
    """The cell plan without touching the GPU.  Prints what WOULD run and the
    honest wall-clock at a stated seconds-per-cell -- stated, because an
    estimate whose assumption is hidden is the kind of number this project
    exists to stop producing."""
    from collections import Counter
    lines: list[str] = []
    by_arm = Counter(c.arm for c in plan)
    by_class = Counter(class_of(c.arm) for c in plan)
    by_ctx = Counter(c.num_ctx for c in plan)
    by_state = Counter(c.vram_state for c in plan)

    lines.append(f"TOTAL CELLS: {len(plan)}")
    lines.append(f"arms={len(by_arm)} tasks={len({c.task for c in plan})} "
                 f"repeats={len({c.repeat for c in plan})} "
                 f"contexts={sorted(by_ctx)} vram_states={sorted(by_state)}")
    secs = len(plan) * sec_per_cell
    lines.append(f"estimated wall clock @ {sec_per_cell:.0f}s/cell: "
                 f"{secs / 3600:.1f} h ({secs / 86400:.2f} days) -- SERIAL, no overlap")
    lines.append("")
    lines.append("by reporting class (PLAN phase 5 order):")
    for k in CLASS_ORDER:
        if by_class.get(k):
            lines.append(f"  {k:4s} {CLASS_TITLES.get(k, ''):28s} {by_class[k]:7d}")
    lines.append("")
    lines.append("by arm (execution order):")
    for arm in sorted(by_arm, key=arm_sort_key):
        spec = ARMS.get(arm)
        tag = " [SPARSE: excluded from the dense leaderboard]" if spec and spec.sparse else ""
        lines.append(f"  {class_of(arm):4s} arm {arm:8s} {by_arm[arm]:6d} cells"
                     f"  {spec.topology if spec else '?'}{tag}")
    lines.append("")
    lines.append(f"first {min(sample, len(plan))} cells in execution order:")
    for c in plan[:sample]:
        lines.append(f"  {c.cell_id}")
    if len(plan) > sample:
        lines.append(f"  ... {len(plan) - sample} more")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser("farm.bench.runner", description=__doc__.splitlines()[0])
    ap.add_argument("--arms", default="all",
                    help="comma list of arm ids, or 'all' (the core 25), or 'every' (all runnable, non-retired arms)")
    ap.add_argument("--tasks", default="all", help="comma list of task ids, or 'all'")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--contexts", default=",".join(str(c) for c in CONTEXT_LADDER))
    ap.add_argument("--vram-state", default="dirty",
                    help="dirty | reclaimed | both (comma lists accepted)")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sec-per-cell", type=float, default=60.0)
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--rerun-failures", action="store_true")
    ap.add_argument("--shared-gpu", action="store_true",
                    help="another runner is using the GPU concurrently: skip settle_gpu and mark "
                         "every row `vram_shared` so its VRAM figures are not read as attributable")
    ap.add_argument("--ctx-per-arm", action="store_true",
                    help="give each arm the window ITS topology needs (measured floors + observed "
                         "clipping) instead of one global --contexts value")
    ap.add_argument("--retry-on-overflow", action="store_true",
                    help="a cell that overflows its window is re-run once at the next "
                         "context up; BOTH rows are kept")
    ap.add_argument("--timeout-scale", type=float, default=1.0)
    ap.add_argument("--sample", type=int, default=20)
    args = ap.parse_args(argv)

    if args.arms.strip().lower() == "every":
        arms = every_arms()
    else:
        arms = _parse_list(args.arms, CORE_ARMS)
    unknown = [a for a in arms if a not in ARMS]
    if unknown:
        print(f"unknown arms: {unknown}\nknown: {sorted(ARMS, key=arm_sort_key)}", file=sys.stderr)
        return 2

    raw_state = args.vram_state.strip().lower()
    states = list(VRAM_STATES) if raw_state == "both" else _parse_list(raw_state, VRAM_STATES)
    bad = [s for s in states if s not in VRAM_STATES]
    if bad:
        print(f"unknown vram states: {bad} (allowed {list(VRAM_STATES)})", file=sys.stderr)
        return 2

    contexts = [int(c) for c in args.contexts.split(",") if c.strip()]

    task_ids = _all_task_ids()
    if args.tasks.strip().lower() != "all":
        task_ids = _parse_list(args.tasks, task_ids)
    if not task_ids:
        try:
            from farm.bench import tasks as tasksmod
            status = json.dumps(tasksmod.SUITE_STATUS, indent=2)
        except Exception as exc:
            status = f"tasks module unavailable: {exc}"
        print("no tasks available -- the suite has not landed:\n" + status, file=sys.stderr)
        if not args.dry_run:
            return 3
        task_ids = [f"__placeholder_{i:02d}" for i in range(1, 31)]
        print("(dry-run continues against 30 placeholder task ids so the cell "
              "plan is still checkable)\n", file=sys.stderr)

    runner = Runner(out=Path(args.out), repeats=args.repeats, contexts=contexts,
                    vram_states=states, timeout_scale=args.timeout_scale,
                    retry_on_overflow=args.retry_on_overflow,
                    per_arm_ctx=args.ctx_per_arm,
                    shared_gpu=args.shared_gpu,
                    resume=not args.no_resume, rerun_failures=args.rerun_failures)
    plan = runner.plan(arms, task_ids)

    if args.dry_run:
        print(dry_run_report(plan, sec_per_cell=args.sec_per_cell, sample=args.sample))
        pend = runner.pending(plan)
        print(f"\nresume: {len(plan) - len(pend)} already on disk at this config_hash, "
              f"{len(pend)} would run")
        return 0

    try:
        from farm.bench import tasks as tasksmod
        tasksmod.validate(strict=True)
    except Exception as exc:
        print(f"REFUSING TO RUN: {exc}", file=sys.stderr)
        return 3

    runner.run(arms, task_ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
