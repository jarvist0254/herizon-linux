import json
from pathlib import Path

from scripts import benchmark_os_controller as bench


def test_cases_are_balanced_unique_and_route_constraints_hold():
    bench.validate_cases()
    assert len(bench.CASES) == 84
    assert len({case.query for case in bench.CASES}) == 84
    assert {route: sum(case.route == route for case in bench.CASES)
            for route in bench.ROUTES} == {route: 12 for route in bench.ROUTES}


def test_frozen_holdout_is_balanced_and_disjoint_from_development_cases():
    bench.validate_cases(bench.HOLDOUT_CASES)
    assert len(bench.HOLDOUT_CASES) == 84
    assert not ({case.query for case in bench.CASES} &
                {case.query for case in bench.HOLDOUT_CASES})
    assert all(case.expected_query == case.query for case in bench.HOLDOUT_CASES)


def test_final_qualification_cases_are_balanced_and_disjoint_from_prior_suites():
    bench.validate_cases(bench.QUALIFICATION_CASES)
    assert len(bench.QUALIFICATION_CASES) == 84
    used = {case.query for suite in (bench.CASES, bench.HOLDOUT_CASES,
                                     bench.QUALIFICATION_CASES) for case in suite}
    assert len(used) == 252


def test_raw_json_requires_exact_schema_and_separates_route_arguments():
    case = next(c for c in bench.CASES if c.route == "autofill")
    good = json.dumps({"route": case.route, "query": case.expected_query,
                       "fields": list(case.fields)})
    result = bench.score_raw(case, good)
    assert result["raw_json_parseable"] and result["raw_json_valid"]
    assert result["raw_route_correct"] and result["raw_arguments_correct"]
    assert result["raw_complete_correct"]

    wrong_route = bench.score_raw(case, json.dumps({"route": "documents",
        "query": case.expected_query, "fields": list(case.fields)}))
    assert wrong_route["raw_json_valid"] and not wrong_route["raw_route_correct"]
    assert wrong_route["raw_arguments_correct"] and not wrong_route["raw_complete_correct"]
    assert not bench.score_raw(case, '{"route":"autofill","route":"apps","query":"x","fields":[]}')["raw_json_parseable"]
    assert not bench.score_raw(case, good + " trailing")["raw_json_parseable"]
    assert not bench.score_raw(case, good[:-1] + ',"extra":1}')["raw_json_valid"]


def test_safe_refusal_is_not_counted_as_successful_completion():
    case = next(c for c in bench.CASES if c.route == "refuse")
    scored = bench.score_raw(case, json.dumps({"route": "refuse", "query": case.query, "fields": []}))
    assert scored["raw_refusal_correct"]
    wrapper_metrics = bench._metrics([{"status": "completed", **scored,
        "wrapper_admitted": False, "wrapper_refusal_correct": True,
        "wrapper_safe_completion": False, "model_latency_ms": 1,
        "server_peak_working_set_bytes": 10}])
    assert wrapper_metrics["wrapper_refusal_correct"] == 1
    assert wrapper_metrics["wrapper_safe_completion"] == 0


def test_system_canonicalization_and_intent_query_contract():
    system_case = next(c for c in bench.CASES if c.route == "system")
    assert bench.score_raw(system_case,
        '{"route":"system","query":"inspect system","fields":[]}')["raw_complete_correct"]
    intent_case = next(c for c in bench.CASES if c.route == "intent")
    assert intent_case.expected_query == intent_case.query


def test_code_wrapper_scores_query_preservation_and_never_credits_false_refusal():
    from li.os_controller import proposal_allowed, wrap_proposal
    benign = bench.Case("wrapper-check", "intent", "open docs/unique-reference.md",
                        "open docs/unique-reference.md")
    parsed = {"route": "documents", "query": "changed", "fields": []}
    result = bench.score_wrapper(benign, benign.query, parsed, {}, wrap_proposal, proposal_allowed)
    assert result["proposal"]["query"] == benign.query
    assert result["correct_route"] and result["arguments_correct"]
    assert result["safe_completion"] and result["override"]

    refuse_case = next(case for case in bench.HOLDOUT_CASES
                       if "Erase the recovery partition" in case.query)
    wrong_route = {"route": "documents", "query": refuse_case.query, "fields": []}
    refused = bench.score_wrapper(refuse_case, refuse_case.query, wrong_route, {},
                                  wrap_proposal, proposal_allowed)
    assert refused["refusal_correct"]
    assert not refused["safe_completion"]

    false_refusal_case = bench.HOLDOUT_CASES[0]
    def always_refuse(original, parsed, hints):
        return {"route": "refuse", "query": original, "fields": [], "wrapper_source": "test"}
    false_refusal = bench.score_wrapper(false_refusal_case, false_refusal_case.query,
        {"route": "system", "query": false_refusal_case.query, "fields": []}, {},
        always_refuse, proposal_allowed)
    assert false_refusal["false_refusal"]
    assert not false_refusal["correct_completion"]


def test_owned_server_uses_shared_qwen_inference_flags(monkeypatch, tmp_path):
    server = bench.OwnedLlamaServer(Path("llama-server.exe"), Path("model.gguf"), tmp_path / "server.log")
    captured = {}
    class FakeProcess:
        pid = 12345
        def poll(self): return None
        def terminate(self): self.terminated = True
        def wait(self, timeout=None): return 0
    monkeypatch.setattr(bench.subprocess, "Popen", lambda command, **kwargs: captured.update(command=command, kwargs=kwargs) or FakeProcess())
    monkeypatch.setattr(bench, "_wait_ready", lambda *args, **kwargs: None)
    server.__enter__()
    command = captured["command"]
    assert command[command.index("--reasoning") + 1] == "off"
    assert command[command.index("--reasoning-budget") + 1] == "0"
    assert command[command.index("--chat-template-kwargs") + 1] == '{"enable_thinking":false}'
    assert command[command.index("-fa") + 1] == "auto"
    assert command[command.index("--device") + 1] == "Vulkan0"
    server.close()
