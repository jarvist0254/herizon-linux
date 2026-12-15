import asyncio
import json
import pytest


def install_runtime(monkeypatch, *, ending="stop", effective=4096, tag="fake",
                    message=None):
    from farm import client
    calls = []
    class Response:
        status_code = 200
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def aiter_lines(self):
            yield json.dumps({"message": {"content": "answer"} if message is None else message})
            if ending != "missing":
                yield json.dumps({"done": True, "done_reason": ending, "prompt_eval_count": 10, "eval_count": 2})
    class Pool:
        def stream(self, method, url, **kwargs):
            calls.append(kwargs["json"])
            return Response()
        async def get(self, *args, **kwargs):
            return type("Reply", (), {"json": lambda self: {"models": [{"name": tag, "context_length": effective}]}})()
    monkeypatch.setattr(client, "_pool", lambda base: Pool())
    return client.LocalClient(tag, num_ctx=4096), calls


def test_qwen_chatml_turn_boundaries_apply_to_direct_and_tool_clients(monkeypatch):
    model, calls = install_runtime(monkeypatch, tag="qwen2.5-coder:fixture")
    asyncio.run(model.chat([{"role": "user", "content": "hello"}]))
    assert calls[0]["options"]["stop"] == ["<|im_end|>", "<|endoftext|>", "<|im_start|>"]
    assert calls[0]["options"]["repeat_penalty"] == 1.1


def test_native_collecting_api_reserves_output_and_rejects_overflow(monkeypatch):
    model, calls = install_runtime(monkeypatch)
    asyncio.run(model.chat([{"role": "user", "content": "hello"}]))
    assert calls[0]["options"]["num_predict"] == 1024
    with pytest.raises(ValueError, match="context budget"):
        asyncio.run(model.chat([{"role": "user", "content": "x" * 4000}]))
    assert len(calls) == 1


@pytest.mark.parametrize("ending", ["length", "missing"])
def test_native_collecting_api_never_returns_incomplete_as_success(monkeypatch, ending):
    model, _ = install_runtime(monkeypatch, ending=ending)
    with pytest.raises(RuntimeError, match="incomplete|completion"):
        asyncio.run(model.chat([{"role": "user", "content": "hello"}]))


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("message, expected", [
    ({"thinking": "private reasoning fixture"}, "before any answer"),
    ({"content": "partial answer"}, "after a partial answer"),
])
def test_output_limit_explains_observed_answer_progress_without_reasoning_leak(
        monkeypatch, streaming, message, expected):
    model, _ = install_runtime(monkeypatch, ending="length", message=message)
    async def run():
        if streaming:
            return [chunk async for chunk in model.chat_stream([{"role": "user", "content": "hello"}])]
        return await model.chat([{"role": "user", "content": "hello"}])
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(run())
    diagnostic = str(caught.value)
    assert "output limit" in diagnostic
    assert expected in diagnostic
    assert "private reasoning fixture" not in diagnostic
    assert "partial answer" not in diagnostic or expected == "after a partial answer"


@pytest.mark.parametrize("message, expected", [
    ({"thinking": "private reasoning fixture"}, "before any answer"),
    ({"content": "partial answer"}, "after a partial answer"),
])
def test_real_native_client_limit_survives_conversation_recipe(monkeypatch, message, expected):
    """Mock only native transport; exercise the real client and recipe together."""
    from types import SimpleNamespace
    from server.conversation_recipe import run_conversation
    install_runtime(monkeypatch, ending="length", message=message)
    profile = SimpleNamespace(think=True, temperature=0, seed=73, output_tokens=1024)
    recipe = SimpleNamespace(slots={"worker": "fake"}, _require_fit=lambda: {},
        residency="single", ctx_override={"__all__": 4096}, operating_profile=profile)
    events = []
    with pytest.raises(RuntimeError, match=expected) as caught:
        asyncio.run(run_conversation(recipe, [{"role": "user", "content": "Write an answer."}],
            emit=lambda kind, data: events.append((kind, data))))
    assert "Reasoning and answer text share the generation budget" in str(caught.value)
    assert "private reasoning fixture" not in str(events)
    assert not any(kind == "done" for kind, _ in events)
    if "thinking" in message:
        assert any(kind == "status" and data.get("state") == "reasoning" for kind, data in events)
        assert not any(kind == "delta" for kind, _ in events)
    else:
        assert any(kind == "delta" and data.get("content") == "partial answer" for kind, data in events)


