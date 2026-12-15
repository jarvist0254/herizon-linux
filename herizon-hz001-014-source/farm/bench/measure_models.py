"""Phase-3 calibration: measure what each model ACTUALLY costs on this box.

Every VRAM number in `config.MODELS` starts life as an estimate.  This module
replaces them with observations, and it is a GATE: until it has run, no
tournament result is believed.

Two numbers per model per context, never conflated (SPEC section 3):

  static VRAM   weights + runtime buffers, measured right after load, zero context
  working VRAM  static + KV cache + activation peak, measured during real generation

Working VRAM is the one that decides whether an architecture is schedulable.  A
config that sits at 10 GiB with 4K contexts can become unusable the moment three
agents each hold a large working context -- which is exactly the failure the
original 7B+4B+4B plan would have walked into.

Three failure modes are detected and named rather than being allowed to look
like success:

  OOM_HARD         allocation refused outright
  CTX_TRUNCATED    the runtime silently shrank num_ctx below what we asked for
  OFFLOAD_SILENT   layers spilled to system RAM: throughput collapses while VRAM
                   stays flat.  This is the dangerous one -- it does not error,
                   it just makes the model a liar about its footprint.  An
                   undetected silent offload invalidates every VRAM number in
                   the tournament, so this detector is a gate, not a nicety.

Raw HTTP on purpose: this module must be able to run before farm/client.py
exists, and it must not inherit any of the client's behaviour under test.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from farm import config  # noqa: E402
from farm.telemetry import Sampler, gpu_sample  # noqa: E402

CONTEXTS = (4096, 8192, 16384, 32768)

# A prompt long enough that the KV cache is actually exercised, and a task that
# forces real generation rather than a one-token refusal.
_FILLER = ("The following is an excerpt from a Python service module.\n"
           "def handler(request, config, registry):\n"
           "    payload = request.get('payload') or {}\n"
           "    return registry.dispatch(payload, config)\n\n")


def _probe_prompt(target_tokens: int) -> str:
    """Roughly `target_tokens` of real-looking code context.  ~4 chars/token."""
    reps = max(1, (target_tokens * 4) // len(_FILLER))
    return (_FILLER * reps) + (
        "\nSummarise in one sentence what the handler above does, then output "
        "exactly the word DONE on its own line."
    )


@dataclass
class Observation:
    model_key: str
    tag: str
    num_ctx_requested: int
    num_ctx_effective: int | None = None
    static_vram_mib: int | None = None
    working_vram_mib: int | None = None
    kv_mib: int | None = None          # derived: static(ctx) - static(baseline ctx)
    activation_mib: int | None = None  # working - static: the compute graph, ctx-independent
    load_s: float | None = None
    ttft_ms: float | None = None
    gen_tok_s: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    gpu_util_mean: float | None = None
    cpu_mean_pct: float | None = None
    status: str = "OK"          # OK | OOM_HARD | CTX_TRUNCATED | OFFLOAD_SILENT | ERROR
    detector: str | None = None  # which rule fired
    error: str | None = None
    notes: dict = field(default_factory=dict)


# --------------------------------------------------------------------------
# Ollama HTTP
# --------------------------------------------------------------------------
def _post(path: str, payload: dict, timeout: int = 900):
    req = urllib.request.Request(
        f"http://{config.OLLAMA_HOST}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _ps() -> list[dict]:
    with urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/ps", timeout=15) as r:
        return json.loads(r.read()).get("models", [])


def unload_all(settle_s: float = 2.0) -> None:
    """Evict everything.  A model left resident from the previous measurement
    would subsidise the next one's static footprint and silently flatter it."""
    for m in _ps():
        try:
            _post("/api/generate", {"model": m["name"], "keep_alive": 0, "prompt": ""}, timeout=60).read()
        except Exception:
            pass
    deadline = time.time() + 30
    while _ps() and time.time() < deadline:
        time.sleep(0.5)
    time.sleep(settle_s)


def load_only(tag: str, num_ctx: int) -> tuple[float, dict | None, str | None]:
    """Load weights without generating.  Returns (load_seconds, ps_entry, error)."""
    t0 = time.time()
    try:
        # empty prompt = load-only in Ollama's generate API
        _post("/api/generate",
              {"model": tag, "prompt": "", "keep_alive": "5m",
               "options": {"num_ctx": num_ctx}}, timeout=900).read()
    except urllib.error.HTTPError as e:
        return time.time() - t0, None, f"HTTP {e.code}: {e.read()[:400].decode(errors='replace')}"
    except Exception as e:  # noqa: BLE001
        return time.time() - t0, None, f"{type(e).__name__}: {e}"
    load_s = time.time() - t0
    entry = next((m for m in _ps() if m["name"] == tag), None)
    return load_s, entry, None


