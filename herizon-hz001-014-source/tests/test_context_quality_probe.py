import json


def test_probe_generation_options_keep_reasoning_explicit_and_bounded():
    import pytest
    from scripts.optimization_context_quality import generation_options
    assert generation_options(False, 1024) == {"think": False, "max_tokens": 1024}
    assert generation_options(True, 4096) == {"think": True, "max_tokens": 4096}
    for think, output in [("true", 1024), (True, True), (True, 0), (True, 4097)]:
        with pytest.raises(ValueError):
            generation_options(think, output)


def test_quality_acceptance_requires_measured_gpu_headroom():
    from scripts.optimization_context_quality import finalize_headroom
    receipt = {"status": "passed", "gpu_samples": [], "minimum_headroom_mib": 1300}
    finalize_headroom(receipt)
    assert receipt["status"] == "headroom_not_checked"
    receipt = {"status": "passed", "minimum_headroom_mib": 1300,
        "gpu_samples": [{"used_mib": 15000, "total_mib": 16303, "free_mib":1303}]}
    finalize_headroom(receipt)
    assert receipt["status"] == "passed"
    assert receipt["peak_gpu_mib"] == 15000
    receipt["gpu_samples"].append({"used_mib": 14700, "total_mib": 16303, "free_mib":1295})
    finalize_headroom(receipt)
    assert receipt["status"] == "headroom_not_accepted"
    receipt["status"] = "quality_not_accepted"
    receipt["gpu_samples"] = []
    finalize_headroom(receipt)
    assert receipt["status"] == "quality_not_accepted"
    receipt.update(status="passed", gpu_samples=[{"used_mib":14000,"total_mib":16303}])
    finalize_headroom(receipt)
    assert receipt["status"] == "headroom_not_checked"


def test_quality_validator_requires_field_association_and_exact_source_fidelity():
    from scripts.optimization_context_quality import validate_answer
    expected = {"start": "MAPLE-801", "middle": "COPPER-552", "end": "ORBIT-1026",
        "port": 8127, "health_path": "/readyz", "records_per_batch_round": 66,
        "actual_delay_ms": 1875, "intended_delay_ms": 875,
        "bug": "one_extra_sleep", "sources": ["runtime_settings.py", "retry_policy.py", "deployment_notes.md"]}
    assert validate_answer(json.dumps(expected), 70)["passed"] is True
    assert validate_answer(json.dumps({**expected, "port": 9001}), 70)["passed"] is False
    assert validate_answer(json.dumps({**expected, "start": "ORBIT-1026", "end": "MAPLE-801"}), 70)["passed"] is False
    assert validate_answer(json.dumps({**expected, "sources": ["invented.py"]}), 70)["passed"] is False


def test_quality_validator_cannot_pass_by_merely_listing_all_expected_strings():
    from scripts.optimization_context_quality import validate_answer
    result = validate_answer("MAPLE-801 COPPER-552 ORBIT-1026 8127 66 1875 875", 70)
    assert result["passed"] is False


def test_quality_input_preserves_three_live_sources_and_long_reference_positions():
    from scripts.optimization_context_quality import build_messages
    messages, sources = build_messages(70, 1200)
    assert {source["label"] for source in sources} == {"runtime_settings.py", "retry_policy.py", "deployment_notes.md"}
    assert all(len(source["sha256"]) == 64 for source in sources)
    text = messages[-1]["content"]
    assert text.index("MAPLE-801") < text.index("COPPER-552") < text.index("ORBIT-1026")
    assert "range(attempts)" in messages[0]["content"]
    assert "PORT = 8127" in messages[0]["content"]
