"""Select a route-head abstention threshold using only its held-out synthetic validation split."""
from __future__ import annotations
import argparse
import hashlib
import json
import shutil
from pathlib import Path

from scripts.train_os_route_head import ROUTES, metrics, _sha256


def select_threshold(rows, *, minimum_accuracy=0.90):
    if not rows:
        raise ValueError("validation split is empty")
    if not 0 < minimum_accuracy <= 1:
        raise ValueError("minimum accuracy must be in (0, 1]")
    candidates = sorted({0.0, *(float(row["score"]) for row in rows)})
    acceptable = []
    for threshold in candidates:
        admitted = [row for row in rows if not row["input_truncated"] and row["score"] >= threshold]
        if not admitted:
            continue
        accuracy = sum(row["label"] == row["prediction"] for row in admitted) / len(admitted)
        if accuracy >= minimum_accuracy:
            acceptable.append({"threshold": threshold, "coverage": len(admitted) / len(rows),
                               "accuracy": accuracy, "admitted": len(admitted)})
    if not acceptable:
        raise ValueError("no validation threshold meets minimum selective accuracy")
    max_coverage = max(row["coverage"] for row in acceptable)
    # When accuracy/coverage tie, keep the lowest threshold to avoid unnecessary abstention.
    best = min((row for row in acceptable if row["coverage"] == max_coverage),
               key=lambda row: row["threshold"])
    return best


def build_r2(*, registry: Path, source_dir: Path, output_dir: Path, rows_path: Path,
             minimum_accuracy: float = .90):
    from li.model_assets import ModelAssets
    from li.model_inference import SemanticPredictor
    from li.os_route_head import OSRouteHead

    source_dir = source_dir.resolve(strict=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    source_manifest = source_dir / "manifest.json"
    manifest = json.loads(source_manifest.read_text(encoding="utf-8"))
    if manifest.get("schema") != "herizon-os-route-head-v1":
        raise ValueError("unexpected source route-head manifest")
    source_rows = [json.loads(line) for line in rows_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    validation = [row for row in source_rows if row.get("source") == "synthetic" and row.get("split") == "validation"]
    if len(validation) != 315 or any(row.get("split") != "validation" for row in validation):
        raise ValueError("expected exactly 315 synthetic validation examples")
    if any(row.get("source") != "synthetic" for row in validation):
        raise ValueError("development cases must not enter threshold selection")
    per_label = {label: sum(row["label"] == label for row in validation) for label in ROUTES}
    if per_label != {label: 45 for label in ROUTES}:
        raise ValueError("validation set must have 45 synthetic examples per route")

    assets = ModelAssets.load(registry)
    assets.verify("semantic")
    predictor = SemanticPredictor(assets)
    head = OSRouteHead(predictor, source_manifest)
    predictions = []
    for row in validation:
        prediction = head.predict(row["text"])
        predictions.append({"row_id": row["row_id"], "group": row["group"], "text": row["text"],
            "label": row["label"], "prediction": prediction["label"], "score": prediction["score"],
            "input_truncated": prediction["input_truncated"]})
    actual = [ROUTES.index(row["label"]) for row in predictions]
    predicted = [ROUTES.index(row["prediction"]) for row in predictions]
    classifier_validation = metrics(actual, predicted, list(ROUTES))
    selected = select_threshold(predictions, minimum_accuracy=minimum_accuracy)

    weight_source = source_dir / manifest["weight_file"]
    weight_target = output_dir / "route_head.safetensors"
    shutil.copyfile(weight_source, weight_target)
    if _sha256(weight_source) != _sha256(weight_target) or _sha256(weight_target) != manifest["weight_sha256"]:
        raise RuntimeError("route-head weights changed while copying")
    new_manifest = dict(manifest)
    new_manifest.update({"weight_file": weight_target.name, "weight_sha256": _sha256(weight_target),
        "decision_threshold": selected["threshold"],
        "threshold_rule": "maximum validation coverage subject to >=90% selective accuracy; lowest threshold wins coverage ties",
        "validation_threshold_metrics": {"coverage": selected["coverage"], "accuracy": selected["accuracy"],
            "admitted": selected["admitted"], "total": len(validation), "minimum_accuracy": minimum_accuracy},
        "threshold_selection_source": "synthetic phrase-family validation split only"})
    (output_dir / "manifest.json").write_text(json.dumps(new_manifest, indent=2) + "\n", encoding="utf-8")
    (output_dir / "validation_predictions.json").write_text(json.dumps({
        "state": "completed", "source": "synthetic validation split only", "count": len(validation),
        "route_head_weights_sha256": _sha256(weight_target), "validation_rows_sha256": _sha256(rows_path),
        "classifier_metrics": classifier_validation, "selected_threshold": selected,
        "minimum_selective_accuracy": minimum_accuracy, "predictions": predictions,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    receipt = {"state": "completed", "promotion": "development_only",
        "source_manifest_sha256": _sha256(source_manifest), "new_manifest_sha256": _sha256(output_dir / "manifest.json"),
        "weights_unchanged": True, "weight_sha256": _sha256(weight_target),
        "validation_rows_sha256": _sha256(rows_path), "validation_count": len(validation),
        "validation_per_label": per_label, "threshold_rule": new_manifest["threshold_rule"],
        "minimum_selective_accuracy": minimum_accuracy, "selected": selected,
        "classifier_validation": classifier_validation,
        "qualification_data_read": False, "qualification_threshold_tuning": False}
    (output_dir / "threshold-selection.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--minimum-accuracy", type=float, default=.90)
    args = parser.parse_args(argv)
    print(json.dumps(build_r2(registry=args.registry, source_dir=args.source_dir, output_dir=args.output_dir,
                              rows_path=args.rows, minimum_accuracy=args.minimum_accuracy), indent=2))

if __name__ == "__main__":
    main()
