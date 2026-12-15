"""Derive a per-model context FLOOR from what models actually consumed.

One tournament-wide `num_ctx` is wrong in both directions at once.  Measured at
8,192 on the same tasks:

    base-3b   peak 3,109 tokens ->  38% utilisation -- paying KV for context it never touches
    base-4b   peak 9,526 tokens -> 116% utilisation -- CTX_OVERFLOW on every task

A window too small silently drops the oldest turns mid-task (the tool results the
model is reasoning from) and the arm is measured crippled.  A window too large
buys KV that is never used -- and on this box KV runs 3.1 to 164.8 MiB per 1K
tokens depending on the model (SPEC 13), so over-allocation is not free either.

So the floor is derived, not chosen: take what the model actually consumed on
real tasks, add headroom, round up to a power of two, and price it against the
model's MEASURED KV rate.  Models with no measurement get no floor -- they get a
recorded reason, because guessing here is what produced the 8K default.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from farm import config  # noqa: E402

#: A task that consumed N tokens on one repeat can consume more on another --
#: tool output length is not deterministic.  30% covers the spread observed
#: between repeats without rounding every model straight to the next power.
HEADROOM = 1.30

#: Never propose a window below this: an agent loop with a system prompt, a
#: tool schema and two tool results is already several thousand tokens.
MIN_FLOOR = 4096

#: Above this, a single model is eating the card and the answer is a different
#: model, not a bigger window.
MAX_FLOOR = 32768


@dataclass
class Floor:
    model_key: str
    arm_id: str
    observed_peak: int
    observed_n: int
    overflowed: int              # cells that exceeded their window
    proposed_floor: int
    kv_mib_per_1k: float | None
    kv_cost_mib: int | None      # KV at the proposed floor
    weights_mib: int | None
    total_at_floor_mib: int | None
    verdict: str
    note: str = ""


def _next_pow2(n: int) -> int:
    return 1 << max(0, (max(1, n) - 1).bit_length())


def derive(rows: list[dict], arm_to_model: dict[str, str]) -> list[Floor]:
    by_model: dict[str, list[dict]] = {}
    excluded_clipped = 0
    for r in rows:
        mk = arm_to_model.get(str(r.get("arm")))
        if not (mk and r.get("ctx_consumed")):
            continue
        # A CLIPPED cell's ctx_consumed is the ceiling it was pressed against, not
        # the task's requirement.  SPEC 31: the same task consumed 16,384 at a 16K
        # window and 4,785 at 32K -- the truncation caused the growth.  Deriving a
        # floor from the clipped number would over-provision from an artifact of
        # the thrash it is supposed to prevent.
        if r.get("ctx_outcome") == "CTX_OVERFLOW":
            excluded_clipped += 1
            continue
        by_model.setdefault(mk, []).append(r)
    if excluded_clipped:
        print(f"[ctx_floors] excluded {excluded_clipped} clipped cell(s): their "
              f"ctx_consumed is a ceiling artifact, not a requirement", flush=True)

    out: list[Floor] = []
    for mk, rs in sorted(by_model.items()):
        peak = max(int(r["ctx_consumed"]) for r in rs)
        over = sum(1 for r in rs
                   if int(r["ctx_consumed"]) > int(r.get("ctx_requested") or 0))
        floor = min(MAX_FLOOR, max(MIN_FLOOR, _next_pow2(int(peak * HEADROOM))))

        spec = config.MODELS.get(mk)
        kv_rate = getattr(spec, "kv_mib_per_1k", None) if spec else None
        kv_cost = int(kv_rate * floor / 1024) if kv_rate else None
        weights = spec.weights_mib if spec else None
        total = (weights + kv_cost) if (weights and kv_cost is not None) else None

        if over:
            verdict = "RAISE -- overflowed its window"
            note = (f"{over}/{len(rs)} cells exceeded the window they were given; "
                    f"those results describe a truncated conversation, not this model")
        elif peak * HEADROOM < MIN_FLOOR:
            verdict = "at the minimum"
            note = "consumes less than the agent-loop floor; nothing to reclaim"
        elif floor < 8192:
            verdict = "LOWER -- over-allocated at 8K"
            note = (f"peak {peak} tokens; 8,192 buys "
                    f"{int((kv_rate or 0) * (8192 - floor) / 1024)} MiB of KV it never uses"
                    if kv_rate else f"peak {peak} tokens against an 8,192 allocation")
        else:
            verdict = "keep"
            note = f"peak {peak} tokens sits inside its window with headroom"

        if kv_rate is None:
            note += " | NO MEASURED KV RATE -- run measure_models before trusting the cost"

        out.append(Floor(model_key=mk, arm_id=next(a for a, m in arm_to_model.items() if m == mk),
                         observed_peak=peak, observed_n=len(rs), overflowed=over,
                         proposed_floor=floor, kv_mib_per_1k=kv_rate, kv_cost_mib=kv_cost,
                         weights_mib=weights, total_at_floor_mib=total,
                         verdict=verdict, note=note))
    return out


def render(floors: list[Floor]) -> str:
    L = ["# Per-model context floors", "",
         "Derived from measured `ctx_consumed` on real tasks, not chosen. "
         f"Headroom {HEADROOM:.0%}, rounded up to a power of two, "
         f"clamped to [{MIN_FLOOR:,}, {MAX_FLOOR:,}].", "",
         "| model | peak used | n | overflowed | **floor** | KV/1K | KV at floor | total | verdict |",
         "|---|---|---|---|---|---|---|---|---|"]
    for f in sorted(floors, key=lambda x: -x.observed_peak):
        L.append(
            f"| `{f.model_key}` | {f.observed_peak:,} | {f.observed_n} | "
            f"{f.overflowed or '—'} | **{f.proposed_floor:,}** | "
            f"{f.kv_mib_per_1k if f.kv_mib_per_1k is not None else '—'} | "
            f"{f.kv_cost_mib if f.kv_cost_mib is not None else '—'} | "
            f"{f.total_at_floor_mib if f.total_at_floor_mib is not None else '—'} | "
            f"{f.verdict} |")
    L += ["", "## Notes", ""]
    for f in sorted(floors, key=lambda x: x.model_key):
        L.append(f"- **`{f.model_key}`** — {f.note}")
    L += ["", "## How to apply", "",
          "`ModelSpec.ctx_default` is the fallback the client uses when nothing else names a "
          "context. Setting it to the floor makes the *default* correct; a tournament cell still "
          "overrides it per-cell via `ctx_override` (SPEC 16). The floor is what an arm should be "
          "given when nobody has a reason to pick something else.", "",
          "A model whose floor is `RAISE` must not be pooled with in-window cells: its rows are "
          "evidence about a truncated conversation (SPEC 18.2)."]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", nargs="*", default=["results/baselines.jsonl"])
    ap.add_argument("--md", default="results/CTX_FLOORS.md")
    ap.add_argument("--json", default="results/ctx_floors.json")
    ap.add_argument("--apply", action="store_true",
                    help="write the floors into ModelSpec.ctx_default in farm/config.py")
    args = ap.parse_args()

    rows: list[dict] = []
    for src in args.src:
        p = Path(src)
        if p.exists():
            rows += [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    if not rows:
        print("no rows -- run the baseline pass first", file=sys.stderr)
        return 2

    # Controls are one model each, which is exactly why they are the right
    # source for this: a multi-model arm cannot attribute ctx_consumed to a slot.
    from farm.bench.runner import ARMS
    arm_to_model = {a: spec.models[0] for a, spec in ARMS.items()
                    if a.startswith("base-") and len(spec.models) == 1}

    floors = derive(rows, arm_to_model)
    config.RESULTS_DIR.mkdir(exist_ok=True)
    Path(args.md).write_text(render(floors))
    Path(args.json).write_text(json.dumps([asdict(f) for f in floors], indent=2))
    print(render(floors))
    print(f"wrote {args.md} and {args.json}")

    if args.apply:
        # ctx_default is the fallback used when nothing names a context -- i.e.
        # every interactive gateway request.  Making it the measured floor is the
        # whole point: the IDE should not have to know each model's window.
        cfg = Path(__file__).resolve().parents[1] / "config.py"
        src = cfg.read_text()
        changed = []
        for f in floors:
            spec = config.MODELS.get(f.model_key)
            if not spec or spec.ctx_default == f.proposed_floor:
                continue
            # match this model's block only, by its unique key= line
            marker = f'key="{f.model_key}"'
            i = src.find(marker)
            if i < 0:
                continue
            j = src.find("ctx_default=", i)
            k = src.find(",", j)
            if j < 0 or k < 0:
                continue
            src = src[:j] + f"ctx_default={f.proposed_floor}" + src[k:]
            changed.append(f"{f.model_key}: {spec.ctx_default} -> {f.proposed_floor}")
        if changed:
            cfg.write_text(src)
            print("applied to ModelSpec.ctx_default:")
            for c in changed:
                print("  ", c)
        else:
            print("no ctx_default changes needed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