@pytest.mark.parametrize("bad_context", [2048, None, True])
def test_native_stream_reports_observed_context_and_rejects_reduction(monkeypatch, bad_context):
    model, _ = install_runtime(monkeypatch)
    async def collect():
        return [chunk async for chunk in model.chat_stream([{"role": "user", "content": "hello"}])]
    chunks = asyncio.run(collect())
    assert chunks[-1]["context_budget"]["effective_context"] == 4096
    model, _ = install_runtime(monkeypatch, effective=bad_context)
    with pytest.raises(RuntimeError, match="context.*requested"):
        asyncio.run(collect())


@pytest.mark.parametrize("streaming", [False, True])
def test_tool_schema_cannot_bypass_native_budget(monkeypatch, streaming):
    from farm import toolproto
    model, calls = install_runtime(monkeypatch)
    monkeypatch.setattr(toolproto, "sends_tools_field", lambda key: True)
    tools = [{"type": "function", "function": {"name": "read", "description": "x" * 4000}}]
    async def run():
        if streaming:
            return [chunk async for chunk in model.chat_stream([{"role": "user", "content": "hello"}], tools=tools)]
        return await model.chat([{"role": "user", "content": "hello"}], tools=tools)
    with pytest.raises(ValueError, match="context budget"):
        asyncio.run(run())
    assert not calls


def test_pin_loads_without_a_deliberately_truncated_generation(monkeypatch):
    from farm import client
    calls = []
    class Pool:
        async def post(self, url, **kwargs):
            calls.append(kwargs["json"])
            return type("Reply", (), {"raise_for_status": lambda self: None})()
    monkeypatch.setattr(client, "_pool", lambda base: Pool())
    model = client.LocalClient("fake", num_ctx=4096)
    async def forbidden(*args, **kwargs):
        raise AssertionError("pin must not generate a partial answer")
    async def observed(): return 4096
    monkeypatch.setattr(model, "chat", forbidden)
    monkeypatch.setattr(model, "_observed_ctx", observed)
    asyncio.run(model.pin())
    assert calls == [{"model": "fake", "messages": [], "keep_alive": -1, "options": {"num_ctx": 4096}}]


def test_sequential_stream_keeps_model_long_enough_to_verify_context_then_evicts(monkeypatch):
    """Ollama evicts keep_alive=0 before /api/ps can witness the context."""
    from farm import client

    requests, unloads = [], []

    class Response:
        status_code = 200
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def aiter_lines(self):
            yield json.dumps({"message": {"content": "PONG"}})
            yield json.dumps({"done": True, "done_reason": "stop", "prompt_eval_count": 4, "eval_count": 2})

    class Pool:
        def stream(self, _method, _url, **kwargs):
            requests.append(kwargs["json"])
            return Response()
        async def get(self, *_args, **_kwargs):
            return type("Reply", (), {"json": lambda self: {
                "models": [{"name": "fake", "context_length": 32768}]
            }})()
        async def post(self, _url, **kwargs):
            unloads.append(kwargs["json"])
            return type("Reply", (), {})()

    monkeypatch.setattr(client, "_pool", lambda _base: Pool())
    model = client.LocalClient("fake", num_ctx=32768, keep_alive=0)

    async def collect():
        return [chunk async for chunk in model.chat_stream([{"role": "user", "content": "ping"}])]

    chunks = asyncio.run(collect())
    assert requests[0]["keep_alive"] == "5s"
    assert chunks[-1]["context_budget"]["effective_context"] == 32768
    assert unloads == [{"model": "fake", "messages": [], "keep_alive": 0}]


def test_sequential_collecting_chat_keeps_model_long_enough_to_verify_context_then_evicts(monkeypatch):
    """The collecting API must use the same verify-before-evict lifecycle."""
    from farm import client

    requests, unloads = [], []

    class Response:
        status_code = 200
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def aiter_lines(self):
            yield json.dumps({"message": {"role": "assistant", "content": "PONG"}})
            yield json.dumps({"done": True, "done_reason": "stop", "prompt_eval_count": 4, "eval_count": 2})

    class Pool:
        def stream(self, _method, _url, **kwargs):
            requests.append(kwargs["json"])
            return Response()
        async def get(self, *_args, **_kwargs):
            return type("Reply", (), {"json": lambda self: {
                "models": [{"name": "fake", "context_length": 32768}]
            }})()
        async def post(self, _url, **kwargs):
            unloads.append(kwargs["json"])
            return type("Reply", (), {})()

    monkeypatch.setattr(client, "_pool", lambda _base: Pool())
    model = client.LocalClient("fake", num_ctx=32768, keep_alive=0)

    message, stats = asyncio.run(model.chat([{"role": "user", "content": "ping"}]))
    assert requests[0]["keep_alive"] == "5s"
    assert message["content"] == "PONG"
    assert stats.num_ctx == 32768
    assert unloads == [{"model": "fake", "messages": [], "keep_alive": 0}]
