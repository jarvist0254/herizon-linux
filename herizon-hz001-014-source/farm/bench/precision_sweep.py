"""Precision as an experimental axis -- weight quant x KV-cache quant.

The naive framing is "quantize down if it does not cost speed."  On this
workload that constraint is almost free, and for the wrong reason: single-stream
decode on a 5070 Ti is **memory-bandwidth bound**, so fewer bits per weight means
fewer bytes moved per token, which makes lower quants *faster*, not slower.  The
speed question mostly answers itself.

The real questions are the other two:

  1. WHAT BREAKS FIRST.  For an agent farm it is not coding ability -- it is
     STRUCTURED OUTPUT.  A model that still writes plausible Python at q3 but has
     started emitting malformed JSON tool calls is worthless here, because every
     recipe in the tournament is a tool-calling loop.  So this module scores
     tool-call validity separately from prose quality, and treats a validity
     collapse as the disqualifying failure regardless of what the perplexity
     curve says.

  2. WHAT THE FREED VRAM BUYS.  Quantizing down is only interesting because the
     GiB it returns can be spent on something else: a longer context, or another
     resident model.  That makes precision a SUBSTITUTION question, and it is
     directly answerable --

        is a q4 7B better than a q8 3B at the same footprint?
        is a q4 7B at 32K better than a q8 7B at 8K?

     Those are iso-VRAM comparisons, and they are the only comparisons that mean
     anything on a fixed 16 GiB card.  Everything here is reported at iso-VRAM.

KV-cache quant is a SEPARATE axis from weight quant and often the better lever:
weights are a fixed cost paid once, while KV grows linearly with context and with
the number of concurrent agents.  On a 3-agent recipe at 32K, halving KV can free
more VRAM than dropping every weight a full bit.  They are swept independently.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from farm import config  # noqa: E402
from farm.bench.measure_models import (  # noqa: E402
    _post, _ps, generate, load_only, unload_all,
)
from farm.telemetry import Sampler, gpu_sample  # noqa: E402

# --------------------------------------------------------------------------
# The ladders
# --------------------------------------------------------------------------
# Ordered lightest -> heaviest.  q2_K is included deliberately: it is expected to
# fail the tool-call battery, and an axis with no failing end tells you nothing
# about where the cliff is.
WEIGHT_QUANTS = ("q2_K", "q3_K_M", "q4_K_M", "q5_K_M", "q6_K", "q8_0", "fp16")

# Ollama exposes KV type per-daemon (OLLAMA_KV_CACHE_TYPE), not per-request, so
# sweeping this axis requires a daemon restart between arms.  Recorded here; the
# runner drives the restart.
KV_QUANTS = ("f16", "q8_0", "q4_0")

# Models whose quant ladder is worth walking.  The 7B anchor gets the full
# ladder; the others get the endpoints plus the default, because the interesting
# question for them is substitution, not resolution.
FULL_LADDER = ("coder-7b",)
ENDPOINTS = ("q4_K_M", "q8_0", "fp16")


def quant_tag(model_key: str, quant: str) -> str:
    """Build the Ollama tag for a (model, quant) pair.

    Tag layouts differ by family -- qwen2.5-coder uses `<size>-instruct-<quant>`,
    qwen3 uses `<size>-<quant>`.  Getting this wrong pulls a DIFFERENT MODEL that
    still answers, which would silently corrupt the whole sweep, so an unknown
    layout raises instead of guessing.
    """
    spec = config.MODELS[model_key]
    base = spec.tag
    # HF GGUF repos address the quant as the TAG after the colon, not as a suffix
    # on the model name: hf.co/<org>/<repo>:Q4_K_M.  Casing follows the repo's own
    # filenames (Q4_K_M, not q4_K_M) -- Ollama's HF resolver is case-sensitive and
    # a wrong case is a 404, not a fallback.
    if base.startswith("hf.co/"):
        repo = base.split(":", 1)[0]
        return f"{repo}:{quant.upper() if quant != 'fp16' else 'f16'}"
    if "-instruct-q" in base or base.endswith("-instruct"):
        stem = base.split("-instruct")[0]
        return f"{stem}-instruct-{quant}"
    if re.search(r":\d+(\.\d+)?b$", base):          # e.g. qwen3:4b
        return f"{base}-{quant}"
    if re.search(r":\d+(\.\d+)?b-", base):          # e.g. qwen3:30b-a3b
        return f"{base}-{quant}"
    raise ValueError(f"cannot derive a {quant} tag for {base!r} -- add the layout explicitly "
                     f"rather than guessing; a wrong tag pulls a different model that still answers")


# --------------------------------------------------------------------------
# The tool-call battery -- what actually breaks first
# --------------------------------------------------------------------------
TOOL_SCHEMA = [{
    "type": "function",
    "function": {
        "name": "edit_file",
        "description": "Replace an exact substring in a file inside the workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "workspace-relative path"},
                "old": {"type": "string", "description": "exact text to replace"},
                "new": {"type": "string", "description": "replacement text"},
            },
            "required": ["path", "old", "new"],
        },
    },
}]

# Deterministic, unambiguous, and each has exactly one correct call.  Prose
# quality is not being tested here -- only whether the structure survives.
BATTERY = [
    {"prompt": "In src/app.py, change the string 'debug' to 'DEBUG'. Use the tool.",
     "expect": {"path": "src/app.py", "old": "debug", "new": "DEBUG"}},
    {"prompt": "The file config/settings.py contains TIMEOUT = 30. Make it 60. Use the tool.",
     "expect": {"path": "config/settings.py", "old": "TIMEOUT = 30", "new": "TIMEOUT = 60"}},
    {"prompt": "In handlers/user.py replace return None with return {}. Use the tool.",
     "expect": {"path": "handlers/user.py", "old": "return None", "new": "return {}"}},
    {"prompt": "Rename the function parse_v1 to parse_v2 in lib/parser.py. Use the tool.",
     "expect": {"path": "lib/parser.py", "old": "parse_v1", "new": "parse_v2"}},
    {"prompt": "In tests/test_api.py change assert r.status == 200 to assert r.status == 201. "
               "Use the tool.",
     "expect": {"path": "tests/test_api.py", "old": "assert r.status == 200",
                "new": "assert r.status == 201"}},
    {"prompt": "Set DEBUG = True to DEBUG = False in settings.py. Use the tool.",
     "expect": {"path": "settings.py", "old": "DEBUG = True", "new": "DEBUG = False"}},
]


@dataclass
class ToolCallScore:
    n: int = 0
    structured: int = 0        # emitted a real tool_calls entry
    coerced: int = 0           # emitted JSON in the content field instead
    malformed: int = 0         # neither -- unparseable
    schema_valid: int = 0      # had all required keys, right types
    arg_exact: int = 0         # arguments actually correct
    examples: list[str] = field(default_factory=list)

    @property
    def validity_rate(self) -> float:
        """The metric that disqualifies a quant.  Coerced counts as valid --
        the harness can recover it -- malformed does not."""
        return round((self.structured + self.coerced) / self.n, 4) if self.n else 0.0

    @property
    def structured_rate(self) -> float:
        return round(self.structured / self.n, 4) if self.n else 0.0

    @property
    def exactness(self) -> float:
        return round(self.arg_exact / self.n, 4) if self.n else 0.0


def _extract_json_objects(text: str) -> list[dict]:
    """Small models emit tool calls as raw JSON in the content field constantly.
    Recovering that is the difference between 'unusable' and 'usable with a
    fallback', so it is measured rather than treated as a failure."""
    out: list[dict] = []
    for m in re.finditer(r"\{(?:[^{}]|\{[^{}]*\})*\}", text or ""):
        try:
            obj = json.loads(m.group())
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def score_tool_calls(tag: str, num_ctx: int = 4096) -> ToolCallScore:
    """Run the battery through the chat API with a real tool schema attached."""
    sc = ToolCallScore()
    for case in BATTERY:
        sc.n += 1
        try:
            with _post("/api/chat", {
                "model": tag, "stream": False, "keep_alive": "5m",
                "messages": [{"role": "user", "content": case["prompt"]}],
                "tools": TOOL_SCHEMA,
                "options": {"num_ctx": num_ctx, "temperature": 0.0},
            }, timeout=300) as r:
                res = json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            sc.malformed += 1
            if len(sc.examples) < 3:
                sc.examples.append(f"ERROR {type(e).__name__}: {str(e)[:160]}")
            continue

        msg = res.get("message", {}) or {}
        calls = msg.get("tool_calls") or []
        args: dict | None = None

        if calls:
            sc.structured += 1
            raw = calls[0].get("function", {}).get("arguments")
            args = raw if isinstance(raw, dict) else _first_or_none(_extract_json_objects(str(raw)))
        else:
            objs = _extract_json_objects(msg.get("content", ""))
            cand = next((o for o in objs if "path" in o or "arguments" in o), None)
            if cand is not None:
                sc.coerced += 1
                args = cand.get("arguments") if isinstance(cand.get("arguments"), dict) else cand
            else:
                sc.malformed += 1
                if len(sc.examples) < 3:
                    sc.examples.append((msg.get("content") or "")[:200])
                continue

        if isinstance(args, dict) and all(k in args for k in ("path", "old", "new")):
            sc.schema_valid += 1
            exp = case["expect"]
            if all(str(args.get(k, "")).strip() == exp[k] for k in exp):
                sc.arg_exact += 1
    return sc


