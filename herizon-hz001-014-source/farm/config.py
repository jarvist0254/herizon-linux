"""Local AI Farm - central configuration.

Hardware target: NVIDIA RTX 5070 Ti (Blackwell, sm_120), 16,303 MiB total VRAM.

REALITY CHECK (measured 2026-08-27 05:04Z): the Windows desktop session was
already holding 7,385 MiB (Photos, Edge/WebView2, PyCharm jcef, Copilot,
OneDrive, Qwen.exe, ...), leaving only 8,611 MiB free.  Every recipe therefore
carries an explicit VRAM cost and the planner refuses to schedule a recipe it
cannot fit in the *currently free* budget.  scripts/reclaim_vram.ps1 recovers
the desktop share when a big recipe is needed.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
RUNTIME_DIR = ROOT / "runtime"
LOG_DIR = ROOT / "logs"
RESULTS_DIR = ROOT / "results"
WORKSPACE_DIR = ROOT / "workspaces"
for _d in (RUNTIME_DIR, LOG_DIR, RESULTS_DIR, WORKSPACE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Model store lives on D: (879 GB free) not E: (674 GB, holds the Rolex corpora).
OLLAMA_MODELS_DIR = Path(os.environ.get("FARM_OLLAMA_MODELS", r"D:\DevCache\ollama"))
def _detect_host() -> str:
    """WSL2 sits in its own net namespace, so 127.0.0.1 does NOT reach the
    Windows-side Ollama.  Resolve the default gateway (the Windows host) when we
    are inside WSL; use loopback everywhere else."""
    if "FARM_OLLAMA_HOST" in os.environ:
        return os.environ["FARM_OLLAMA_HOST"]
    try:
        if "microsoft" in Path("/proc/version").read_text().lower():
            import subprocess
            route = subprocess.run(["ip", "route", "show", "default"],
                                   capture_output=True, text=True, timeout=5).stdout
            gw = route.split()[2]
            return f"{gw}:11434"
    except Exception:
        pass
    return "127.0.0.1:11434"


OLLAMA_HOST = _detect_host()
OLLAMA_BASE_URL = f"http://{OLLAMA_HOST}/v1"

# --------------------------------------------------------------------------
# VRAM budget
# --------------------------------------------------------------------------
GPU_TOTAL_MIB = 16303
# Leave headroom for the compute graph + KV growth beyond the static weights.
VRAM_SAFETY_MIB = int(os.environ.get("FARM_VRAM_SAFETY_MIB", "512"))
# Hard ceiling the farm will never exceed even if more is free.
VRAM_CEILING_MIB = int(os.environ.get("FARM_VRAM_CEILING_MIB", str(GPU_TOTAL_MIB - 1200)))
# Compute-graph cost of one GENERATING model.  Measured 279-302 MiB across six
# models and an 8x context range -- context-independent and near size-independent.
# gemma-4b is the outlier at 1,170 MiB and carries its own override.
ACTIVATION_MIB = int(os.environ.get("FARM_ACTIVATION_MIB", "300"))

#: The context at which `measure_models` records `weights_mib`.  That figure is a
#: measured STATIC footprint, so it already contains this much KV; anything added
#: on top must be measured from here, not from zero (SPEC 93).
KV_BASELINE_CTX = 4096

# --------------------------------------------------------------------------
# Model registry
# --------------------------------------------------------------------------
Tier = Literal["router", "micro", "small", "mid", "large", "moe"]


@dataclass(frozen=True)
class ModelSpec:
    """One local model, addressed by its Ollama tag."""

    key: str                    # farm-internal short name
    tag: str                    # ollama pull tag
    tier: Tier
    params_b: float             # nominal parameter count (billions)
    weights_mib: int            # measured/estimated resident weight size @ quant
    ctx_default: int            # context we actually run it at
    tools: bool                 # advertises native tool/function calling
    reasoning: bool = False     # emits a thinking channel
    role_hints: tuple[str, ...] = ()
    notes: str = ""

    # Explicit GPU layer cap, passed through to Ollama as `options.num_gpu`.
    # None means "let the runtime decide", which is right for every model that
    # FITS. For a model larger than VRAM it is not: `qwen3:30b-a3b` (18.56 GB
    # against 16 GiB) does not merely run slowly under Ollama's automatic split,
    # it dies -- `llama-server ... NTSTATUS 0xffffffff`. Measured n=3, throughput
    # is non-monotone in this number and peaks well below the maximum, because
    # over-committing layers makes experts stream per token at ~18 GB/s for a
    # 3.2x throughput penalty. See SPEC 87, FINDINGS 4.
    gpu_layers: int | None = None

    # Populated from results/model_footprints.json by load_measured().  MiB of KV
    # per 1K tokens, MEASURED.  The old formula derived this from parameter count
    # (0.14 * params_b * ctx/1024) and that turned out to be simply false: measured
    # cost spans 3.1 (gemma-4b, sliding window) to 164.8 (qwen3-4b) MiB/1K with no
    # correlation to size -- a 53x spread.  Attention geometry sets KV, not params.
    kv_mib_per_1k: float | None = None

    def kv_mib(self, ctx: int | None = None) -> int:
        """MEASURED KV cost.  Raises rather than guessing: a size-derived estimate
        would rank qwen3-4b cheaper than gemma-4b at 32K, which is backwards by
        2.6x, and every co-residency decision downstream would inherit that."""
        ctx = ctx or self.ctx_default
        if self.kv_mib_per_1k is None:
            raise ValueError(
                f"{self.key} has no measured KV rate -- run "
                f"`python3 -m farm.bench.measure_models --models {self.key}` first. "
                f"KV is not predictable from parameter count on this box."
            )
        return int(self.kv_mib_per_1k * (ctx / 1024))

    def footprint_mib(self, ctx: int | None = None, *, activation: bool = False) -> int:
        """Resident cost at `ctx`.  Pass activation=True for a model that will be
        GENERATING concurrently -- measured at ~283 MiB, context-independent, and
        paid again by every model generating at the same instant.

        **The first 4K of KV used to be counted twice** (SPEC 93).  `weights_mib`
        is not bare weights: `measure_models` writes the measured *static
        footprint at 4,096 context* into it, verified 13/13 models exact.  And
        `kv_mib_per_1k` is the SLOPE between 4K and 32K, not KV from zero.  So
        `weights_mib + rate*(ctx/1024)` charges the 0-4K span twice, over-
        estimating by exactly `rate * 4` MiB -- measured at 0.1250 of the KV term
        on all 12 models, sd 0.0008, across a 55x spread in rate.  A constant
        that clean is arithmetic, not physics.

        Cost of the bug: up to 678 MiB per model (`coder-14b`), and it refused
        twelve legacy arms that fit -- the three-model legacy arms came to 15,447
        MiB against a 15,103 budget, where the truth is 14,303 with room to spare.
        """
        ctx = ctx or self.ctx_default
        try:
            # KV ABOVE the baseline already inside weights_mib.  Never negative:
            # below the baseline there is nothing measured to extrapolate from,
            # and reporting less than the measured 4K footprint would under-
            # reserve -- the one direction admission must never err in.
            kv = self.kv_mib(ctx) - self.kv_mib(KV_BASELINE_CTX)
            kv = max(0, kv)
        except ValueError:
            # Unmeasured: fall back to the old size-derived guess but mark it, so
            # an admission decision made on a guess is visibly a guess.
            kv = int(0.14 * self.params_b * (ctx / 1024))
        return self.weights_mib + kv + (ACTIVATION_MIB if activation else 0)


# Estimates below are pre-measurement placeholders.  bench/measure_models.py
# overwrites weights_mib/kv with observed values into results/model_footprints.json;
# load_measured() folds those back in so nothing downstream cites a guess.
MODELS: dict[str, ModelSpec] = {
    # ---- router / micro tier (Tier 0) ------------------------------------
    "router-0.6b": ModelSpec(
        key="router-0.6b", tag="qwen3:0.6b", tier="router", params_b=0.6,
        weights_mib=520, ctx_default=4096, tools=True, reasoning=True,
        role_hints=("route", "classify"),
        notes="Tier-0 task classifier. Cheapest thing that can emit strict JSON.",
    ),
    "router-1.7b": ModelSpec(
        key="router-1.7b", tag="qwen3:1.7b", tier="micro", params_b=1.7,
        weights_mib=1350, ctx_default=4096, tools=True, reasoning=True,
        role_hints=("route", "classify", "summarize"),
    ),
    "smol-1.7b": ModelSpec(
        key="smol-1.7b", tag="smollm2:1.7b-instruct-q4_K_M", tier="micro", params_b=1.7,
        weights_mib=1100, ctx_default=4096, tools=False,
        role_hints=("summarize",), notes="Already in the HF cache as safetensors.",
    ),

    "gemma-2b": ModelSpec(
        key="gemma-2b", tag="gemma2:2b-instruct-q4_K_M", tier="router", params_b=2.6,
        weights_mib=1700, ctx_default=4096, tools=False,
        role_hints=("route", "classify"),
        notes="Router candidate from a NON-Qwen lineage. A Qwen router that misroutes exactly "
              "the tasks a Qwen worker fails is a correlated failure; this breaks that.",
    ),

    # ---- 3B tier (Tier 1 workers) ---------------------------------------
    "coder-3b": ModelSpec(
        key="coder-3b", tag="qwen2.5-coder:3b-instruct-q4_K_M", tier="small", params_b=3.1,
        weights_mib=1960, ctx_default=4096, tools=True,
        role_hints=("code", "execute", "test-gen"),
    ),
    "llama-3b": ModelSpec(
        key="llama-3b", tag="llama3.2:3b-instruct-q4_K_M", tier="small", params_b=3.2,
        weights_mib=2020, ctx_default=16384, tools=True,
        role_hints=("critic", "docs", "log-analysis"),
        notes="Different pretraining lineage from Qwen -> genuine second lens.",
    ),

    # ---- 4B tier ---------------------------------------------------------
    "qwen3-4b": ModelSpec(
        key="qwen3-4b", tag="qwen3:4b", tier="small", params_b=4.0,
        weights_mib=2600, ctx_default=16384, tools=True, reasoning=True,
        role_hints=("plan", "critic", "execute"),
    ),
    "gemma-4b": ModelSpec(
        key="gemma-4b", tag="gemma3:4b", tier="small", params_b=4.3,
        weights_mib=3300, ctx_default=16384, tools=False,
        role_hints=("docs", "summarize"),
        notes="Third lineage (Google). No native tool schema -> prompted JSON only.",
    ),

    # ---- Amendment: T-MODEL-EXT admissions (MODEL_DOSSIER.md) ---------------
    # Neither is in the Ollama library, so both come from HF GGUF mirrors.
    "iquest-7b": ModelSpec(
        key="iquest-7b", tag="hf.co/DevQuasar/IQuestLab.IQuest-Coder-V1-7B-Instruct-GGUF:Q4_K_M",
        tier="mid", params_b=7.0, weights_mib=4720, ctx_default=4096, tools=True,
        role_hints=("code", "build", "debug", "cli-agent"),
        notes="Fourth lineage. Explicitly targets CLI/tool agents -- the closest thing in the "
              "slate to what this farm actually does. License is 'other' (iquestcoder), not OSI: "
              "read LICENSE before any redistribution. Vendor benchmarks SELF_REPORTED.",
    ),
    "polaris-4b": ModelSpec(
        key="polaris-4b", tag="hf.co/mradermacher/Polaris-V1-GGUF:Q4_K_M",
        tier="small", params_b=4.0, weights_mib=2775, ctx_default=16384, tools=True,
        role_hints=("code", "execute"),
        notes="NEGATIVE CONTROL. Qwen3.5-4B lineage claim verified against config.json and is "
              "honest, but the headline 31.4% SWE-bench Verified is NOT supported by the repo's "
              "own evidence file. Admitted to be measured, not believed -- paired head-to-head "
              "against qwen3-4b so a claim can be checked rather than cited.",
    ),

    # ---- Amendment: dossier-recommended additions -------------------------
    "xlam-3b-fc": ModelSpec(
        key="xlam-3b-fc", tag="hf.co/Salesforce/xLAM-2-3b-fc-r-gguf:Q4_K_M",
        tier="small", params_b=3.0, weights_mib=1930, ctx_default=4096, tools=True,
        role_hints=("execute", "tool-call"),
        notes="TOOL-CALL SPECIALIST. BFCL multi-turn 55.62% vs Qwen3-4B's 16.88% and qwen3:8b's "
              "41.75%, at a third of the VRAM (THIRD_PARTY, version+snapshot dated -- BFCL is "
              "unstable within a version). Asks a question the 25 arms cannot: should the "
              "tool-EXECUTING seat be a specialist rather than a smaller generalist? "
              "License cc-by-nc-4.0 -- lab use only, never redistributed.",
    ),
    "qwen35-4b": ModelSpec(
        key="qwen35-4b", tag="qwen3.5:4b", tier="small", params_b=4.0,
        weights_mib=3400, ctx_default=16384, tools=True, reasoning=True,
        role_hints=("code", "execute", "critic"),
        notes="MANDATORY control for polaris-4b: Polaris is a Qwen3.5-4B finetune, so without its "
              "base in the slate a Polaris result cannot be attributed to the finetune.",
    ),
    "qwen35-9b": ModelSpec(
        key="qwen35-9b", tag="qwen3.5:9b", tier="mid", params_b=9.7,
        weights_mib=5865, ctx_default=32768, tools=True, reasoning=True,
        role_hints=("code", "build", "debug", "review"),
        notes="Official Ollama Qwen 3.5 9B Q4_K_M. Bounded 2026-09-07 smoke "
              "verified 32K fully on the 16 GB GPU; quality is not tournament-ranked.",
    ),
    "qwen35-9b-q5": ModelSpec(
        key="qwen35-9b-q5", tag="hf.co/unsloth/Qwen3.5-9B-GGUF:Q5_K_M",
        tier="mid", params_b=8.95, weights_mib=6743, ctx_default=32768,
        tools=True, reasoning=True, role_hints=("code", "build", "debug", "review"),
        notes="Unsloth Qwen 3.5 9B Q5_K_M. Bounded 2026-09-07 smoke verified "
              "32K fully on the 16 GB GPU; quality is not tournament-ranked.",
    ),

    # ---- 7B/8B tier (Tier 2 primary local coder) -------------------------
    "coder-7b": ModelSpec(
        key="coder-7b", tag="qwen2.5-coder:7b-instruct-q4_K_M", tier="mid", params_b=7.6,
        weights_mib=4700, ctx_default=16384, tools=True,
        role_hints=("code", "build", "debug", "review"),
        notes="The anchor 7B. Best measured tool-call reliability in its class.",
    ),
    "qwen3-8b": ModelSpec(
        key="qwen3-8b", tag="qwen3:8b", tier="mid", params_b=8.2,
        weights_mib=5200, ctx_default=32768, tools=True, reasoning=True,
        role_hints=("plan", "review", "coordinate"),
    ),

    # ---- 14B tier (Tier 3, needs reclaimed VRAM) -------------------------
    "coder-14b": ModelSpec(
        key="coder-14b", tag="qwen2.5-coder:14b-instruct-q4_K_M", tier="large", params_b=14.7,
        weights_mib=9000, ctx_default=16384, tools=True,
        role_hints=("code", "build", "review"),
        notes="Single-large baseline. Only schedulable after reclaim_vram.ps1.",
    ),
    "qwen3-14b-q5": ModelSpec(
        key="qwen3-14b-q5", tag="hf.co/bartowski/Qwen_Qwen3-14B-GGUF:Q5_K_M",
        tier="large", params_b=14.8, weights_mib=10240, ctx_default=8192,
        tools=True, reasoning=True, role_hints=("plan", "review", "coordinate"),
        notes="Bartowski Qwen 3 14B Q5_K_M. Sequential use only on the 16 GB GPU; "
              "load smoke passed but quality is not tournament-ranked.",
    ),

    # ---- sparse MoE (high total params, low active) ----------------------
    "moe-30b-a3b": ModelSpec(
        key="moe-30b-a3b", tag="qwen3:30b-a3b", tier="moe", params_b=30.5,
        weights_mib=18500, ctx_default=16384, tools=True, reasoning=True,
        role_hints=("plan", "review", "coordinate"),
        gpu_layers=24,          # MEASURED optimum, n=3: 40.8 tok/s vs 12.8 at 48
                                # and 24.9 at 0. Ollama's auto split CRASHES.
        notes="~3B active. Does NOT fit 16 GiB at Q4 -> runs partially offloaded; "
              "measured as the 'is active-param count enough?' arm. Requires an "
              "explicit gpu_layers: the automatic split does not degrade, it dies "
              "(SPEC 87.2).",
    ),
}

# --------------------------------------------------------------------------
# Slot fills -- MEASURED, superseding the pre-measurement guess
# --------------------------------------------------------------------------
# The original fills were chosen from reputation plus a tool-call battery, before
# a single task had been run.  The 108-cell control pass measured them (SPEC 21):
#
#   qwen35-4b   0.63 above the no-op floor,  6/12 successes
#   polaris-4b  0.31                          4/12
#   qwen3-8b    0.17                          1/12
#   coder-7b    0.10                          0/12   <- the original ANCHOR_7B
#   coder-3b    0.04                          0/12
#   qwen3-4b    0.00                          0/12   <- the original ANCHOR_SMALL_B
#
# The anchor scored ZERO and a 4B beat it 6-0 on 75% of its VRAM, while costing
# half as much at 32K context (3,722 vs 7,020 MiB).  Keeping it as the reference
# would measure every topology through a model that cannot finish work.
#
# The originals are preserved, not deleted: arms already run against them are
# valid rows and the two fills are compared head to head as a lineage sweep.
LEGACY_ANCHOR_7B = "coder-7b"
LEGACY_ANCHOR_SMALL_A = "coder-3b"
LEGACY_ANCHOR_SMALL_B = "qwen3-4b"

# Primary seat: best measured, and it sustains a native tool loop (12.3
# invocations/cell against gemma's 2.0 ceiling -- SPEC 23.2).
# FARM_LEGACY_SLATE=1 runs the topologies on the ORIGINAL fills.  This is the
# control that separates topology from fill (SPEC 25.2): swapping one model bought
# +6 successes on arm 25 while no topology change has moved an arm off zero, so
# without it every "arm A beats arm B" is confounded with the re-seat.
_LEGACY = os.environ.get("FARM_LEGACY_SLATE") == "1"

ANCHOR_7B = LEGACY_ANCHOR_7B if _LEGACY else "qwen35-4b"
# Second and third seats.  polaris-4b is second-best measured; coder-3b holds the
# small slot because llama-3b and gemma-4b cannot sustain the loop in the roles
# that need tools.
ANCHOR_SMALL_A = LEGACY_ANCHOR_SMALL_A if _LEGACY else "coder-3b"
ANCHOR_SMALL_B = LEGACY_ANCHOR_SMALL_B if _LEGACY else "polaris-4b"

#: Alternative fill for the lineage sweep -- the same topologies re-run on the
#: original slate, so "did re-seating help?" is answerable rather than assumed.
LEGACY_SLATE = {"ANCHOR_7B": LEGACY_ANCHOR_7B,
                "ANCHOR_SMALL_A": LEGACY_ANCHOR_SMALL_A,
                "ANCHOR_SMALL_B": LEGACY_ANCHOR_SMALL_B}

# --------------------------------------------------------------------------
# Escalation ladder (Tier 4 = cloud)
# --------------------------------------------------------------------------
CLOUD_LADDER = [
    # (env var holding the key, base_url, model, label)
    ("DEEPSEEK_API_KEY", "https://api.deepseek.com/v1", "deepseek-chat", "deepseek-cheap-floor"),
    ("ANTHROPIC_API_KEY", "https://api.anthropic.com/v1", "claude-sonnet-5", "anthropic"),
]

# --------------------------------------------------------------------------
# Recipe registry -- populated by farm.recipes at import time
# --------------------------------------------------------------------------
RECIPES: dict[str, dict] = {}


def register_recipe(name: str, **meta) -> None:
    RECIPES[name] = meta


def load_measured(path: Path | None = None) -> dict[str, dict]:
    """Fold measured footprints back over the estimates.  Returns the raw dict."""
    import json

    path = path or (RESULTS_DIR / "model_footprints.json")
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    for key, obs in data.items():
        if key not in MODELS:
            continue
        spec = MODELS[key]
        # A static number captured while the runtime reports OFFLOAD_SILENT is
        # how much happened to fit on the card, not the model's requirement.
        # Never let that optimistic observation overwrite a conservative
        # declared footprint and thereby admit an impossible workload.
        ctxs = {int(c): v for c, v in (obs.get("by_context") or {}).items()
                if v.get("static_mib") and v.get("status") == "OK"}
        if not ctxs:
            continue
        patch: dict = {}
        if obs.get("weights_mib"):
            patch["weights_mib"] = int(obs["weights_mib"])

        # Derive the measured KV rate from the static curve: KV is allocated at
        # load, so the growth in static across two contexts IS the KV cost.
        if len(ctxs) >= 2:
            lo, hi = min(ctxs), max(ctxs)
            growth = ctxs[hi]["static_mib"] - ctxs[lo]["static_mib"]
            patch["kv_mib_per_1k"] = round(growth / ((hi - lo) / 1024), 2)
            # weights = static at the smallest measured ctx, minus that ctx's KV
            patch.setdefault("weights_mib",
                             int(ctxs[lo]["static_mib"] - patch["kv_mib_per_1k"] * (lo / 1024)))
        if patch:
            MODELS[key] = ModelSpec(**{**spec.__dict__, **patch})
    return data


# --------------------------------------------------------------------------
# Fold measured footprints in at import.
# --------------------------------------------------------------------------
# Without this, `kv_mib_per_1k` stays None everywhere and `footprint_mib()`
# silently falls back to the size-derived formula Amendment D discredited --
# the one that ranks qwen3-4b cheaper than gemma-4b at 32K, backwards by 2.6x.
# A measurement that exists on disk but is not loaded is worse than no
# measurement, because everything downstream reports a guess as though it were
# the measurement.  Failure to load is announced, never swallowed.
MEASURED_LOADED: dict = {}
try:
    MEASURED_LOADED = load_measured()
except Exception as _e:  # noqa: BLE001
    import sys as _sys
    print(f"[config] WARNING: could not load measured footprints: "
          f"{type(_e).__name__}: {_e} -- VRAM math will use ESTIMATES",
          file=_sys.stderr)
