# Herizon head training

These are isolated advisory research candidates. No module in this package executes generated shell commands, changes broker authority, starts Factory/Rolex, or activates a head in the ISO.

Current OS development run: `E:/JE_Horizon/herizon-linux/head-training/20261004/expanded-v5/semantic-v5`, plus `20261004/grounded-os/model-v1`. The thirteen-output registry is `../head-training/20261004/MODEL_CANDIDATES.json`: twelve learned output layers sharing one 22.74M encoder and a separate 134.5M grounded model. Classification accuracy is94.4–100%, grounded normalized exact match98.8% on the synthetic development tests. Tests were exposed during development, not independent production qualification; full class recalls remain reported.

Previous general-data run retained at `E:/JE_Horizon/herizon-linux/head-training/20261003/corrected-v2`.
Original v1 weights/logs remain for audit; affected v1 evidence/answer metrics are invalidated by `../V1_METRICS_INVALIDATED.md`. The corrected run restores full SQuAD paragraphs and uses a fixed inference prompt independent of the expected answer. Its grouped development holdouts have been exposed during debugging; they are not an untouched external benchmark.

## Data and artifacts

- Intent: MIT NL2Bash data, with utility-derived weak labels; official CLINC OOS negatives (CC-BY-3.0).
- Relevance / grounded answers: SQuAD (CC-BY-SA-4.0), split by article, full original paragraphs. Negative contexts exclude the known answer but remain heuristic supervision; they are not human-certified unanswerable examples.
- Error triage: authored synthetic case families, with wrappers for augmentation. Its current heldout result is inadequate for operational use.
- Grounded-answer base: Apache-2.0 `HuggingFaceTB/SmolLM2-135M-Instruct`, pinned revision in `grounded.py`.
- `DATA_RECEIPT.json` records upstream revisions, SHA-256, split counts, licenses, deduplication and limitations. Derived SQuAD JSONL retains CC-BY-SA-4.0 attribution. Public model release licensing has not been reviewed.

Each compact candidate has `model.safetensors`, a hashed `config.json` and `RESULT.json` with optimizer steps, validation-selected epoch, heldout confusion matrix and baselines. The grounded candidate's `BEST_CHECKPOINT.json` identifies its selected directory. Snapshot manifests bind complete components; the current and previous completed snapshots are retained. Snapshots are not cryptographic attestations. Exact interrupted-run replay is not implemented or claimed.

## Reproduce a new run

Use a fresh output directory, the already qualified CUDA interpreter, and the existing private credential stores. Credentials are never supplied as command arguments or uploaded.

```powershell
python -m head_training.prepare --output E:\JE_Horizon\herizon-linux\head-training\new-run
python -m head_training.train --root E:\JE_Horizon\herizon-linux\head-training\new-run --epochs 12
python -m head_training.grounded --data E:\JE_Horizon\herizon-linux\head-training\new-run\data\grounded.jsonl --output E:\JE_Horizon\herizon-linux\head-training\new-run\grounded-local --max-steps 1000 --max-seconds 3000
python -m pytest tests/test_head_training.py -q
```

The grounded `max-seconds` argument limits the optimization loop, including setup elapsed time; final validation/checkpoint/evaluation can extend overall wall time. Compact runs stop after at most 12 epochs or three validation plateaus. Grounded runs stop after at most 1,000 updates, one capped 16,000-row pass, or three validation plateaus. Validation NLL selects weights; the test subset is scored afterward. Baseline selection is explicitly reported as untrained.

## Inspect a compact head on CPU

```powershell
python -m head_training.infer --model E:\JE_Horizon\herizon-linux\head-training\20261003\corrected-v2\models\intent "find files modified last week"
python -m head_training.infer --model E:\JE_Horizon\herizon-linux\head-training\20261003\corrected-v2\models\relevance --context "The console live environment provides bounded document inspection and offline retrieval." "What does the environment provide?"
```

Scores are uncalibrated and never establish permission, verified facts or compatibility. The original ISO still runs its deterministic reference heads.