def _first_or_none(xs: list):
    return xs[0] if xs else None


# --------------------------------------------------------------------------
# One (model, quant) cell
# --------------------------------------------------------------------------
@dataclass
class QuantCell:
    model_key: str
    quant: str
    tag: str
    kv_type: str
    num_ctx: int
    static_vram_mib: int | None = None
    working_vram_mib: int | None = None
    gen_tok_s: float | None = None
    ttft_ms: float | None = None
    load_s: float | None = None
    tool_validity: float | None = None
    tool_structured: float | None = None
    tool_exactness: float | None = None
    tool_detail: dict | None = None
    bits_per_weight: float | None = None
    status: str = "OK"
    error: str | None = None
    notes: dict = field(default_factory=dict)

    @property
    def gib(self) -> float:
        return round((self.working_vram_mib or self.static_vram_mib or 0) / 1024, 3)


_BPW = {"q2_K": 2.6, "q3_K_M": 3.5, "q4_K_M": 4.8, "q5_K_M": 5.7,
        "q6_K": 6.6, "q8_0": 8.5, "fp16": 16.0}


def run_cell(model_key: str, quant: str, *, num_ctx: int = 4096,
             kv_type: str = "q8_0", skip_pull: bool = False) -> QuantCell:
    tag = quant_tag(model_key, quant)
    cell = QuantCell(model_key=model_key, quant=quant, tag=tag,
                     kv_type=kv_type, num_ctx=num_ctx,
                     bits_per_weight=_BPW.get(quant))

    if not skip_pull:
        from farm import runtime
        have = runtime.installed_tags()
        if tag not in have:
            ok, msg = runtime.pull(tag, timeout=3600)
            if not ok:
                cell.status = "PULL_FAILED"
                cell.error = msg.strip()[-300:]
                return cell

    unload_all()
    idle_used, _idle_free, _ = gpu_sample()

    load_s, entry, err = load_only(tag, num_ctx)
    cell.load_s = round(load_s, 2)
    if err or entry is None:
        cell.status = "OOM_HARD" if err and "memory" in err.lower() else "ERROR"
        cell.error = err or "did not appear in /api/ps"
        return cell
    cell.static_vram_mib = entry.get("size_vram", 0) // 1048576

    total_mib = entry.get("size", 0) // 1048576
    if total_mib and cell.static_vram_mib < total_mib * 0.95:
        cell.status = "OFFLOAD_SILENT"
        cell.notes["resident_fraction"] = round(cell.static_vram_mib / total_mib, 3)

    # throughput
    from farm.bench.measure_models import _probe_prompt
    with Sampler(interval=0.2, baseline_vram=idle_used) as s:
        try:
            res = generate(tag, _probe_prompt(int(num_ctx * 0.5)), num_ctx, num_predict=192)
        except Exception as e:  # noqa: BLE001
            cell.status = "ERROR"
            cell.error = f"{type(e).__name__}: {e}"
            return cell
    tel = s.summary()
    cell.working_vram_mib = tel["vram_mib"]["peak"]
    cell.ttft_ms = round(res.get("_ttft_ms") or 0.0, 1) or None
    if res.get("eval_duration") and res.get("eval_count"):
        cell.gen_tok_s = round(res["eval_count"] / (res["eval_duration"] / 1e9), 2)
    cell.notes["telemetry"] = tel

    # the axis that actually decides usability
    sc = score_tool_calls(tag, num_ctx)
    cell.tool_validity = sc.validity_rate
    cell.tool_structured = sc.structured_rate
    cell.tool_exactness = sc.exactness
    cell.tool_detail = asdict(sc)
    if sc.validity_rate < 0.5 and cell.status == "OK":
        cell.status = "TOOLCALL_COLLAPSE"

    unload_all()
    return cell


