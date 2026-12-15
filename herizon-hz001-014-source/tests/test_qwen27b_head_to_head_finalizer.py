from scripts.finalize_qwen27b_head_to_head import summarize


def test_qwen_finalizer_ranks_exact_successes_before_speed():
    rows = [
        {"arm": "current::qwen36-q3-16k", "success": True, "partial": 1.0,
         "ctx_outcome": "OK", "wall_s": 40.0, "vram_peak_mib": 11170},
        {"arm": "current::qwen36-q3-16k", "success": False, "partial": 0.5,
         "ctx_outcome": "CTX_OVERFLOW", "wall_s": 20.0, "vram_peak_mib": 11170},
        {"arm": "current::qwen38-q2-16k", "success": True, "partial": 1.0,
         "ctx_outcome": "OK", "wall_s": 10.0, "vram_peak_mib": 13214},
        {"arm": "current::qwen38-q2-16k", "success": True, "partial": 1.0,
         "ctx_outcome": "OK", "wall_s": 10.0, "vram_peak_mib": 13214},
    ]

    summary = summarize(rows)

    assert summary["winner"]["arm"] == "current::qwen38-q2-16k"
    assert summary["arms"]["current::qwen36-q3-16k"]["exact_successes"] == 1
    assert summary["arms"]["current::qwen36-q3-16k"]["ctx_non_ok"] == 1
