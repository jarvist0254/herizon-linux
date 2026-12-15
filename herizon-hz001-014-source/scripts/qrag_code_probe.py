"""Does Q-Retriever discriminate RELEVANCE on code excerpts?

li/rag/answer.py substitutes a local code model for q_rag's Q-Retriever, on the
stated grounds that "relevance judging on code is outside their training domain".
The checkpoint's own benchmarks sit next to it and say the model generalises
(BEIR nfcorpus+scifact 0.896; general-knowledge holdout 1.0) -- neither of which
is finance. So the claim is untested rather than established. This tests it.
"""
import sys, json, pathlib
sys.path.insert(0, r'E:\Bleeding_edge\src')
from bleeding_edge.q_rag.pipeline import build_q_rag

M = pathlib.Path(r'E:\Bleeding_edge\models\q-rag-50m-sovereign-hf-f48e1a45')
q = build_q_rag(M / 'pytorch_model.pt', M / 'pytorch_model.pt', M / 'tokenizer.json')

# 8 code pairs: 4 relevant, 4 not. Plain, unambiguous, the easy end of the task.
BASE = [
    ("how do I read a JSON file in python", "import json\nwith open(path) as f:\n    data = json.load(f)"),
    ("what function computes the pareto front", "def pareto_front(points, senses):\n    # returns non-dominated points"),
    ("how is the GPU utilisation sampled", "def gpu(samples=3):\n    # windowed nvidia-smi read, returns util_min/util_max"),
    ("where are retries counted", "ret = [r for r in rows if r.get('overflow_retry_of')]"),
    ("how do I sort a list by a key", "items.sort(key=lambda x: x.score, reverse=True)"),
    ("how is the config hash computed", "def config_hash(cell, harness):\n    return sha256(payload).hexdigest()"),
    ("what parses command line arguments", "parser = argparse.ArgumentParser()\nparser.add_argument('--arms')"),
    ("how does it connect to the database", "conn = sqlite3.connect(db_path)\ncur = conn.cursor()"),
    ("how are chunks split for indexing", "def chunk(text, size=800):\n    for i in range(0, len(text), size):\n        yield text[i:i+size]"),
    ("what retries a failed HTTP request", "for attempt in range(3):\n    try:\n        return urlopen(req)\n    except URLError:\n        continue"),
    ("how is a file written atomically", "tmp.write_text(data)\ntmp.replace(final_path)"),
    ("where is the timeout configured", "TIMEOUT_S = 315\ntimeout = TIMEOUT_S * scale"),
    ("how do I compute a mean", "return sum(values) / len(values) if values else 0.0"),
    ("what validates the JSON schema", "jsonschema.validate(instance=row, schema=SCHEMA)"),
    ("how is logging set up", "logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')"),
    ("how are duplicates removed", "seen = set()\nout = [x for x in xs if not (x in seen or seen.add(x))]"),
]
PAIRS = []
for i, (q_, p_) in enumerate(BASE):
    PAIRS.append((q_, p_, 1))
    PAIRS.append((q_, BASE[(i + 5) % len(BASE)][1], 0))   # a real passage, wrong question

ok = 0
for query, passage, gold in PAIRS:
    try:
        pred = q.retrieve_relevance(query, passage) if hasattr(q, 'retrieve_relevance') else None
    except Exception as e:
        pred = f"ERR:{e}"
    if pred is None:
        # fall back to whatever the pipeline exposes
        for name in ('score', 'judge', 'is_relevant', 'relevance'):
            if hasattr(q, name):
                pred = getattr(q, name)(query, passage); break
    print(f"  gold={gold} pred={pred!r:>12}  {query[:34]:<34} | {passage[:40]!r}")
    try:
        if int(str(pred).strip()[:1]) == gold: ok += 1
    except Exception:
        pass
tp=fp=tn=fn=0
for query, passage, gold in PAIRS:
    pr = q.score(query, passage) if hasattr(q,'score') else None
    try: pv = int(str(pr).strip()[:1])
    except Exception: pv = 0
    if gold==1 and pv==1: tp+=1
    elif gold==1 and pv==0: fn+=1
    elif gold==0 and pv==1: fp+=1
    else: tn+=1
n=len(PAIRS)
print(f"\ncorrect: {ok}/{n} = {100*ok/n:.0f}% (chance 50%)")
print(f"confusion: TP={tp} FN={fn} FP={fp} TN={tn}")
print(f"recall on relevant   : {tp}/{tp+fn}")
print(f"specificity on wrong : {tn}/{tn+fp}")
import math
k=ok; pbin=sum(math.comb(n,i) for i in range(k,n+1))/2**n
print(f"P(>= {k} of {n} | chance) = {pbin:.3f}")
print("methods:", [m for m in dir(q) if not m.startswith('_')])
