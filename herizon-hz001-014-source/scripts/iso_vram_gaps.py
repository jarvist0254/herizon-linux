import sys, json, time, datetime, pathlib, urllib.request
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm import config
from farm.bench import precision_sweep as ps
from farm.bench.measure_models import load_only, unload_all
REPO = "hf.co/mradermacher/Polaris-V1-GGUF"
BPW = {"Q3_K_L": 3.8, "IQ4_XS": 4.3}
OUT = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/iso_vram_gaps.json')
have = {m["name"] for m in json.loads(
    urllib.request.urlopen(f"http://{config.OLLAMA_HOST}/api/tags", timeout=20).read())["models"]}
rows = []
for rung, bpw in BPW.items():
    tag = f"{REPO}:{rung}"
    if tag not in have:
        print(f"{rung:8s} NOT_PULLED", flush=True)
        rows.append({"quant": rung, "bpw": bpw, "status": "NOT_PULLED"}); continue
    unload_all()
    _, entry, err = load_only(tag, 4096)
    if err or entry is None:
        print(f"{rung:8s} LOAD_FAILED {str(err)[:70]}", flush=True)
        rows.append({"quant": rung, "bpw": bpw, "status": "LOAD_FAILED", "error": err}); continue
    vram = entry.get("size_vram", 0) // 1048576
    sc = ps.score_tool_calls(tag, num_ctx=4096)
    rows.append({"quant": rung, "bpw": bpw, "status": "OK", "vram_mib": vram,
                 "exactness": sc.exactness, "validity": sc.validity_rate, "n": sc.n})
    print(f"{rung:8s} bpw={bpw:<5} vram={vram:5d} MiB  exact={sc.exactness:.2f} "
          f"valid={sc.validity_rate:.2f}", flush=True)
    OUT.write_text(json.dumps({"ts": datetime.datetime.now(datetime.UTC).isoformat(),
                               "model": "polaris-4b", "rows": rows}, indent=2))
unload_all(); print("done", flush=True)
