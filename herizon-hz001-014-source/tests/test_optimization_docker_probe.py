"""Catch accidental exposure, mutable model mounts and unpinned GPU probes."""
import pytest


def test_probe_command_is_offline_read_only_and_pins_actual_image():
    from scripts.optimization_docker_probe import container_command
    args = container_command("li-probe-abc", r"D:\DevCache\ollama\blobs\sha256-" + "a" * 64,
        r"E:\python_gpu\local_ai_farm\results\optimization_20260905\docker_prompt.txt", 32768)
    assert args[args.index("--network") + 1] == "none"
    assert "--read-only" in args and "--rm" in args
    assert not {"-p", "--publish", "--privileged", "--detach"}.intersection(args)
    mounts = [args[i + 1] for i, value in enumerate(args) if value == "--mount"]
    assert len(mounts) == 2 and all(value.endswith(",readonly") for value in mounts)
    assert any("target=/model.gguf," in value for value in mounts)
    assert any(value.startswith("ghcr.io/ggml-org/llama.cpp@sha256:") for value in args)
    assert args[args.index("-c") + 1] == "32768"
    assert args[args.index("-ngl") + 1] == "99"


@pytest.mark.parametrize("blob", [r"D:\DevCache\ollama", r"D:\other\model.gguf",
    r"D:\DevCache\ollama\blobs\..\secret", r"D:\DevCache\ollama\blobs\sha256-" + "a" * 64 + ",rw"])
def test_probe_rejects_broad_or_escaped_model_mount(blob):
    from scripts.optimization_docker_probe import container_command
    with pytest.raises(ValueError):
        container_command("li-probe-abc", blob,
            r"E:\python_gpu\local_ai_farm\results\optimization_20260905\docker_prompt.txt", 32768)


def test_model_selection_requires_exact_installed_artifact_identity():
    from scripts.optimization_docker_probe import model_artifact
    path, digest = model_artifact("qwen3.5:4b")
    assert digest == "81fb60c7daa80fc1123380b98970b320ae233409f0f71a72ed7b9b0d62f40490"
    assert path.endswith("sha256-" + digest)
    with pytest.raises(ValueError): model_artifact("qwen2.5-coder:3b")


def test_gpu_probe_requests_allocation_diagnostics_not_only_answer_text():
    from scripts.optimization_docker_probe import container_command
    args = container_command("li-probe-abc", r"D:\DevCache\ollama\blobs\sha256-" + "a" * 64,
        r"E:\python_gpu\local_ai_farm\results\optimization_20260905\docker_prompt.txt", 32768)
    assert "--verbose" in args
