"""Locate the quant cliff: the q3 rungs bracket (2.6, 4.8) bpw.

q3_K_M failed twice with a transient HTTP 500 from Ollama's HF proxy.  The file
exists in the repo, so absence here is a fetch failure, not a missing artifact --
and recording "no q3 data" without trying the sibling rungs would turn a
transient network error into a permanent hole in the sweep.
"""
import sys, json, time, urllib.request
sys.path.insert(0, '/mnt/e/python_gpu/local_ai_farm')
from farm import config

REPO = "hf.co/mradermacher/Polaris-V1-GGUF"
# Ordered by how well each locates the cliff: K_M sits mid-rung, K_S and K_L
# bracket it, IQ4_XS is the next step up and worth having either way.
RUNGS = ["Q3_K_M", "Q3_K_S", "Q3_K_L", "IQ4_XS"]

for rung in RUNGS:
    tag = f"{REPO}:{rung}"
    for attempt in (1, 2, 3):
        body = json.dumps({"model": tag, "stream": False}).encode()
        req = urllib.request.Request(f"http://{config.OLLAMA_HOST}/api/pull", data=body,
                                     headers={"Content-Type": "application/json"})
        t0 = time.time()
        try:
            r = json.loads(urllib.request.urlopen(req, timeout=7200).read())
            if r.get("status") == "success":
                print(f"[ok  ] {rung:8s} attempt {attempt}  {time.time()-t0:.0f}s", flush=True)
                break
            print(f"[warn] {rung:8s} attempt {attempt}: {r.get('error')}", flush=True)
        except Exception as e:
            print(f"[fail] {rung:8s} attempt {attempt}: {type(e).__name__} {str(e)[:90]}", flush=True)
        time.sleep(15)
print("done", flush=True)
