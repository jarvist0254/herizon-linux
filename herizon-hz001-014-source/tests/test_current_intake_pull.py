def test_pull_plan_uses_only_admitted_records_and_keeps_manifest_identity():
    """A verdict bypass could download excluded or license-ineligible models."""
    from farm.bench.current_intake_pull import render_pull_plan

    manifest = {
        "admitted": [
            {
                "repo_id": "vendor/recent-coder-4b-gguf",
                "gguf_files": ["recent-coder-Q5_K_M.gguf", "recent-coder-Q4_K_M.gguf"],
            },
        ],
        "excluded": [
            {
                "repo_id": "vendor/noncommercial",
                "gguf_files": ["model-Q4_K_M.gguf"],
            },
        ],
    }

    assert render_pull_plan(manifest) == [
        {
            "manifest_id": "vendor/recent-coder-4b-gguf",
            "gguf_file": "recent-coder-Q4_K_M.gguf",
            "tag": "hf.co/vendor/recent-coder-4b-gguf:recent-coder-Q4_K_M",
        }
    ]


def test_pull_execution_records_post_pull_daemon_evidence_and_runtime_probe():
    """A successful stream without a tag or probe is not evidence that a model is usable."""
    from farm.bench.current_intake_pull import execute_pull_plan

    installed = {}

    def tag_index():
        return installed.copy()

    def pull(tag: str):
        installed[tag] = {"name": tag, "size": 123456, "digest": "sha256:verified"}
        return None

    receipt = execute_pull_plan(
        [{"manifest_id": "vendor/recent", "gguf_file": "model-Q4_K_M.gguf", "tag": "hf.co/vendor/recent:model-Q4_K_M"}],
        tag_index=tag_index,
        pull=pull,
        probe=lambda tag: {"status": "ok", "model": tag},
        runner_active=lambda: False,
    )

    assert receipt == {
        "outcomes": [
            {
                "manifest_id": "vendor/recent",
                "gguf_file": "model-Q4_K_M.gguf",
                "tag": "hf.co/vendor/recent:model-Q4_K_M",
                "status": "ready",
                "byte_count": 123456,
                "digest": "sha256:verified",
                "runtime_probe": {"status": "ok", "model": "hf.co/vendor/recent:model-Q4_K_M"},
                "failure_class": None,
            }
        ]
    }


def test_pull_rejects_wrong_tier_manifest(tmp_path):
    """Research pulls must not accept a commercial path by name alone."""
    from farm.bench.current_intake_pull import load_intake

    intake = tmp_path / "current_model_intake.json"
    intake.write_text(json.dumps({"policy_tier": "commercial", "admitted": []}))

    with pytest.raises(ValueError, match="research"):
        load_intake(intake, required_tier="research")
import json

import pytest

