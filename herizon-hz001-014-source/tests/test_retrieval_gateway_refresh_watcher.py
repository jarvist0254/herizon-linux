from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_retrieval_refresh_watcher_requires_a_sealed_task_before_gateway_restart():
    script_path = ROOT / "scripts" / "refresh_gateway_after_retrieval.ps1"
    assert script_path.is_file()
    script = script_path.read_text(encoding="utf-8")

    assert "next_offset" in script
    assert "LocalAIManifestRetrieval" in script
    assert "LastTaskResult" in script
    assert "qwen36-q3-16k" in script
    assert "start_local_inference_gateway.ps1" in script
