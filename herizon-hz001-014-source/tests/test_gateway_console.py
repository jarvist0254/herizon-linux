"""The local desktop console must stay wired to the real gateway contract."""
from __future__ import annotations


def test_console_page_exposes_local_inference_controls():
    """A browser user can distinguish an admitted profile from a measured-only one."""
    from server import gateway

    response = gateway.console_page()
    html = response.body.decode("utf-8")

    assert "Local Intelligence" in html
    assert "farm/auto" in html
    assert "/health" in html
    assert "/v1/models" in html
    assert "/v1/local-profiles" in html
    assert "/v1/local-models" in html
    assert "/v1/conversations" in html
    assert "/resume" in html
    assert "resumeConversation" in html
    assert "id=\"history\"" in html
    assert "/v1/model-sets" in html
    assert "/v1/local-inference/stop" in html
    assert "Emergency stop" in html
    assert "conversation_id" in html
    assert "New conversation on first message" in html
    assert "/v1/chat/completions" in html
    assert "profile.admitted" in html
    assert "option.disabled" in html
    assert "profile.route === 'farm/current:qwen38-q2-16k' && profile.admitted" in html
    assert "id=\"default-route\"" in html
    assert "pastedImage" in html
    assert "image_url" in html


def test_console_selects_a_loaded_single_model_set_for_the_next_chat():
    """Loading the Qwen winner must change the chat route, not only its VRAM residency."""
    from server import gateway

    html = gateway.console_page().body.decode("utf-8")

    assert "payload.loaded.length === 1" in html
    assert "selectedModel = `ollama:${payload.loaded[0]}`" in html


def test_console_does_not_advertise_bearer_only_discovery_as_browser_control():
    from server import gateway

    html = gateway.console_page().body.decode("utf-8")
    assert "/v1/discovery/find" not in html
