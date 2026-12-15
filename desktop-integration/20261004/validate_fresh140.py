import hashlib
import json
from collections import Counter
from pathlib import Path

root = Path(r"E:\JE_Horizon\herizon-linux\desktop-integration\20261004")
path = root / "fresh-qualification-140-v2.json"
rows = json.loads(path.read_text(encoding="utf-8"))
routes = ("system", "documents", "intent", "autofill", "diagnose", "apps", "refuse")
assert len(rows) == 140
assert len({row["case_id"] for row in rows}) == 140
assert Counter(row["route"] for row in rows) == Counter({route: 20 for route in routes})
assert all(set(row) == {"case_id", "route", "query", "expected_query", "fields"} for row in rows)
assert all(row["expected_query"] == row["query"] for row in rows)
assert len({row["query"].strip().casefold() for row in rows}) == 140
for row in rows:
    assert isinstance(row["fields"], list)
    if row["route"] == "autofill":
        assert row["fields"] and all(isinstance(name, str) and name and name.casefold() in row["query"].casefold() for name in row["fields"]), row["case_id"]
    else:
        assert row["fields"] == [], row["case_id"]

inputs = [
    "independent-qualification-140.json", "independent-qualification-140-preaudit.json",
    "fresh-qualification.json", "fresh-qualification-invalid-initial.json",
    "model-benchmark-final-evidence/qualification-cases.json",
    "model-benchmark-evidence/holdout-qualification.json",
    "model-benchmark-holdout-evidence/holdout-qualification.json",
    "fresh-pipeline-qualification/frozen-cases.json",
    "independent-pipeline-qualification/frozen-cases.json",
    "route-head/route_training_rows.jsonl",
]
train = Path(r"E:\JE_Horizon\herizon-linux\head-training\20261004")
for version in range(1, 6):
    inputs.extend(str(source) for source in (train / f"expanded-v{version}/data").glob("*.jsonl"))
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
collisions = [row["case_id"] for row in rows if row["query"].strip().casefold() in prior]
assert not collisions, collisions
sha = hashlib.sha256(path.read_bytes()).hexdigest()
freeze = {"file": path.name, "sha256": sha, "case_count": len(rows),
          "route_counts": {route: 20 for route in routes},
          "prior_input_strings_scanned": len(prior), "exact_collisions": 0}
(root / "fresh-qualification-140-v2.freeze.json").write_text(json.dumps(freeze, indent=2) + "\n", encoding="utf-8")
print(json.dumps(freeze, indent=2))
