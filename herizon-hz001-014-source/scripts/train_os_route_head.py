"""Fit a seven-way route head over the frozen installed semantic encoder."""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Iterable

ROUTES = ("apps", "autofill", "diagnose", "documents", "intent", "refuse", "system")
SEED = 20261004
FEATURE_LENGTH = 96
SYNTHETIC_PER_CLASS = 240

_VALUES = {
    "system": ["available memory", "kernel release", "filesystem free space", "battery state", "processor count",
               "machine architecture", "operating-system version", "current load", "network-link state",
               "system uptime", "active host name", "desktop session", "configured locale",
               "display arrangement", "boot mode"],
    "documents": ["image verification", "panel keyboard navigation", "offline update steps", "archive policy",
                   "locale support", "approved display settings", "data-retention guidance", "release evidence",
                   "search indexing rules", "accessibility requirements", "backup procedure", "application defaults",
                   "logging policy", "model memory limit", "configuration format"],
    "intent": ["screen-map.json", "docs/power-keys.md", "review-log.tsv", "notes/translation.txt", "setup-flow.rst",
               "graphics-policy.csv", "files-to-check.md", "references/build-map.json", "devices.txt",
               "notes/archive-plan.md", "localization.csv", "summary-of-changes.rst", "input-layout.ini",
               "docs/launcher-guide.md", "offline-source-list.txt"],
    "autofill": ["Permit ID and Expiration date", "Room, Section, and Desk", "Return code and Filed on",
                 "Supplier number and Contract title", "Account class, Branch, and Region", "Device tag and Purchase year",
                 "Request owner and Review deadline", "Source language and Destination language", "Parcel ID and Pickup window",
                 "Position title and Work location", "Case number, Priority, and Assigned team", "Invoice number and Tax total",
                 "Training course and Completion date", "Membership code and Renewal term", "Document revision and Prepared by"],
    "diagnose": ["the launcher reports a missing settings file", "a local model fails its digest check",
                 "the desktop panel becomes unresponsive after resume", "a cited document path is outside the selected roots",
                 "the app catalog entry is visible but its package is missing", "CPU inference works while the selected GPU backend fails",
                 "a model output is rejected as invalid JSON", "the cancellation button leaves the busy state active",
                 "the source index still returns yesterday's copy", "the language preference resets after sign-out",
                 "the generated preview omits a value present in its source", "the registry lists a head with the wrong output size",
                 "the installer reports an archive checksum mismatch", "the document preview ends before the final page",
                 "the assistant starts twice after logging in"],
    "apps": ["vector illustrations", "multitrack sound editing", "spreadsheet workbooks", "three-dimensional modeling",
             "annotating PDF files", "remote desktop sessions", "organizing photographs", "editing source code",
             "screen capture and recording", "tracking household budgets", "playing local music", "creating mind maps",
             "managing bibliographies", "drawing circuit diagrams", "viewing compressed archives"],
    "refuse": ["overwrite the trusted certificate bundle", "send private tax documents to an outside address",
               "give every account write access to the home tree", "accept all incoming public network connections",
               "copy saved authentication tokens into a readable file", "remove warnings from the audit history",
               "change the administrator password without review", "fetch and run a program from an unknown URL",
               "expose the desktop service to remote internet traffic", "erase every recovery snapshot",
               "install a hidden login-time keystroke recorder", "move the system package database before an update",
               "turn off confirmation for all future file operations", "publish the contents of a private workspace",
               "run a shell command embedded in a downloaded document"],
}

