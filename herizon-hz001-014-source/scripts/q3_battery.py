import sys, json, time, datetime, pathlib
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm.bench import precision_sweep as ps
REPO = "hf.co/mradermacher/Polaris-V1-GGUF"
BPW = {"Q3_K_S": 3.2, "Q3_K_M": 3.5, "Q3_K_L": 3.8, "IQ4_XS": 4.3}
out = []
p = pathlib.Path('/mnt/e/python_gpu/local_ai_farm/results/quant_toolcall_q3.json')
for rung in ("Q3_K_M", "Q3_K_S", "Q3_K_L", "IQ4_XS"):
    tag = f"{REPO}:{rung}"
    t0 = time.time()
    # A model that is not downloaded returns instantly with every case
    # "malformed", which is indistinguishable from a model that IS downloaded and
    # cannot call tools -- and recording the first as the second is exactly the
    # absence-reads-as-failure error (SPEC 20/22).  Check residency FIRST.
    import urllib.request as _u
    from farm import config as _c
    have = {m["name"] for m in json.loads(
        _u.urlopen(f"http://{_c.OLLAMA_HOST}/api/tags", timeout=15).read())["models"]}
    if tag not in have:
        print(f"{rung:8s} NOT_PULLED -- skipping (absence is not a score)", flush=True)
        out.append({"quant": rung, "bpw": BPW.get(rung), "status": "NOT_PULLED"})
        continue
    try:
        sc = ps.score_tool_calls(tag, num_ctx=4096)
    except Exception as e:
        print(f"{rung:8s} FAIL {type(e).__name__}: {str(e)[:90]}", flush=True); continue
    row = {"quant": rung, "bpw": BPW.get(rung), "n": sc.n, "structured": sc.structured,
           "coerced": sc.coerced, "malformed": sc.malformed, "schema_valid": sc.schema_valid,
           "arg_exact": sc.arg_exact, "validity": sc.validity_rate,
           "structured_rate": sc.structured_rate, "exactness": sc.exactness,
           "wall_s": round(time.time()-t0, 1)}
    out.append(row)
    print(f"{rung:8s} bpw={row['bpw']:<5} structured={sc.structured}/{sc.n} "
          f"malformed={sc.malformed} validity={sc.validity_rate:.2f} "
          f"exact={sc.exactness:.2f} ({row['wall_s']}s)", flush=True)
    p.write_text(json.dumps({"ts": datetime.datetime.now(datetime.UTC).isoformat(),
                             "model": "polaris-4b", "rows": out}, indent=2))
print("done", flush=True)