## Kaggle

Private dataset and kernel were created in `jehorizon`. Legacy CLI could omit a still-processing dataset and could not request an accelerator explicitly. The isolated Python 3.13 environment at `../head-training/20261003/kaggle-cli-313` has Kaggle 2.2.4; `cloud.py` checks dataset readiness and attachment, requests T4 and the official GPU image, scans an explicit upload allowlist for secrets and applies a two-hour session timeout.

As measured, all four cloud attempts failed before optimization. The latest diagnostic reported `torch 2.11.0+cpu`, no CUDA runtime and zero visible GPUs, even though remote metadata requested T4. The account/API allocation reason remains unconfirmed. No paid GPU service was used. The local 5070 Ti performed the actual optimization.

Refresh the saved cloud status with the isolated interpreter:

```powershell
& E:\JE_Horizon\herizon-linux\head-training\20261003\kaggle-cli-313\Scripts\python.exe -m head_training.status --root E:\JE_Horizon\herizon-linux\head-training\20261003
```

Future `cloud.py` submissions must use a new private dataset ID or a verified version update for corrected data. The archived cloud dataset is v1 and is not qualification evidence. No cloud watcher, Factory worker or training scheduler is left running by this milestone.

## Expanded OS heads and local previews

The MiniLM base is pinned to `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. Twelve learned outputs cover intent, error, relevance, answerability, plan family, recovery, compatibility, document kind, field mapping, entity kind, autofill matching and query routing. Measured passports and broker authority remain deterministic. The missing-target error class still has50% recall; aggregate accuracy does not make it operationally qualified.

`os_data` authors grouped synthetic tasks; `grounded_os` authors evidence/answer records. `semantic` samples classes evenly, selects on validation and publishes complete atomic snapshots. `capacity` sizes actual forward/backward/gradient-clipping/AdamW batches. The16GB GPU reached about15.5GiB total measured use, with14.08GiB allocated by grounded optimization. Windows/display reserve is a sizing target; driver memory varies. No filler tensors.

```powershell
python -m head_training.os_data --output E:/path/to/a/fresh/run/data
python -m head_training.semantic --data E:/path/to/a/fresh/run/data/heads.jsonl --output E:/path/to/a/fresh/run/models --epochs 30
python -m head_training.grounded_os --output E:/path/to/a/fresh/run/qa-data
python -m head_training.grounded --data E:/path/to/a/fresh/run/qa-data/grounded-os.jsonl --output E:/path/to/a/fresh/run/answers --auto-batch --epochs 24 --max-steps 2000 --accumulation 1 --learning-rate .00005
python -m li.herizon_cli --json --root E:/path/to/selected/documents autofill --models E:/JE_Horizon/herizon-linux/head-training/20261004/expanded-v5/semantic-v5 --field Email --field Telephone contact
python -m li.herizon_cli --json heads --models E:/JE_Horizon/herizon-linux/head-training/20261004/expanded-v5/semantic-v5 --head intent "inspect the current kernel"
```

Inference verifies the bundle's bound assets and uses its local tokenizer, encoder config and safetensors on CPU without downloading base weights. Python/Torch/Transformers dependencies are still required. These candidates are not yet shipped in the existing ISO.

Autofill combines learned mapping, regex-typed values, canonical candidate descriptions, fresh selected-root citations and a learned match veto. Eight types: email, phone,URL,IPv4,path,date,version,GPU. Secret fields, unrecognized/multitype labels, distinct competing values and stale/missing evidence abstain. Its smoke checks are regression evidence, not population accuracy estimates. No command submits a form.

`--qrag` uses the existing loopback `/v1/search` schema with `verification=top_hits`, then rereads selected-root files. Manifest line numbers are not file passage anchors. The current8765listener returnsHTTP404; live Q-RAG is NOT_CHECKED, local retrieval remains usable and no service is restarted. Full evidence: `E:/JE_Horizon/herizon-linux/TRAINING_REPORT_20261004.md`.
