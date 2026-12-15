import io
import json
from li import tui


def test_legacy_chat_keeps_long_answer_budget_and_labels_limits(monkeypatch):
    def respond(request, **kwargs):
        assert json.loads(request.data)["options"]["num_predict"] == 4096
        return io.BytesIO(json.dumps({"message": {"content": "Partial answer"},
                                     "done_reason": "length"}).encode())
    monkeypatch.setattr(tui.urllib.request, "urlopen", respond)
    assert "output limit" in tui.chat("test", "Write an essay.", num_ctx=16384)


def test_legacy_chat_and_rag_route_selected_recipe_to_gateway(monkeypatch):
    from li.rag.answer import _chat
    from li import power
    monkeypatch.setattr(power, "gateway_authorization_header", lambda: {"Authorization": "Bearer test"})
    def respond(request, **kwargs):
        assert request.full_url == "http://127.0.0.1:8077/v1/chat/completions"
        assert json.loads(request.data)["chat_only"] is True
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": "Complete answer"}, "finish_reason": "stop"}]}).encode())
    monkeypatch.setattr(tui.urllib.request, "urlopen", respond)
    assert tui.chat("farm/arm:arm25", "hello") == "Complete answer"
    assert _chat("farm/arm:arm25", "Only use supplied sources.", "question") == "Complete answer"
