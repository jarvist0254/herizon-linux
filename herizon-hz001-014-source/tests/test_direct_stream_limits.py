import asyncio
import pytest


@pytest.mark.parametrize("ending", ["length", "empty", "error"])
def test_direct_incomplete_output_never_completes_or_journals(monkeypatch, tmp_path, ending):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from farm import client
    from li import cli
    registry = GenerationRegistry()
    monkeypatch.setattr(gateway, "GENERATIONS", registry)
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    saved = []
    monkeypatch.setattr(cli, "record_turn", lambda *args: saved.append(args))
    async def stream(self, *args, **kwargs):
        if ending == "error":
            yield {"error": "runtime out of memory"}
        else:
            yield {"message": {"content": "partial" if ending == "length" else ""}, "done": True,
                   "done_reason": "length" if ending == "length" else "stop"}
    monkeypatch.setattr(client.LocalClient, "chat_stream", stream)
    async def scenario():
        job = registry.start()
        events = [event async for event in gateway._direct_generation_deltas(job, model="ollama:fake", tag="fake",
            direct_messages=[], conversation_store=type("Store", (), {"close": lambda self: None})(),
            conversation_id="c", conversation_user_content="hello", retrieval_sources=[],
            attachment_store=None, attachment_ids=[], attachment_reservation=None)]
        assert registry.state(job) == "failed"
        assert not saved
        assert any(kind == "error" for kind, data in events)
    asyncio.run(scenario())


def test_direct_stream_reports_runtime_timings_and_explicit_output_budget(monkeypatch, tmp_path):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from farm import client
    registry = GenerationRegistry()
    monkeypatch.setattr(gateway, "GENERATIONS", registry)
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    async def stream(self, messages, **options):
        assert options["max_tokens"] == 2048 and options["think"] is False
        yield {"message": {"content": "hello"}, "done": True, "eval_count": 20,
               "eval_duration": 2_000_000_000, "load_duration": 100_000_000,
               "context_budget": {"requested_context": 8192, "effective_context": 8192}}
    monkeypatch.setattr(client.LocalClient, "chat_stream", stream)
    async def scenario():
        job = registry.start()
        async for _ in gateway._direct_generation_deltas(job, model="ollama:fake", tag="fake", direct_messages=[],
                conversation_store=None, conversation_id=None, conversation_user_content=None, retrieval_sources=[],
                attachment_store=None, attachment_ids=[], attachment_reservation=None): pass
        assert registry.state(job) == "completed"
        timing = registry.events(job)[-1]["data"]
        assert timing["loading_ms"] == 100 and timing["tokens_per_second"] == 10
        assert timing["first_token_ms"] >= 0
        assert timing["context_budget"]["effective_context"] == 8192
    asyncio.run(scenario())


@pytest.mark.parametrize("context,content,expected", [(4096, "hello", "completed"), (4096, "x" * 4000, "failed")], ids=["small-window", "overflow"])
def test_direct_request_uses_shared_budget_before_inference(monkeypatch, tmp_path, context, content, expected):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from farm import client
    registry = GenerationRegistry()
    monkeypatch.setattr(gateway, "GENERATIONS", registry)
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    calls = []
    async def stream(self, messages, **options):
        calls.append(options)
        yield {"message": {"content": "answer"}, "done": True, "done_reason": "stop"}
    monkeypatch.setattr(client.LocalClient, "chat_stream", stream)
    async def scenario():
        job = registry.start()
        events = [event async for event in gateway._direct_generation_deltas(job,
            model="ollama:fake", tag="fake", num_ctx=context,
            direct_messages=[{"role": "user", "content": content}],
            conversation_store=None, conversation_id=None, conversation_user_content=None,
            retrieval_sources=[], attachment_store=None, attachment_ids=[], attachment_reservation=None)]
        assert registry.state(job) == expected
        if expected == "failed":
            assert not calls
            assert any(kind == "error" and "context budget" in data for kind, data in events)
        else:
            assert calls[0]["max_tokens"] == 1024
            budgets = [event["data"]["context_budget"] for event in registry.events(job)
                       if "context_budget" in event["data"]]
            assert budgets[0]["requested_context"] == context
            assert budgets[0]["input_used"] == len(content) + 32
    asyncio.run(scenario())


def test_nonstream_direct_context_and_output_reach_runtime(monkeypatch, tmp_path):
    from server import gateway
    from farm import client
    from types import SimpleNamespace
    captured = {}
    class Client:
        def __init__(self, tag, **options): captured.update(options)
        async def chat(self, messages, **options):
            captured.update(options)
            return {"content": "answer"}, {"input_tokens": 2, "output_tokens": 1}
    async def body():
        return {"model": "ollama:fake", "options": {"num_ctx": 4096},
                "messages": [{"role": "user", "content": "hello"}]}
    monkeypatch.setattr(client, "LocalClient", Client)
    monkeypatch.setattr(gateway, "_resolve", lambda model: ("direct::fake", {"vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    response = asyncio.run(gateway.chat_completions(SimpleNamespace(json=body)))
    assert response.status_code == 200
    assert captured["num_ctx"] == 4096
    assert captured["max_tokens"] == 1024
    assert captured["think"] is False