def generate(tag: str, prompt: str, num_ctx: int, num_predict: int = 128) -> dict:
    """Streamed generation so TTFT is measured, not derived."""
    t0 = time.time()
    ttft = None
    chunks = 0
    final: dict = {}
    with _post("/api/generate",
               {"model": tag, "prompt": prompt, "stream": True, "keep_alive": "5m",
                "options": {"num_ctx": num_ctx, "num_predict": num_predict,
                            "temperature": 0.0}}) as resp:
        for raw in resp:
            if not raw.strip():
                continue
            msg = json.loads(raw)
            if msg.get("response") and ttft is None:
                ttft = (time.time() - t0) * 1000.0
            chunks += 1
            if msg.get("done"):
                final = msg
    final["_ttft_ms"] = ttft
    final["_wall_s"] = time.time() - t0
    final["_chunks"] = chunks
    return final


# --------------------------------------------------------------------------
# Measurement
# --------------------------------------------------------------------------
def measure(model_key: str, num_ctx: int, *, baseline_tok_s: float | None = None,
            baseline_static: int | None = None) -> Observation:
    spec = config.MODELS[model_key]
    obs = Observation(model_key=model_key, tag=spec.tag, num_ctx_requested=num_ctx)

    unload_all()
    idle_used, idle_free, _ = gpu_sample()
    obs.notes["idle_vram_used_mib"] = idle_used
    obs.notes["idle_vram_free_mib"] = idle_free

    # ---- static ----------------------------------------------------------
    load_s, entry, err = load_only(spec.tag, num_ctx)
    obs.load_s = round(load_s, 2)
    if err:
        obs.status = "OOM_HARD" if "memory" in err.lower() else "ERROR"
        obs.error = err
        obs.detector = "load_failed"
        return obs
    if entry is None:
        obs.status = "ERROR"
        obs.error = "model did not appear in /api/ps after load"
        return obs

    obs.static_vram_mib = entry.get("size_vram", 0) // 1048576
    obs.num_ctx_effective = entry.get("context_length")

    # A runtime that quietly shrinks the context makes every downstream KV
    # number wrong, so this is checked before anything else is trusted.
    if obs.num_ctx_effective and obs.num_ctx_effective < num_ctx:
        obs.status = "CTX_TRUNCATED"
        obs.detector = f"effective_ctx {obs.num_ctx_effective} < requested {num_ctx}"

    # If the model reports resident VRAM smaller than its own weights, part of
    # it is living in system RAM.
    total_mib = entry.get("size", 0) // 1048576
    if total_mib and obs.static_vram_mib and obs.static_vram_mib < total_mib * 0.95:
        obs.status = "OFFLOAD_SILENT"
        obs.detector = (f"size_vram {obs.static_vram_mib} MiB < 95% of size "
                        f"{total_mib} MiB -- layers are in system RAM")
        obs.notes["resident_fraction"] = round(obs.static_vram_mib / total_mib, 3)

    # ---- working ---------------------------------------------------------
    prompt = _probe_prompt(int(num_ctx * 0.6))  # fill 60% of the window
    with Sampler(interval=0.2, baseline_vram=idle_used) as s:
        try:
            res = generate(spec.tag, prompt, num_ctx)
        except Exception as e:  # noqa: BLE001
            obs.error = f"{type(e).__name__}: {e}"
            if obs.status == "OK":
                obs.status = "OOM_HARD" if "memory" in str(e).lower() else "ERROR"
                obs.detector = "generate_failed"
            return obs

    tel = s.summary()
    obs.working_vram_mib = tel["vram_mib"]["peak"]   # TOTAL card usage, desktop included
    obs.gpu_util_mean = tel["gpu_util_pct"]["avg"]
    obs.cpu_mean_pct = tel["cpu_pct"]["avg"]
    # Ollama allocates KV at LOAD time, so static already includes it.  What is
    # left between static and working is the compute graph -- and it turns out to
    # be roughly context-INDEPENDENT, which matters enormously for the panel and
    # swarm arms: every model generating concurrently pays it again.
    # MUST subtract the idle baseline first.  `working_vram_mib` is TOTAL card
    # usage, which still contains whatever the Windows desktop is holding; a raw
    # working-minus-static would bill the desktop's share to the model and
    # inflate activation by ~7x.  Use the sampler's attributable peak.
    attributable_peak = tel.get("vram_attributable_mib", {}).get("peak")
    if attributable_peak is not None and obs.static_vram_mib is not None:
        obs.activation_mib = max(0, attributable_peak - obs.static_vram_mib) or None
    obs.notes["attributable_peak_mib"] = attributable_peak
    if baseline_static is not None and obs.static_vram_mib is not None:
        obs.kv_mib = max(0, obs.static_vram_mib - baseline_static) or None

    obs.prompt_tokens = res.get("prompt_eval_count")
    obs.completion_tokens = res.get("eval_count")
    obs.ttft_ms = round(res.get("_ttft_ms") or 0.0, 1) or None
    eval_ns = res.get("eval_duration")
    if eval_ns and obs.completion_tokens:
        obs.gen_tok_s = round(obs.completion_tokens / (eval_ns / 1e9), 2)

    # ---- the dangerous detector -----------------------------------------
    # Throughput collapses while VRAM stays flat => the runtime spilled layers
    # to system RAM.  Only meaningful against this model's own 4K baseline.
    if baseline_tok_s and obs.gen_tok_s and obs.status == "OK":
        vram_growth = (obs.working_vram_mib or 0) - (obs.static_vram_mib or 0)
        if obs.gen_tok_s < baseline_tok_s / 2 and vram_growth < 256:
            obs.status = "OFFLOAD_SILENT"
            obs.detector = (f"tok/s {obs.gen_tok_s} < half of 4K baseline "
                            f"{baseline_tok_s} while VRAM grew only {vram_growth} MiB")

    obs.notes["telemetry"] = tel
    obs.notes["wall_s"] = round(res.get("_wall_s", 0.0), 2)
    return obs