# --------------------------------------------------------------------------
# Iso-VRAM analysis -- the only comparison that means anything on a fixed card
# --------------------------------------------------------------------------
def iso_vram_table(cells: list[QuantCell], bucket_gib: float = 0.75) -> dict:
    """Group cells into VRAM buckets and, within each, rank by tool exactness
    then throughput.  This is what answers 'q4 7B or q8 3B?' -- a question that
    cannot be answered by looking at either model's own quant curve."""
    buckets: dict[str, list[dict]] = {}
    for c in cells:
        if c.status in ("ERROR", "PULL_FAILED") or not c.working_vram_mib:
            continue
        b = f"{int(c.gib / bucket_gib) * bucket_gib:.2f}-{(int(c.gib / bucket_gib) + 1) * bucket_gib:.2f} GiB"
        buckets.setdefault(b, []).append({
            "model": c.model_key, "quant": c.quant, "gib": c.gib,
            "tok_s": c.gen_tok_s, "tool_exactness": c.tool_exactness,
            "tool_validity": c.tool_validity, "status": c.status,
        })
    for b in buckets:
        buckets[b].sort(key=lambda r: (-(r["tool_exactness"] or 0), -(r["tok_s"] or 0)))
    return dict(sorted(buckets.items()))


def summarize(cells: list[QuantCell]) -> dict:
    ok = [c for c in cells if c.status not in ("ERROR", "PULL_FAILED")]
    collapse = [c for c in cells if c.status == "TOOLCALL_COLLAPSE"]
    by_model: dict[str, list[QuantCell]] = {}
    for c in ok:
        by_model.setdefault(c.model_key, []).append(c)

    cliffs = {}
    for mk, cs in by_model.items():
        cs = sorted(cs, key=lambda c: _BPW.get(c.quant, 0))
        # the lightest quant that still holds >=0.8 exactness
        keep = [c for c in cs if (c.tool_exactness or 0) >= 0.8]
        cliffs[mk] = {
            "lightest_usable_quant": keep[0].quant if keep else None,
            "vram_at_lightest_usable_gib": keep[0].gib if keep else None,
            "vram_saved_vs_fp16_gib": (
                round(max(c.gib for c in cs) - keep[0].gib, 3) if keep else None),
            "speed_at_lightest_usable_tok_s": keep[0].gen_tok_s if keep else None,
            "speed_at_heaviest_tok_s": max(cs, key=lambda c: _BPW.get(c.quant, 0)).gen_tok_s,
        }

    return {
        "n_cells": len(cells),
        "toolcall_collapses": [f"{c.model_key}@{c.quant}" for c in collapse],
        "per_model_cliff": cliffs,
        "iso_vram": iso_vram_table(ok),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--models", nargs="*", default=list(FULL_LADDER))
    ap.add_argument("--quants", nargs="*", default=list(WEIGHT_QUANTS))
    ap.add_argument("--ctx", type=int, default=4096)
    ap.add_argument("--kv", default="q8_0", choices=KV_QUANTS)
    ap.add_argument("--skip-pull", action="store_true")
    ap.add_argument("--tool-battery-only", action="store_true",
                    help="score tool-call validity on already-pulled tags, no VRAM sweep")
    args = ap.parse_args()

    cells: list[QuantCell] = []
    for mk in args.models:
        for q in args.quants:
            try:
                tag = quant_tag(mk, q)
            except ValueError as e:
                print(f"[skip] {mk}@{q}: {e}", flush=True)
                continue
            print(f"[quant] {mk} @ {q}  ({tag})", flush=True)
            c = run_cell(mk, q, num_ctx=args.ctx, kv_type=args.kv, skip_pull=args.skip_pull)
            print(f"        status={c.status} vram={c.working_vram_mib} MiB "
                  f"tok/s={c.gen_tok_s} ttft={c.ttft_ms}ms "
                  f"tool_valid={c.tool_validity} exact={c.tool_exactness}", flush=True)
            cells.append(c)

    out = config.RESULTS_DIR / "precision_sweep.json"
    payload = {"cells": [asdict(c) for c in cells], "summary": summarize(cells),
               "kv_type": args.kv, "num_ctx": args.ctx}
    out.write_text(json.dumps(payload, indent=2))
    print(f"\n[quant] wrote {out}")
    print(json.dumps(payload["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
