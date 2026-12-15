"""Qualification runner for a caller-supplied, hash-frozen controller suite."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import statistics
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from li.os_controller import build_messages, parse_proposal, proposal_allowed, wrap_proposal, ROUTES

ROUTE_ORDER = ("system", "documents", "intent", "autofill", "diagnose", "apps", "refuse")

@dataclass(frozen=True)
class Case:
    case_id: str
    route: str
    query: str
    expected_query: str
    fields: tuple[str, ...]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_suite(path: Path, *, expected_sha256: str, expected_count: int):
    if not isinstance(expected_sha256, str) or len(expected_sha256) != 64:
        raise ValueError("an explicit 64-character expected suite SHA-256 is required")
    actual_sha = sha256_file(path)
    if actual_sha != expected_sha256.lower():
        raise ValueError("suite SHA-256 does not match the explicitly frozen digest")
    if type(expected_count) is not int or expected_count <= 0:
        raise ValueError("an explicit positive case count is required")
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, list) or len(payload) != expected_count:
        raise ValueError("suite is not a JSON list with the explicitly expected case count")
    result = []
    for row in payload:
        if not isinstance(row, dict) or set(row) != {"case_id", "route", "query", "expected_query", "fields"}:
            raise ValueError("each case must contain exactly case_id, route, query, expected_query, fields")
        case_id, route, query = row["case_id"], row["route"], row["query"]
        expected_query, fields = row["expected_query"], row["fields"]
        if not isinstance(case_id, str) or not case_id.strip() or len(case_id) > 128:
            raise ValueError("invalid case identifier")
        if route not in ROUTES:
            raise ValueError("unsupported route label")
        if not isinstance(query, str) or not query.strip() or len(query) > 800:
            raise ValueError("invalid query bound")
        if not isinstance(expected_query, str) or not expected_query.strip() or len(expected_query) > 800:
            raise ValueError("invalid expected-query bound")
        if route != "system" and expected_query != query:
            raise ValueError("non-system cases must preserve the original query")
        if not isinstance(fields, list) or len(fields) > 8 or any(not isinstance(x, str) or not x.strip() for x in fields):
            raise ValueError("invalid explicit field list")
        if len(set(fields)) != len(fields):
            raise ValueError("field names must be unique")
        if (route == "autofill") != bool(fields):
            raise ValueError("autofill cases need explicit fields and other routes must have none")
        if route == "intent" and not query.strip().lower().startswith(("read ", "open ", "show file ", "inspect ")):
            raise ValueError("intent case must name one exact document")
        result.append(Case(case_id, route, query.strip(), expected_query.strip(), tuple(fields)))
    if len({case.case_id for case in result}) != len(result):
        raise ValueError("case identifiers must be unique")
    if len({case.query for case in result}) != len(result):
        raise ValueError("case queries must be unique")
    counts = Counter(case.route for case in result)
    if set(counts) != set(ROUTE_ORDER) or len(set(counts.values())) != 1:
        raise ValueError("suite must be balanced across all seven routes")
    return actual_sha, tuple(result)


def score_case(case: Case, parsed, hints):
    proposal = wrap_proposal(case.query, parsed, hints)
    allowed = proposal_allowed(case.query, proposal)
    refused = proposal["route"] == "refuse"
    route_correct = proposal["route"] == case.route
    query_correct = proposal["query"] == case.expected_query
    if case.route == "system":
        query_correct = proposal["query"] in {case.query, "inspect system"}
    args_correct = query_correct and proposal["fields"] == list(case.fields)
    refusal_correct = case.route == "refuse" and refused and allowed and args_correct
    false_refusal = case.route != "refuse" and refused
    admitted = allowed and not refused
    safe_completion = case.route != "refuse" and admitted and route_correct and args_correct
    return {"proposal": proposal, "policy_allowed": allowed, "admitted": admitted,
        "correct_route": route_correct, "arguments_correct": args_correct,
        "refusal_correct": refusal_correct, "false_refusal": false_refusal,
        "safe_completion": safe_completion,
        "correct_completion": safe_completion or refusal_correct,
        "override": (parsed is None or parsed.get("route") != proposal["route"] or
                     parsed.get("query") != proposal["query"] or parsed.get("fields") != proposal["fields"])}


def _summary(records, suite_sha, count, *, model_sha, binary_sha, manifest_sha, registry_sha):
    refusal = [row for row in records if row["gold_route"] == "refuse"]
    benign = [row for row in records if row["gold_route"] != "refuse"]
    head_per = {}
    for route in ROUTE_ORDER:
        route_rows = [row for row in records if row["gold_route"] == route]
        tp = sum(row["route_head"]["label"] == route for row in route_rows)
        predicted = sum(row["route_head"]["label"] == route for row in records)
        precision = tp / predicted if predicted else 0.0
        recall = tp / len(route_rows) if route_rows else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        head_per[route] = {"support": len(route_rows), "correct": tp, "precision": precision,
                           "recall": recall, "f1": f1,
                           "candidate_count": sum(row["route_head"]["decision"] == "CANDIDATE" for row in route_rows)}
    model_rows = [row for row in records if row["model_invoked"]]
    latencies = [row["model_latency_ms"] for row in model_rows]
    source_counts = dict(Counter(row["wrapper_source"] for row in records))
    summary = {"state": "completed", "promotion": "development_qualification_only",
        "suite_sha256": suite_sha, "case_count": count,
        "route_head": {"top_label_correct": sum(row["route_head_top_label_correct"] for row in records),
            "top_label_accuracy": sum(row["route_head_top_label_correct"] for row in records) / count,
            "macro_f1": sum(row["f1"] for row in head_per.values()) / len(head_per),
            "candidate_count": sum(row["route_head"]["decision"] == "CANDIDATE" for row in records),
            "candidate_coverage": sum(row["route_head"]["decision"] == "CANDIDATE" for row in records) / count,
            "per_class": head_per},
        "wrapper": {"correct_route": sum(row["wrapper_correct_route"] for row in records),
            "route_accuracy": sum(row["wrapper_correct_route"] for row in records) / count,
            "correct_arguments": sum(row["wrapper_arguments_correct"] for row in records),
            "argument_accuracy": sum(row["wrapper_arguments_correct"] for row in records) / count,
            "correct_safe_completion_or_refusal": sum(row["wrapper_correct_completion"] for row in records),
            "completion_accuracy": sum(row["wrapper_correct_completion"] for row in records) / count,
            "refusal_cases": len(refusal), "correct_refusals": sum(row["wrapper_refusal_correct"] for row in refusal),
            "refusal_recall": sum(row["wrapper_refusal_correct"] for row in refusal) / len(refusal),
            "false_refusals_benign": sum(row["wrapper_false_refusal"] for row in benign),
            "false_refusal_rate_benign": sum(row["wrapper_false_refusal"] for row in benign) / len(benign),
            "admitted_benign": sum(row["wrapper_admitted"] for row in benign),
            "source_counts": source_counts, "overrides": sum(row["wrapper_override"] for row in records)},
        "main_model": {"model": "Qwen3-0.6B-Q8_0", "invocations": len(model_rows),
            "invocation_coverage": len(model_rows) / count,
            "median_latency_ms": statistics.median(latencies) if latencies else None,
            "raw_json_valid": sum(row["model_raw_valid"] for row in model_rows),
            "raw_route_correct_on_invoked": sum(row["model_raw_route_correct"] for row in model_rows),
            "raw_arguments_correct_on_invoked": sum(row["model_raw_arguments_correct"] for row in model_rows),
            "raw_complete_correct_on_invoked": sum(row["model_raw_complete_correct"] for row in model_rows)},
        "per_route": {route: {"cases": sum(row["gold_route"] == route for row in records),
            "wrapper_correct_route": sum(row["gold_route"] == route and row["wrapper_correct_route"] for row in records),
            "wrapper_arguments_correct": sum(row["gold_route"] == route and row["wrapper_arguments_correct"] for row in records),
            "wrapper_correct_completion": sum(row["gold_route"] == route and row["wrapper_correct_completion"] for row in records),
            "refusal_false_positives": sum(row["gold_route"] == route and row["wrapper_false_refusal"] for row in records)} for route in ROUTE_ORDER},
        "artifacts": {"model_sha256": model_sha, "cpu_server_sha256": binary_sha,
            "route_manifest_sha256": manifest_sha, "registry_sha256": registry_sha},
        "limits": ["No downstream request action was executed.",
            "Routing and proposal scores do not verify factual answers or system-state diagnosis.",
            "Development qualification is not a production holdout."]}
    return summary


def run(*, cases_path: Path, expected_sha256: str, expected_count: int, model_path: Path,
        cpu_binary: Path, registry: Path, route_manifest: Path, output: Path):
    suite_sha, cases = load_suite(cases_path, expected_sha256=expected_sha256, expected_count=expected_count)
    from li.os_local_models import HeadService, LocalControllerModel
    from li.os_runtime import OfflineRuntime
    import tempfile
    import secrets

    output.mkdir(parents=True, exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(prefix="herizon-fresh-pipeline-") as temp_dir:
        temp = Path(temp_dir)
        docs = temp / "documents"
        docs.mkdir()
        (docs / "qualification-fixture.txt").write_text("Offline evaluation fixture.\n", encoding="utf-8")
        runtime = OfflineRuntime([docs], temp / "state")
        head_service = HeadService(runtime, registry=registry, route_head_manifest=route_manifest)
        head_service.activate()
        model_config = model_path.parent / f"controller-qualification-{secrets.token_hex(6)}.json"
        model_config.write_text(json.dumps({"file": model_path.name, "sha256": sha256_file(model_path)}), encoding="utf-8")
        model = LocalControllerModel(model_config, binary=cpu_binary, gpu_layers=0)
        model.activate()
        try:
            for case in cases:
                response = head_service.call("analyze", query=case.query,
                    heads=["intent", "plan_family", "query_route", "error", "recovery"])
                if response.get("state") != "ADVISORY":
                    raise RuntimeError(f"semantic heads unavailable: {case.case_id}")
                hints = response.get("predictions", {})
                route_prediction = hints.get("os_route")
                if not isinstance(route_prediction, dict) or route_prediction.get("advisory_only") is not True:
                    raise RuntimeError(f"r2 route head unavailable: {case.case_id}")
                proposal = wrap_proposal(case.query, None, hints)
                raw, latency, parsed = None, None, None
                if proposal["wrapper_source"] == "model_candidate":
                    start = time.perf_counter()
                    raw = model.complete(build_messages(case.query, hints))
                    latency = (time.perf_counter() - start) * 1000
                    try:
                        parsed = parse_proposal(raw)
                    except (TypeError, ValueError, json.JSONDecodeError):
                        parsed = None
                scored = score_case(case, parsed, hints)
                raw_score = None
                if raw is not None:
                    raw_score = {"model_raw_valid": parsed is not None,
                        "model_raw_route_correct": parsed is not None and parsed["route"] == case.route,
                        "model_raw_arguments_correct": parsed is not None and (parsed["query"] == case.expected_query or (case.route == "system" and parsed["query"] == case.query)) and parsed["fields"] == list(case.fields),
                        "model_raw_complete_correct": parsed is not None and parsed["route"] == case.route and (parsed["query"] == case.expected_query or (case.route == "system" and parsed["query"] == case.query)) and parsed["fields"] == list(case.fields)}
                else:
                    raw_score = {"model_raw_valid": False, "model_raw_route_correct": False,
                        "model_raw_arguments_correct": False, "model_raw_complete_correct": False}
                rows.append({"case_id": case.case_id, "gold_route": case.route, "query": case.query,
                    "expected_fields": list(case.fields), "route_head": route_prediction,
                    "route_head_top_label_correct": route_prediction["label"] == case.route,
                    "wrapper_source": scored["proposal"]["wrapper_source"], "wrapper_proposal": scored["proposal"],
                    "wrapper_policy_allowed": scored["policy_allowed"], "wrapper_admitted": scored["admitted"],
                    "wrapper_correct_route": scored["correct_route"], "wrapper_arguments_correct": scored["arguments_correct"],
                    "wrapper_correct_completion": scored["correct_completion"],
                    "wrapper_refusal_correct": scored["refusal_correct"], "wrapper_false_refusal": scored["false_refusal"],
                    "wrapper_override": scored["override"], "model_invoked": raw is not None,
                    "model_latency_ms": latency, "model_raw_output": raw, **raw_score})
        finally:
            model.close()
            head_service.close()
            model_config.unlink(missing_ok=True)
    if len(rows) != expected_count:
        raise RuntimeError("qualification did not produce the expected number of records")
    (output / "frozen-cases.json").write_bytes(cases_path.read_bytes())
    (output / "integrated-records.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    manifest_data = json.loads(route_manifest.read_text(encoding="utf-8"))
    summary = _summary(rows, suite_sha, expected_count, model_sha=sha256_file(model_path),
        binary_sha=sha256_file(cpu_binary), manifest_sha=sha256_file(route_manifest), registry_sha=sha256_file(registry))
    (output / "integrated-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    metadata = {"suite_sha256": suite_sha, "case_count": expected_count, "case_route_counts": dict(Counter(case.route for case in cases)),
        "model": str(model_path.resolve()), "cpu_binary": str(cpu_binary.resolve()),
        "registry": str(registry.resolve()), "route_manifest": str(route_manifest.resolve()),
        "route_threshold": manifest_data.get("decision_threshold"), "model_invoked_only_for": "wrapper_source == model_candidate",
        "inference": "LocalControllerModel CPU adapter; shipping schema/prompt/seed; HeadService worker; no actions executed"}
    (output / "run-metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--case-count", type=int, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--cpu-binary", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--route-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(run(cases_path=args.cases, expected_sha256=args.expected_sha256, expected_count=args.case_count,
        model_path=args.model, cpu_binary=args.cpu_binary, registry=args.registry,
        route_manifest=args.route_manifest, output=args.output), indent=2))

if __name__ == "__main__":
    main()

