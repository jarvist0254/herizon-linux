import pytest


@pytest.mark.parametrize(
    ("requested", "resident", "expected_ok"),
    [
        ("qwen38:q2", "unrelated:latest", False),
        ("qwen38:q2", "qwen38:q2-extra", False),
        ("qwen38:q2", "qwen38:q3", False),
        ("qwen38:q2", "qwen38:q2", True),
        ("qwen38", "qwen38:latest", True),
    ],
)
def test_up_requires_requested_resident_model_except_untagged_latest_alias(
        monkeypatch, requested, resident, expected_ok):
    """A resident card is not proof that the requested explicit tag loaded."""
    from li import power

    sent = []
    monkeypatch.setattr(power, "_api", lambda path, body=None, **_kwargs: sent.append((path, body)) or {})
    monkeypatch.setattr(power, "loaded", lambda *args, **kwargs: [{"name": resident}])
    monkeypatch.setattr(power, "gpu", lambda *args, **kwargs: {"used_mib": 0})
    monkeypatch.setattr(power.time, "sleep", lambda _seconds: None)

    result = power.up(requested)

    assert sent == [("/api/generate", {"model": requested, "keep_alive": "30m", "options": {"num_ctx": 8192}})]
    assert result["loaded"] == [resident]
    assert result["ok"] is expected_ok
