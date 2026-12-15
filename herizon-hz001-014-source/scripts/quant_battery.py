"""Tool-call validity across the weight-quant ladder.

SPEC 11 says the question that matters for an agent farm is not perplexity but
STRUCTURED OUTPUT: a model that still writes plausible code at q3 but has begun
emitting malformed tool calls is worthless here, because every arm is a
tool-calling loop.  The battery is 6 short deterministic calls per quant, so it
can run alongside the tournament instead of waiting for an exclusive card.
"""
import sys, json, time, datetime, pathlib
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm.bench import precision_sweep as ps

LADDER = ("q2_K", "q4_K_M", "q5_K_M", "q6_K", "q8_0")
out = []
for q in LADDER:
    tag = ps.quant_tag("polaris-4b", q)
    t0 = time.time()
    try:
        sc = ps.score_tool_calls(tag, num_ctx=4096)
    except Exception as e:
        print(f"{q:8s} FAIL {type(e).__name__}: {str(e)[:100]}", flush=True)
        continue
    row = {"quant": q, "tag": tag, "bpw": ps._BPW.get(q), "n": sc.n,
           "structured": sc.structured, "coerced": sc.coerced, "malformed": sc.malformed,
           "schema_valid": sc.schema_valid, "arg_exact": sc.arg_exact,
           "validity": sc.validity_rate, "structured_rate": sc.structured_rate,
           "exactness": sc.exactness, "wall_s": round(time.time() - t0, 1),
           "examples": sc.examples[:2]}
    out.append(row)
    print(f"{q:8s} bpw={row['bpw']:<5} structured={sc.structured}/{sc.n} "
          f"coerced={sc.coerced} malformed={sc.malformed} "
          f"validity={sc.validity_rate:.2f} exact={sc.exactness:.2f} ({row['wall_s']}s)",
          flush=True)
    pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/quant_toolcall_battery.json').write_text(
        json.dumps({"ts": datetime.datetime.now(datetime.UTC).isoformat(),
                    "model": "polaris-4b", "rows": out}, indent=2))
print("done", flush=True)