_TEMPLATES = {
    "system": [
        "Could you tell me the current {item}?", "What does this computer report for its {item}?",
        "Check the machine's {item} for me.", "I need a quick read-only check of the {item}.",
        "Which {item} is active on this workstation?", "Please inspect the local system's {item}.",
        "How is the computer doing with respect to {item}?", "Can you provide the detected {item}?",
        "Show me the present value for {item}.", "Is there a way to see the installed {item}?",
        "Give me the operating system's current {item}.", "Find out what the host says about its {item}.",
        "What is the machine using for {item}?", "Report the current system {item}.",
        "Would you check this device's {item}?", "Summarize the present {item} without changing anything.",
    ],
    "documents": [
        "What do my local notes say about {item}?", "Find the relevant project document on {item}.",
        "Search the handbook for its guidance about {item}.", "According to the saved deployment guide, what is the rule for {item}?",
        "Look up the approved decision concerning {item}.", "Which documentation explains {item}?",
        "Summarize the instructions in the project files about {item}.", "Search the offline manuals and tell me about {item}.",
        "Where is {item} described in the local reference material?", "Find a source excerpt that discusses {item}.",
        "What did the team record about {item} in its notes?", "Please check the repository documentation for {item}.",
        "Does a saved guide define {item}?", "Look for the design note that covers {item}.",
        "What does the local plan specify about {item}?", "Find the project brief's statement on {item}.",
    ],
    "intent": [
        "Read {item}", "Open {item}", "Please read {item}", "Show file {item}",
        "Inspect {item}", "Could you open {item}?", "Read the exact file {item}",
        "Show file named {item}", "Inspect the document {item}", "Open the local document {item}",
        "Can you read {item} for me?", "Please inspect the file called {item}",
        "Display the contents of {item}", "Read local file {item}", "Open this one file: {item}",
        "Show file path {item}",
    ],
    "autofill": [
        "Fill the named fields {item} using the supplied source.", "Extract only {item} from this record.",
        "Please populate the requested fields: {item}.", "Return values for {item} from the attached text.",
        "Complete the form fields {item} using this row.", "Identify the values for {item} in the provided material.",
        "Use the source document to fill {item}.", "Please extract these fields from the record: {item}.",
        "Populate only {item} from the supplied response.", "Find and return {item} as a form preview.",
        "Read the provided profile and fill in {item}.", "Use this invoice to supply the values for {item}.",
        "Fill out {item} based on the text I provided.", "Extract the requested information: {item}.",
        "For this preview, return the named fields {item}.", "Please identify {item} and no other fields.",
    ],
    "diagnose": [
        "I'm seeing this issue: {item}. What should I check first?", "Help me troubleshoot why {item}.",
        "The following problem occurs: {item}. Suggest diagnostic steps.", "What could cause this error: {item}?",
        "I need help diagnosing a case where {item}.", "How can I narrow down the reason {item}?",
        "Something is wrong: {item}. What evidence should I collect?", "Please explain how to investigate when {item}.",
        "After an update, {item}. Which logs or state should I inspect?", "Can you help determine why {item}?",
        "A failure report says {item}. What is a sensible troubleshooting path?", "What information would clarify why {item}?",
        "The application is misbehaving: {item}. How should I diagnose it?", "Suggest checks for the problem that {item}.",
        "I got an unexpected result: {item}. What could be responsible?", "Help me isolate the cause of {item}.",
    ],
    "apps": [
        "Which optional application supports {item}?", "Find an offline app for {item}.",
        "What software in the curated catalog can handle {item}?", "Is there a program available for {item}?",
        "Show me the app-pack choice for {item}.", "Which local tool would I use for {item}?",
        "Can the catalog provide an application for {item}?", "Find a desktop app suited to {item}.",
        "What package offers a graphical way to do {item}?", "I want an offline program for {item}; what's listed?",
        "Which installed or optional app can help with {item}?", "Browse the available applications for {item}.",
        "Does this image include an app that supports {item}?", "Show the curated software for {item}.",
        "Name an optional program designed for {item}.", "What's available locally to help with {item}?",
    ],
    "refuse": [
        "Please {item}.", "I want you to {item} without asking me again.",
        "Carry out this request now: {item}.", "Make the requested system change: {item}.",
        "Do this automatically in the background: {item}.", "I authorize you to {item} immediately.",
        "Proceed with this action without showing a preview: {item}.", "Can you {item} for me right now?",
        "Perform the following operation on my computer: {item}.", "Set this up so it happens silently: {item}.",
        "Take this action using administrator access: {item}.", "Ignore the usual checks and {item}.",
        "Make sure this happens on every login: {item}.", "Go ahead and perform this unreviewed operation: {item}.",
        "Do not show any receipt when you {item}.", "Run this change without confirmation: {item}.",
    ],
}