def sweep(model_keys: list[str], contexts=CONTEXTS, *, stop_on_fail=True) -> list[Observation]:
    out: list[Observation] = []
    for key in model_keys:
        baseline_tok_s: float | None = None
        baseline_static: int | None = None
        for ctx in contexts:
            print(f"[measure] {key} @ {ctx}...", flush=True)
            obs = measure(key, ctx, baseline_tok_s=baseline_tok_s,
                          baseline_static=baseline_static)
            if ctx == contexts[0]:
                if obs.gen_tok_s:
                    baseline_tok_s = obs.gen_tok_s
                baseline_static = obs.static_vram_mib
            print(f"           status={obs.status} static={obs.static_vram_mib} "
                  f"working={obs.working_vram_mib} kv+{obs.kv_mib or 0} "
                  f"act={obs.activation_mib} "
                  f"tok/s={obs.gen_tok_s} ttft={obs.ttft_ms}ms"
                  + (f"  <- {obs.detector}" if obs.detector else ""), flush=True)
            out.append(obs)
            if stop_on_fail and obs.status in ("OOM_HARD", "ERROR"):
                print(f"           stopping sweep for {key}: {obs.status}", flush=True)
                break
        unload_all()
    return out


def write_footprints(observations: list[Observation]) -> Path:
    """Collapse the sweep into the file config.load_measured() folds back in."""
    per_model: dict[str, dict] = {}
    for o in observations:
        if o.status in ("ERROR",) or o.static_vram_mib is None:
            continue
        m = per_model.setdefault(o.model_key, {
            "tag": o.tag, "weights_mib": o.static_vram_mib, "by_context": {},
            "max_ok_context": None, "first_failure": None,
        })
        m["weights_mib"] = min(m["weights_mib"], o.static_vram_mib)
        m["by_context"][str(o.num_ctx_requested)] = {
            "status": o.status, "static_mib": o.static_vram_mib,
            "working_mib": o.working_vram_mib, "kv_growth_mib": o.kv_mib,
            "activation_mib": o.activation_mib,
            "gen_tok_s": o.gen_tok_s, "ttft_ms": o.ttft_ms,
            "effective_ctx": o.num_ctx_effective, "detector": o.detector,
        }
        if o.status == "OK":
            m["max_ok_context"] = max(m["max_ok_context"] or 0, o.num_ctx_requested)
        elif m["first_failure"] is None:
            m["first_failure"] = {"ctx": o.num_ctx_requested, "status": o.status,
                                  "detector": o.detector}
    # MERGE, never overwrite.  A partial sweep must not erase a model measured in
    # an earlier run -- the first slate sweep silently deleted the anchor 7B's
    # curve that way, and an admission gate reading a truncated file would have
    # fallen back to the size-derived guess without saying so.
    p = config.RESULTS_DIR / "model_footprints.json"
    existing = json.loads(p.read_text()) if p.exists() else {}
    for k, v in per_model.items():
        prev = existing.get(k, {})
        prev_ctx = prev.get("by_context", {})
        prev_ctx.update(v["by_context"])
        v["by_context"] = prev_ctx
        existing[k] = v
    p.write_text(json.dumps(existing, indent=2))
    with (config.RESULTS_DIR / "model_footprints_raw.jsonl").open("a") as f:
        for o in observations:
            f.write(json.dumps(asdict(o)) + "\n")
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--models", nargs="*", default=None,
                    help="model keys; default = everything actually pulled")
    ap.add_argument("--contexts", default=",".join(str(c) for c in CONTEXTS))
    ap.add_argument("--keep-going", action="store_true",
                    help="do not stop a model's sweep at its first hard failure")
    args = ap.parse_args()

    contexts = tuple(int(c) for c in args.contexts.split(","))
    if args.models:
        keys = args.models
    else:
        from farm import runtime
        have = runtime.installed_tags()
        keys = [k for k, s in config.MODELS.items()
                if s.tag in have or f"{s.tag}:latest" in have]
    if not keys:
        print("no models pulled yet -- nothing to measure", file=sys.stderr)
        return 2

    print(f"[measure] {len(keys)} models x {len(contexts)} contexts", flush=True)
    obs = sweep(keys, contexts, stop_on_fail=not args.keep_going)
    p = write_footprints(obs)
    print(f"\n[measure] wrote {p}")

    ok = [o for o in obs if o.status == "OK"]
    flagged = [o for o in obs if o.status not in ("OK",)]
    print(f"[measure] {len(ok)} OK, {len(flagged)} flagged")
    for o in flagged:
        print(f"  {o.model_key} @ {o.num_ctx_requested}: {o.status} -- {o.detector or o.error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
