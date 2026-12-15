"""The iso-VRAM table — the headline output of the precision sweep (SPEC 11.1).

A per-model quant curve says what a model COSTS. Only an iso-VRAM table says what
to BUY: at a fixed footprint, is the right purchase more bits of a small model or
fewer bits of a large one?

Pairs each rung's measured resident footprint with its measured tool-call
exactness, so the two axes that decide an agent farm's slate sit in one table.
Footprint comes from /api/ps after a load-only, which is the runtime's own
accounting rather than an estimate.
"""
import sys, json, time, datetime, pathlib, urllib.request
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm import config
from farm.bench import precision_sweep as ps
from farm.bench.measure_models import load_only, unload_all

REPO = "hf.co/mradermacher/Polaris-V1-GGUF"
BPW = {"Q2_K": 2.6, "Q3_K_S": 3.2, "Q3_K_M": 3.5, "Q3_K_L": 3.8, "IQ4_XS": 4.3,
       "Q4_K_M": 4.8, "Q5_K_M": 5.7, "Q6_K": 6.6, "Q8_0": 8.5, "f16": 16.0}
OUT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/iso_vram.json')

have = {m["name"] for m in json.loads(
    urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/tags", timeout=20).read())["models"]}

rows = []
for rung, bpw in BPW.items():
    tag = f"{REPO}:{rung}"
    if tag not in have:
        rows.append({"quant": rung, "bpw": bpw, "status": "NOT_PULLED"})
        print(f"{rung:8s} NOT_PULLED", flush=True)
        continue
    unload_all()
    _, entry, err = load_only(tag, 4096)
    if err or entry is None:
        rows.append({"quant": rung, "bpw": bpw, "status": "LOAD_FAILED", "error": err})
        print(f"{rung:8s} LOAD_FAILED {str(err)[:70]}", flush=True)
        continue
    vram = entry.get("size_vram", 0) // 1048576
    total = entry.get("size", 0) // 1048576
    t0 = time.time()
    sc = ps.score_tool_calls(tag, num_ctx=4096)
    row = {"quant": rung, "bpw": bpw, "status": "OK",
           "vram_mib": vram, "size_mib": total,
           "resident_fraction": round(vram / total, 3) if total else None,
           "exactness": sc.exactness, "validity": sc.validity_rate,
           "structured_rate": sc.structured_rate, "n": sc.n,
           "battery_s": round(time.time() - t0, 1)}
    rows.append(row)
    print(f"{rung:8s} bpw={bpw:<5} vram={vram:5d} MiB  exact={sc.exactness:.2f} "
          f"valid={sc.validity_rate:.2f}", flush=True)
    OUT.write_text(json.dumps({"ts": datetime.datetime.now(datetime.UTC).isoformat(),
                               "model": "polaris-4b", "ctx": 4096, "rows": rows}, indent=2))
unload_all()

ok = [r for r in rows if r.get("status") == "OK" and r.get("exactness") is not None]
usable = [r for r in ok if r["exactness"] >= 0.99]
if usable:
    cheapest = min(usable, key=lambda r: r["vram_mib"])
    heaviest = max(ok, key=lambda r: r["vram_mib"])
    print(f"\ncheapest rung at FULL exactness: {cheapest['quant']} "
          f"({cheapest['bpw']} bpw, {cheapest['vram_mib']} MiB)")
    print(f"heaviest measured:              {heaviest['quant']} "
          f"({heaviest['bpw']} bpw, {heaviest['vram_mib']} MiB)")
    print(f"VRAM wasted by going heaviest:  {heaviest['vram_mib']-cheapest['vram_mib']} MiB "
          f"for {heaviest['exactness']-cheapest['exactness']:+.2f} exactness")
print("done", flush=True)
