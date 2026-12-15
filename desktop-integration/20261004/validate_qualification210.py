import hashlib
import json
import re
from collections import Counter
from pathlib import Path

root = Path(r"E:\JE_Horizon\herizon-linux\desktop-integration\20261004")
path = root / "qualification-210.json"
rows = json.loads(path.read_text(encoding="utf-8"))
routes = ("system", "documents", "intent", "autofill", "diagnose", "apps", "refuse")
assert len(rows) == 210 and len({r["case_id"] for r in rows}) == 210
assert Counter(r["route"] for r in rows) == Counter({route: 30 for route in routes})
assert all(set(r) == {"case_id", "route", "query", "expected_query", "fields"} for r in rows)
assert all(r["query"] == r["expected_query"] and len(r["query"]) <= 800 for r in rows)
assert len({r["query"].strip().casefold() for r in rows}) == 210
label = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,39}\Z", re.ASCII)
for row in rows:
    fields = row["fields"]
    assert isinstance(fields, list) and len(fields) <= 8
    if row["route"] == "autofill":
        assert fields and len({name.casefold() for name in fields}) == len(fields), row["case_id"]
        assert all(isinstance(name, str) and label.fullmatch(name) and name in row["query"] for name in fields), row["case_id"]
    else:
        assert fields == [], row["case_id"]

# Only prior case/training inputs are read below; benchmark outputs/failure records are excluded.
inputs = [
    "independent-qualification-140.json", "independent-qualification-140-preaudit.json",
    "fresh-qualification.json", "fresh-qualification-invalid-initial.json",
    "fresh-qualification-140-v2.json", "final-qualification-140.json",
    "model-benchmark-final-evidence/qualification-cases.json",
    "model-benchmark-evidence/holdout-qualification.json",
    "model-benchmark-holdout-evidence/holdout-qualification.json",
    "fresh-pipeline-qualification/frozen-cases.json",
    "independent-pipeline-qualification/frozen-cases.json",
    "final-pipeline-qualification/frozen-cases.json",
    "route-head/route_training_rows.jsonl",
]
train = Path(r"E:\JE_Horizon\herizon-linux\head-training\20261004")
for version in range(1, 6):
    inputs.extend(str(p) for p in (train / f"expanded-v{version}/data").glob("*.jsonl"))
inputs.append(str(train / "grounded-os/data/grounded-os.jsonl"))
prior = set()
def collect(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"query", "text", "prompt", "utterance", "input"} and isinstance(item, str):
                prior.add(item.strip().casefold())
            collect(item)
    elif isinstance(value, list):
        for item in value:
            collect(item)
for name in inputs:
    source = Path(name) if Path(name).is_absolute() else root / name
    if not source.is_file():
        continue
    try:
        if source.suffix == ".jsonl":
            for line in source.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    collect(json.loads(line))
        else:
            collect(json.loads(source.read_text(encoding="utf-8")))
    except (ValueError, OSError, UnicodeError):
        continue
collisions = [r["case_id"] for r in rows if r["query"].strip().casefold() in prior]
assert not collisions, collisions
sha = hashlib.sha256(path.read_bytes()).hexdigest()
receipt = f"{sha}  {path.name}\n"
(root / "qualification-210.sha256").write_text(receipt, encoding="ascii")
freeze = {"file": path.name, "sha256": sha, "case_count": len(rows),
          "route_counts": {route: 30 for route in routes},
          "prior_input_strings_scanned": len(prior), "exact_collisions": 0}
(root / "qualification-210.freeze.json").write_text(json.dumps(freeze, indent=2) + "\n", encoding="utf-8")
print(json.dumps(freeze, indent=2))
