def test_current_footprints_preserve_all_contexts_and_apply_the_16k_gate():
    """A fresh model must not inherit an old footprint or be admitted from 4K."""
    from farm.bench.current_model_measurement import build_current_footprints

    pull_receipt = {
        "manifest_hash": "sha256:selection",
        "outcomes": [
            {
                "manifest_id": "vendor/current-4b",
                "tag": "hf.co/vendor/current-4b:Q4_K_M",
                "byte_count": 1234,
                "digest": "abc",
                "status": "ready",
                "runtime_probe": {"status": "ok"},
            },
            {
                "manifest_id": "vendor/not-addressable",
                "tag": "hf.co/vendor/not-addressable:bad",
                "status": "failed",
                "failure_class": "not_ollama_tag_addressable",
            },
        ],
    }
    observations = [
        {"model_key": "vendor/current-4b", "num_ctx_requested": ctx,
         "status": "OK", "static_vram_mib": 3000, "working_vram_mib": working,
         "num_ctx_effective": ctx}
        for ctx, working in ((4096, 3200), (8192, 3400), (16384, 3900), (32768, 5000))
    ]

    actual = build_current_footprints(pull_receipt, observations)

    candidate = actual["candidates"]["vendor/current-4b"]
    assert candidate["tag"] == "hf.co/vendor/current-4b:Q4_K_M"
    assert set(candidate["by_context"]) == {"4096", "8192", "16384", "32768"}
    assert candidate["resident_admitted"] is True
    assert candidate["resident_reason"] is None
    assert actual["candidates"]["vendor/not-addressable"] == {
        "tag": "hf.co/vendor/not-addressable:bad",
        "acquisition_status": "failed",
        "resident_admitted": False,
        "resident_reason": "acquisition_failed:not_ollama_tag_addressable",
    }


def test_measurement_plan_never_schedules_an_unprobed_acquisition():
    """A tag that merely exists in a receipt cannot enter the GPU measurement loop."""
    from farm.bench.current_model_measurement import ready_measurement_plan

    assert ready_measurement_plan({"outcomes": [
        {"manifest_id": "ready", "tag": "hf.co/vendor/ready:Q4_K_M",
         "status": "ready", "runtime_probe": {"status": "ok"}},
        {"manifest_id": "unprobed", "tag": "hf.co/vendor/unprobed:Q4_K_M",
         "status": "ready", "runtime_probe": {"status": "failed"}},
        {"manifest_id": "failed", "tag": "hf.co/vendor/failed:Q4_K_M",
         "status": "failed"},
    ]}) == [{"model_key": "ready", "tag": "hf.co/vendor/ready:Q4_K_M"}]
