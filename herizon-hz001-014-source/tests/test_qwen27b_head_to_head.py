from scripts.run_qwen27b_head_to_head import CONTEXT, QWEN36_TAG, QWEN38_TAG, comparison_documents


def test_head_to_head_has_only_the_two_measured_16k_qwen_arms():
    profiles, footprints = comparison_documents()
    assert CONTEXT == 16384
    assert [item["id"] for item in profiles["profiles"]] == ["qwen36-q3-16k", "qwen38-q2-16k"]
    assert all(item["status"] == "ready" and item["budget_mib"] == 13700 for item in profiles["profiles"])
    assert footprints["candidates"]["qwen36_q3"]["tag"] == QWEN36_TAG
    assert footprints["candidates"]["qwen38_q2"]["tag"] == QWEN38_TAG
