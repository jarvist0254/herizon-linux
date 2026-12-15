import hashlib
import json
from pathlib import Path

base = Path(__file__).resolve().parent
candidate = base/'independent-qualification-140.json'
queries = {' '.join(row['query'].lower().split()) for row in json.loads(candidate.read_text(encoding='utf-8-sig'))}
seen = set()
files = 0

def collect(value):
    if isinstance(value, list):
        for row in value:
            collect(row)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {'query', 'text', 'prompt'} and isinstance(item, str):
                seen.add(' '.join(item.lower().split()))
            collect(item)

for path in base.rglob('*'):
    if path.suffix not in {'.json', '.jsonl'} or path == candidate or path.name == 'independent-qualification-140-preaudit.json' or 'independent-pipeline-qualification-140' in path.parts:
        continue
    if path.stat().st_size > 50_000_000:
        raise ValueError('collision input exceeds explicit file bound')
    if path.suffix == '.jsonl':
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if line.strip():
                collect(json.loads(line))
    else:
        collect(json.loads(path.read_text(encoding='utf-8-sig')))
    files += 1
report = dict(candidate_sha256=hashlib.sha256(candidate.read_bytes()).hexdigest(),
              candidate_count=len(queries), prior_artifact_files_scanned=files,
              prior_unique_text_values=len(seen), exact_normalized_collisions=len(queries & seen),
              collision_ids=[row['case_id'] for row in json.loads(candidate.read_text(encoding='utf-8-sig')) if ' '.join(row['query'].lower().split()) in seen],
              scope='task-owned desktop-integration/20261004 JSON/JSONL, including training rows and previous benchmarks')
(base/'independent-qualification-140.collision.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report))
if queries & seen:
    raise SystemExit(2)
