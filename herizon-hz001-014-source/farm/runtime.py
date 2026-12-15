"""Inference runtime control: Ollama (primary) and llama.cpp llama-server (secondary).

Design note -- why Ollama is primary:
  * Standalone zip, no installer, no admin.  Lives entirely in runtime/ollama.
  * OpenAI-compatible /v1 with native tool calling.
  * OLLAMA_MAX_LOADED_MODELS + OLLAMA_NUM_PARALLEL give real *concurrent
    residency*, which is the whole point of the multi-model recipes.
  * keep_alive is per-request, so a recipe can pin its models for the duration
    of a run and release them the instant it ends -- exactly the control the
    VRAM-efficiency metric needs.

llama.cpp is kept as the second lens: one server per model, one port per model,
explicit --n-gpu-layers.  When the two runtimes disagree on a footprint, the
llama.cpp number is the arbiter because its allocation is not shared.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from farm import config

WIN_RUNTIME = Path(r"E:\python_gpu\local_ai_farm\runtime")
OLLAMA_EXE_WIN = WIN_RUNTIME / "ollama" / "ollama.exe"
OLLAMA_EXE_WSL = config.RUNTIME_DIR / "ollama" / "ollama.exe"
LLAMA_SERVER_WIN = WIN_RUNTIME / "llamacpp" / "llama-server.exe"


# --------------------------------------------------------------------------
# low-level helpers
# --------------------------------------------------------------------------
def _env_for_ollama() -> dict[str, str]:
    return {
        "OLLAMA_HOST": config.OLLAMA_HOST,
        "OLLAMA_MODELS": str(config.OLLAMA_MODELS_DIR),
        # The recipes need several models resident at once; without these two
        # Ollama serialises everything behind a single slot and the "swarm"
        # configurations degrade into sequential loading.
        "OLLAMA_MAX_LOADED_MODELS": os.environ.get("FARM_MAX_LOADED", "4"),
        "OLLAMA_NUM_PARALLEL": os.environ.get("FARM_NUM_PARALLEL", "2"),
        "OLLAMA_KEEP_ALIVE": os.environ.get("FARM_KEEP_ALIVE", "10m"),
        # Never spill to system RAM silently -- a recipe that does not fit must
        # FAIL LOUDLY, otherwise the VRAM-efficiency metric is a fiction.
        "OLLAMA_FLASH_ATTENTION": "1",
        "OLLAMA_KV_CACHE_TYPE": os.environ.get("FARM_KV_TYPE", "q8_0"),
    }


def ollama_cmd(*args: str) -> list[str]:
    """Build a command invoking the Windows ollama.exe from WSL."""
    return [str(OLLAMA_EXE_WSL), *args]


def _run_ollama(*args: str, timeout: int = 600) -> subprocess.CompletedProcess:
    env = {**os.environ, **_env_for_ollama()}
    return subprocess.run(ollama_cmd(*args), capture_output=True, text=True,
                          timeout=timeout, env=env)


def server_up(timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def serve(wait_s: int = 60) -> bool:
    """Start `ollama serve` detached if it is not already answering."""
    if server_up():
        return True
    config.OLLAMA_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    log = open(config.LOG_DIR / "ollama_serve.log", "ab")
    env = {**os.environ, **_env_for_ollama()}
    subprocess.Popen(ollama_cmd("serve"), stdout=log, stderr=log,
                     env=env, start_new_session=True)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if server_up():
            return True
        time.sleep(1.0)
    return False


def stop_all_models() -> None:
    """Evict every resident model.  Used between benchmark arms so that one
    recipe's residency never subsidises the next one's measured footprint."""
    for m in loaded_models():
        _run_ollama("stop", m["name"], timeout=60)


def loaded_models() -> list[dict]:
    try:
        with urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/ps", timeout=5) as r:
            return json.loads(r.read()).get("models", [])
    except Exception:
        return []


def installed_tags() -> set[str]:
    p = _run_ollama("list", timeout=60)
    tags = set()
    for line in p.stdout.splitlines()[1:]:
        if line.strip():
            tags.add(line.split()[0])
    return tags


def pull(tag: str, timeout: int = 3600) -> tuple[bool, str]:
    p = _run_ollama("pull", tag, timeout=timeout)
    ok = p.returncode == 0
    return ok, (p.stdout or "") + (p.stderr or "")


def ensure_models(keys: list[str], *, verbose: bool = True) -> dict[str, bool]:
    """Pull whatever the requested recipe needs.  Returns key -> available."""
    have = installed_tags()
    out: dict[str, bool] = {}
    for k in keys:
        spec = config.MODELS[k]
        if spec.tag in have or any(t.startswith(spec.tag) for t in have):
            out[k] = True
            continue
        if verbose:
            print(f"[runtime] pulling {spec.tag} ({spec.weights_mib} MiB est)...", flush=True)
        ok, msg = pull(spec.tag)
        if not ok and verbose:
            print(f"[runtime] FAILED {spec.tag}: {msg.strip()[-300:]}", flush=True)
        out[k] = ok
    return out


# --------------------------------------------------------------------------
# VRAM admission control
# --------------------------------------------------------------------------
class VRAMError(RuntimeError):
    pass


def plan_fits(keys: list[str], ctx_override: dict[str, int] | None = None) -> tuple[bool, dict]:
    """Can these models be co-resident in the VRAM that is free RIGHT NOW?"""
    from farm.telemetry import free_vram_mib

    ctx_override = ctx_override or {}
    per_model = {k: config.MODELS[k].footprint_mib(ctx_override.get(k)) for k in keys}
    need = sum(per_model.values()) + config.VRAM_SAFETY_MIB
    free = free_vram_mib()
    budget = min(free, config.VRAM_CEILING_MIB)

    # An arm can be refused for capacity while ITS OWN MODELS ARE ALREADY LOADED.
    # The runner deliberately skips settle_gpu between consecutive cells of the
    # same arm at the same residency -- a daemon arm pins its router on purpose,
    # and evicting between its own cells would measure a different architecture
    # (runner.py). So the models stay resident, `free` drops by exactly their
    # size, and the next cell of the SAME arm is then told it needs 11,192 MiB
    # with only 4,107 free -- while the 11 GiB it is asking for is the very
    # memory holding the models it wants.
    #
    # Measured on the LEGACY_SLATE control: arm 5 refused `refactor.deadcode_jobs`
    # and `refactor.rename_ledgerd` with `qwen3:4b` and `coder-7b` -- its own two
    # models -- resident (SPEC 95).
    #
    # Narrow rule, deliberately: credit residency only when EVERY model the
    # recipe needs is already loaded, which is the case that actually occurs
    # (consecutive cells of one arm) and the only one where no reload can be
    # required. A partially-resident plan still has to load something, and a
    # model resident at a smaller context would be reloaded with a larger KV --
    # so neither is credited. Erring toward refusing keeps admission honest.
    resident_note = None
    if not (need <= budget):
        try:
            # Credit each model that is ALREADY RESIDENT AT AN ADEQUATE CONTEXT,
            # using the size Ollama reports for it rather than our own estimate.
            #
            # The first version of this credit was all-or-nothing: it only helped
            # when EVERY model was loaded. Measured on the legacy control, that
            # was too narrow -- a three-model arm sat with 2 of 3 resident, and
            # admission still priced the FULL 13,340 MiB against 4,156 MiB free
            # and refused, 7 times on one arm. The memory it was asking for was
            # largely already spent on the models it wanted.
            #
            # `/api/ps` carries `context_length` and `size_vram`, so the credit is
            # exact and context-aware: a model resident at a SMALLER context would
            # be reloaded with a bigger KV, so it earns nothing. Erring toward
            # refusing keeps admission honest (SPEC 111).
            live = {}
            for m in loaded_models():
                nm, ctx_len = m.get("name"), m.get("context_length") or 0
                if nm:
                    live[nm] = (ctx_len, m.get("size_vram") or m.get("size") or 0)
            credited, names = 0, []
            for k in keys:
                spec = config.MODELS[k]
                want_ctx = ctx_override.get(k) or spec.ctx_default
                got = live.get(spec.tag)
                if got and got[0] >= want_ctx:
                    credited += int(got[1] / 2**20)      # bytes -> MiB, MEASURED
                    names.append(k)
            if credited and (need - credited) <= budget:
                resident_note = (
                    f"admitted on residency: {len(names)} of {len(keys)} model(s) "
                    f"({', '.join(names)}) already resident at an adequate context, "
                    f"worth {credited:,} MiB; incremental need "
                    f"{max(need - credited, 0):,} MiB fits {budget:,} MiB free")
        except Exception:
            resident_note = None

    detail = {
        "need_mib": need, "free_mib": free, "budget_mib": budget,
        "per_model": per_model, "headroom_mib": budget - need,
    }
    if resident_note:
        detail["admitted_on_residency"] = resident_note
        return True, detail
    return need <= budget, detail


def require_fit(keys: list[str], *, allow_sequential: bool = True) -> dict:
    """Admission gate.  Raises unless the plan fits, or downgrades to sequential
    residency (one model at a time) when that is permitted and sufficient."""
    ok, detail = plan_fits(keys)
    detail["mode"] = "concurrent"
    if ok:
        return detail
    if allow_sequential:
        largest = max(config.MODELS[k].footprint_mib() for k in keys)
        if largest + config.VRAM_SAFETY_MIB <= detail["budget_mib"]:
            detail["mode"] = "sequential"
            detail["note"] = ("concurrent residency does not fit; falling back to "
                              "sequential load/unload -- expect a load-latency tax "
                              "on every hand-off between agents")
            return detail
    raise VRAMError(
        f"recipe needs {detail['need_mib']} MiB but only {detail['budget_mib']} MiB is "
        f"schedulable (free={detail['free_mib']} MiB). Run scripts/reclaim_vram.ps1 "
        f"or pick a lighter recipe. Per-model: {detail['per_model']}"
    )


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "serve":
        print("serve ok" if serve() else "serve FAILED")
    elif cmd == "status":
        print("up:", server_up())
        print("loaded:", json.dumps(loaded_models(), indent=2)[:2000])
        from farm.telemetry import gpu_sample
        u, f, util = gpu_sample()
        print(f"vram used={u} free={f} util={util}%")
    elif cmd == "fit":
        print(json.dumps(plan_fits(sys.argv[2:])[1], indent=2))
    elif cmd == "pull":
        print(ensure_models(sys.argv[2:]))