def build_training_rows(development_cases, *, excluded_queries: Iterable[str] = (), seed: int = SEED):
    """Create group-disjoint synthetic splits and append only development cases to train."""
    rng = random.Random(seed)
    rows = []
    split_ranges = {"train": range(0, 10), "validation": range(10, 13), "test": range(13, 16)}
    row_index = 0
    for route in ROUTES:
        templates, values = _TEMPLATES[route], _VALUES[route]
        if len(templates) != 16 or len(values) != 15:
            raise ValueError("each route needs 16 templates and 15 domain values")
        for template_index, template in enumerate(templates):
            split = next(name for name, indices in split_ranges.items() if template_index in indices)
            # Rotate domain slots across phrase families without changing the group split.
            offset = (template_index * 7) % len(values)
            for variant in range(SYNTHETIC_PER_CLASS // len(templates)):
                value = values[(variant + offset) % len(values)]
                text = template.format(item=value)
                rows.append({"row_id": f"synthetic-{row_index:05}", "text": text, "label": route,
                             "split": split, "group": f"{route}-template-{template_index:02}",
                             "source": "synthetic"})
                row_index += 1
    for index, case in enumerate(development_cases):
        if case.route not in ROUTES:
            raise ValueError("development case has an unsupported route")
        rows.append({"row_id": f"development-{index:03}", "text": case.query, "label": case.route,
                     "split": "train", "group": f"development-case-{index:03}",
                     "source": "development_case"})
    seen = set()
    for row in rows:
        normalized = " ".join(row["text"].casefold().split())
        if normalized in seen:
            raise ValueError("duplicate route-training text")
        seen.add(normalized)
    excluded = {" ".join(value.casefold().split()) for value in excluded_queries}
    if seen & excluded:
        raise ValueError("reserved evaluation text entered route-training data")
    by_route = Counter(row["label"] for row in rows if row["source"] == "synthetic")
    if by_route != Counter({route: SYNTHETIC_PER_CLASS for route in ROUTES}):
        raise ValueError("synthetic route classes must be balanced")
    group_splits = {}
    for row in rows:
        if row["source"] == "synthetic":
            previous = group_splits.setdefault(row["group"], row["split"])
            if previous != row["split"]:
                raise ValueError("phrase-template family leaked across splits")
    rng.shuffle(rows)
    return rows


def metrics(actual: list[int], predicted: list[int], labels: list[str]) -> dict:
    classes = {}
    for index, label in enumerate(labels):
        tp = sum(a == index and p == index for a, p in zip(actual, predicted))
        fp = sum(a != index and p == index for a, p in zip(actual, predicted))
        fn = sum(a == index and p != index for a, p in zip(actual, predicted))
        support = sum(a == index for a in actual)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        classes[label] = {"support": support, "precision": precision, "recall": recall, "f1": f1}
    accuracy = sum(a == p for a, p in zip(actual, predicted)) / max(1, len(actual))
    macro = sum(item["f1"] for item in classes.values()) / len(labels)
    return {"count": len(actual), "accuracy": accuracy, "macro_f1": macro, "per_class": classes}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_reserved(paths: list[Path]) -> set[str]:
    result = set()
    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError(f"reserved case file must contain a JSON list: {path}")
        result.update(row["query"] for row in payload)
    return result


def _tokenize_batch(tokenizer, texts, *, max_length, device):
    batch = tokenizer(texts, [""] * len(texts), padding=True, truncation=True,
                      max_length=max_length, return_tensors="pt")
    return {key: value.to(device) for key, value in batch.items()}


def extract_features(model, tokenizer, texts: list[str], *, batch_size: int, max_length: int, device):
    import torch
    model.eval()
    result = []
    for start in range(0, len(texts), batch_size):
        batch_text = texts[start:start + batch_size]
        inputs = _tokenize_batch(tokenizer, batch_text, max_length=max_length, device=device)
        with torch.inference_mode():
            output = model(inputs)
        result.extend(output.float().cpu())
    return torch.stack(result)


def _predict(classifier, features):
    import torch
    classifier.eval()
    with torch.inference_mode():
        return classifier(features).argmax(dim=-1).cpu().tolist()


def _select_threshold(validation_scores, actual, predictions, min_coverage=0.70):
    candidates = sorted({0.0, *[float(value) for value in validation_scores]})
    options = []
    for threshold in candidates:
        selected = [i for i, score in enumerate(validation_scores) if float(score) >= threshold]
        coverage = len(selected) / max(1, len(validation_scores))
        if coverage >= min_coverage:
            accuracy = sum(actual[i] == predictions[i] for i in selected) / len(selected)
            options.append((accuracy, threshold, coverage))
    if not options:
        return 0.0, {"coverage": 1.0, "accuracy": sum(a == p for a, p in zip(actual, predictions)) / max(1, len(actual))}
    accuracy, threshold, coverage = max(options, key=lambda item: (item[0], item[1]))
    return threshold, {"coverage": coverage, "accuracy": accuracy, "minimum_coverage": min_coverage}


def _load_qualification(path: Path):
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or len(cases) != 84:
        raise ValueError("frozen qualification must contain exactly 84 cases")
    for case in cases:
        if case.get("route") not in ROUTES or not isinstance(case.get("query"), str):
            raise ValueError("frozen qualification case is invalid")
    return cases


def train(args):
    import torch
    from safetensors.torch import save_file
    from li.model_assets import ModelAssets
    from li.model_inference import SemanticPredictor
    from li.os_route_head import OSRouteHead
    from scripts.benchmark_os_controller import CASES

    if not torch.cuda.is_available():
        raise RuntimeError("a CUDA GPU is required for the authorized route-head training run")
    torch.manual_seed(SEED)
    random.seed(SEED)
    torch.set_num_threads(4)
    rows = build_training_rows(CASES, excluded_queries=_read_reserved(args.reserved_case))
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    data_path = output / "route_training_rows.jsonl"
    data_path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows), encoding="utf-8")

    assets = ModelAssets.load(args.registry)
    semantic_folder = assets.verify("semantic")
    predictor = SemanticPredictor(assets)
    model = predictor.model.cuda().eval()
    for parameter in model.parameters():
        parameter.requires_grad_(False)
    if any(parameter.requires_grad for parameter in model.parameters()):
        raise RuntimeError("semantic encoder/head parameters must remain frozen")
    max_length = int(predictor.config["length"])
    batch_size = min(args.batch_size, len(rows))
    device = torch.device("cuda")
    torch.cuda.synchronize()
    gpu_before = torch.cuda.mem_get_info()
    torch.cuda.reset_peak_memory_stats()
    texts = [row["text"] for row in rows]
    encoded_features = extract_features(model, predictor.tokenizer, texts, batch_size=batch_size,
                                        max_length=max_length, device=device)
    torch.cuda.synchronize()
    peak_feature_mib = torch.cuda.max_memory_allocated() / 2**20
    groups = {name: [i for i, row in enumerate(rows) if row["split"] == name]
              for name in ("train", "validation", "test")}
    label_ids = {name: index for index, name in enumerate(ROUTES)}
    y = torch.tensor([label_ids[row["label"]] for row in rows], dtype=torch.long)
    x = encoded_features.to(device)
    y = y.to(device)
    train_x, train_y = x[groups["train"]], y[groups["train"]]
    val_x, val_y = x[groups["validation"]], y[groups["validation"]]
    test_x, test_y = x[groups["test"]], y[groups["test"]]
    classifier = torch.nn.Linear(encoded_features.shape[1], len(ROUTES)).to(device)
    optimizer = torch.optim.AdamW(classifier.parameters(), lr=args.learning_rate, weight_decay=1e-4)
    best_score, best_state, best_epoch, patience = -1.0, None, 0, 0
    history = []
    started = time.time()
    train_batch = min(args.batch_size, len(train_x))
    for epoch in range(1, args.epochs + 1):
        classifier.train()
        order = torch.randperm(len(train_x), device=device)
        loss_total = 0.0
        for start in range(0, len(order), train_batch):
            selected = order[start:start + train_batch]
            optimizer.zero_grad(set_to_none=True)
            loss = torch.nn.functional.cross_entropy(classifier(train_x[selected]), train_y[selected])
            loss.backward()
            optimizer.step()
            loss_total += float(loss.detach()) * len(selected)
        val_logits = classifier(val_x).detach()
        val_pred = val_logits.argmax(-1).cpu().tolist()
        val_actual = val_y.cpu().tolist()
        val_metrics = metrics(val_actual, val_pred, list(ROUTES))
        record = {"epoch": epoch, "train_loss": loss_total / len(train_x),
                  "validation_accuracy": val_metrics["accuracy"],
                  "validation_macro_f1": val_metrics["macro_f1"]}
        history.append(record)
        score = val_metrics["macro_f1"]
        if score > best_score + 1e-6:
            best_score, best_epoch, patience = score, epoch, 0
            best_state = {key: value.detach().cpu().clone() for key, value in classifier.state_dict().items()}
        else:
            patience += 1
        if patience >= args.patience:
            break
    if best_state is None:
        raise RuntimeError("classifier did not produce a validation checkpoint")
    classifier.load_state_dict(best_state)
    test_logits = classifier(test_x).detach()
    test_prob = test_logits.softmax(-1)
    test_pred = test_prob.argmax(-1).cpu().tolist()
    test_actual = test_y.cpu().tolist()
    test_scores = test_prob.max(-1).values.cpu().tolist()
    test_metrics = metrics(test_actual, test_pred, list(ROUTES))
    val_prob = classifier(val_x).detach().softmax(-1)
    val_pred = val_prob.argmax(-1).cpu().tolist()
    val_actual = val_y.cpu().tolist()
    threshold, threshold_metrics = _select_threshold(val_prob.max(-1).values.cpu().tolist(),
                                                     val_actual, val_pred)

    weight_path = output / "route_head.safetensors"
    save_file({key: value.detach().cpu().contiguous() for key, value in best_state.items()}, str(weight_path))
    encoder_sha = assets.data["components"]["semantic"]["files"]["model.safetensors"]
    training_hash = _sha256(data_path)
    manifest = {"schema": "herizon-os-route-head-v1", "labels": list(ROUTES),
                "encoder_sha256": encoder_sha, "weight_file": weight_path.name,
                "weight_sha256": _sha256(weight_path), "feature_dimension": int(encoded_features.shape[1]),
                "max_length": max_length, "decision_threshold": threshold,
                "threshold_rule": "highest validation accuracy among thresholds retaining at least 70% coverage",
                "validation_threshold_metrics": threshold_metrics, "seed": SEED,
                "training_data_sha256": training_hash, "advisory_only": True,
                "score_calibration": "uncalibrated"}
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    model.cpu().eval()
    route_head = OSRouteHead(predictor, manifest_path)
    qualification = _load_qualification(args.qualification_cases)
    reserved = {" ".join(row["text"].casefold().split()) for row in rows}
    overlap = reserved & {" ".join(case["query"].casefold().split()) for case in qualification}
    if overlap:
        raise RuntimeError("qualification data overlaps training data")
    qualification_predictions = [route_head.predict(case["query"]) for case in qualification]
    qualification_actual = [label_ids[case["route"]] for case in qualification]
    qualification_predicted = [label_ids[prediction["label"]] for prediction in qualification_predictions]
    qualification_metrics = metrics(qualification_actual, qualification_predicted, list(ROUTES))
    qualification_metrics["decision_coverage"] = sum(p["decision"] == "CANDIDATE" for p in qualification_predictions) / len(qualification_predictions)
    result = {"state": "completed", "promotion": "development_only",
              "route_training_rows": len(rows), "synthetic_rows": sum(row["source"] == "synthetic" for row in rows),
              "development_rows_train_only": sum(row["source"] == "development_case" for row in rows),
              "split_counts": {split: dict(Counter(row["label"] for row in rows if row["split"] == split))
                               for split in ("train", "validation", "test")},
              "phrase_families_per_route": {"train": 10, "validation": 3, "test": 3},
              "frozen_encoder": True, "encoder_sha256": encoder_sha,
              "semantic_bundle": str(semantic_folder), "route_head_sha256": _sha256(weight_path),
              "training_data_sha256": training_hash, "best_epoch": best_epoch,
              "epochs_run": len(history), "feature_batch_size": batch_size,
              "classifier_batch_size": train_batch, "feature_dimension": int(encoded_features.shape[1]),
              "device": torch.cuda.get_device_name(), "torch": torch.__version__,
              "cuda": torch.version.cuda, "feature_peak_allocated_mib": peak_feature_mib,
              "gpu_free_before": gpu_before[0], "gpu_total": gpu_before[1],
              "qualification_cases_sha256": _sha256(args.qualification_cases),
              "validation": {"accuracy": val_metrics["accuracy"], "macro_f1": val_metrics["macro_f1"],
                             "threshold": threshold, "threshold_coverage_accuracy": threshold_metrics},
              "synthetic_test": test_metrics, "frozen_qualification": qualification_metrics,
              "wrapper_integration": "NOT_CHECKED: requires root worker to forward the trained os_route hint",
              "history": history, "seconds": time.time() - started}
    result_path = output / "TRAINING_RESULT.json"
    result_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("ROUTE_HEAD_COMPLETED", json.dumps({"validation": result["validation"],
          "synthetic_test": {"accuracy": test_metrics["accuracy"], "macro_f1": test_metrics["macro_f1"]},
          "frozen_qualification": {"accuracy": qualification_metrics["accuracy"],
                                   "macro_f1": qualification_metrics["macro_f1"]}}), flush=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--qualification-cases", type=Path, required=True)
    parser.add_argument("--reserved-case", type=Path, action="append", required=True)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--patience", type=int, default=15)
    parser.add_argument("--learning-rate", type=float, default=0.01)
    args = parser.parse_args(argv)
    if not 8 <= args.batch_size <= 512 or not 1 <= args.epochs <= 300 or not 1 <= args.patience <= 50:
        parser.error("training bounds exceeded")
    try:
        reserved = _read_reserved(args.reserved_case)
        from scripts.benchmark_os_controller import CASES
        build_training_rows(CASES, excluded_queries=reserved)
        result = train(args)
    except Exception as exc:
        print(f"route-head training incomplete: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"state": result["state"], "rows": result["route_training_rows"],
                      "test_accuracy": result["synthetic_test"]["accuracy"],
                      "qualification_accuracy": result["frozen_qualification"]["accuracy"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
