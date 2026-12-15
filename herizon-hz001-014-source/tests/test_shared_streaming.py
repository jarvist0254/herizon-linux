import asyncio
import json
from types import SimpleNamespace


def install(monkeypatch, tmp_path):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    monkeypatch.setattr(gateway, "GENERATIONS", GenerationRegistry())
    monkeypatch.setattr(gateway, "RUNTIME_STATE_PATH", tmp_path / "active_model_set.json")
    monkeypatch.setattr(gateway, "_resolve", lambda _: ("fake", {}))
    monkeypatch.setattr(gateway, "_resolve_recipe_for_request", lambda *args: SimpleNamespace(
        slots={"worker": "fake"}, _require_fit=lambda: {}, residency="single"))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(gateway, "_workspace_root", lambda _: tmp_path)
    monkeypatch.setattr(gateway, "_audit", lambda **kw: None)
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    monkeypatch.setattr(gateway, "_persistent_direct_messages", lambda body, messages, *args, **kwargs: (messages, None, None, None, []))
    return gateway


def test_partial_auto_answer_cannot_be_concatenated_with_fallback(monkeypatch, tmp_path):
    from server.generation_jobs import run_with_one_auto_fallback
    from server import conversation_recipe
    gateway = install(monkeypatch, tmp_path)
    class Decision:
        selected_route, reason = "farm/fake", "test"
        def public_metadata(self): return {"selected_route": self.selected_route}
    decision, attempts = Decision(), []
    monkeypatch.setattr(gateway, "_smart_route_for_request", lambda *args: decision)
    monkeypatch.setattr(gateway, "_smart_router_inputs", lambda: ((), {}, {}))
    async def route(received, choices, facts, policy, execute, emit):
        result = await run_with_one_auto_fallback(requested_model="farm/auto", initial_route="farm/fake",
            fallback_for_failure=lambda kind: "farm/fake", execute=execute, emit=emit)
        return result.value, decision
    monkeypatch.setattr(gateway, "_execute_auto_with_fallback", route)
    async def run(recipe, messages, emit=None, **kwargs):
        attempts.append(1)
        emit("delta", {"content": "failed prefix"})
        raise TimeoutError("fixture mid-answer timeout")
    monkeypatch.setattr(conversation_recipe, "run_conversation", run)
    async def scenario():
        response = await gateway.create_generation(gateway._GenerationRequest({"model": "farm/auto", "chat_only": True,
            "messages": [{"role": "user", "content": "hello"}]}))
        job = json.loads(response.body)["id"]
        await gateway.GENERATIONS.task(job)
        assert len(attempts) == 1
        assert gateway.GENERATIONS.state(job) == "failed"
        assert not any(e["type"] == "route_change" for e in gateway.GENERATIONS.events(job))
    asyncio.run(scenario())


def test_queued_direct_cancellation_releases_unstarted_resources(monkeypatch, tmp_path):
    from server.runtime_lease import runtime_lease
    gateway = install(monkeypatch, tmp_path)
    monkeypatch.setattr(gateway, "_resolve", lambda _: ("direct::fake", {}))
    releases, closes = [], []
    attachments = SimpleNamespace(reserve_for_turn=lambda *args: ("reservation", [], []),
                                  release_reservation=lambda value: releases.append(value))
    store = SimpleNamespace(close=lambda: closes.append(True))
    monkeypatch.setattr(gateway, "_attachment_store", lambda: attachments)
    async def persistent(body, messages, contexts=None, **kwargs): return messages, store, "conversation", "hello", []
    monkeypatch.setattr(gateway, "_persistent_chat_messages", persistent)
    async def scenario():
        async with runtime_lease(gateway.RUNTIME_STATE_PATH):
            response = await gateway.create_generation(gateway._GenerationRequest({"model": "ollama:fake", "chat_only": True,
                "conversation_id": "conversation", "attachment_ids": ["attachment"],
                "messages": [{"role": "user", "content": "hello"}]}))
            job = json.loads(response.body)["id"]
            await asyncio.sleep(.02)
            await gateway.GENERATIONS.cancel(job)
            assert releases == ["reservation"]
            assert closes == [True]
    asyncio.run(scenario())


def test_gateway_stream_returns_before_runtime_finishes_and_disconnect_closes(monkeypatch, tmp_path):
    from farm import client
    gateway = install(monkeypatch, tmp_path)
    async def scenario():
        closed = asyncio.Event()
        class Client:
            def __init__(self, *args, **kw): self.tag, self.extra_options = "fake", {}
            async def chat_stream(self, *args, **kw):
                try:
                    yield {"message": {"content": "first"}}
                    await asyncio.Event().wait()
                finally: closed.set()
        monkeypatch.setattr(client, "LocalClient", Client)
        response = await asyncio.wait_for(gateway.chat_completions(gateway._GenerationRequest({
            "model": "farm/fake", "chat_only": True, "stream": True,
            "messages": [{"role": "user", "content": "hello"}]})), .5)
        stream = response.body_iterator
        async def first_delta():
            async for frame in stream:
                if '"content": "first"' in frame: return
        await asyncio.wait_for(first_delta(), .5)
        assert not closed.is_set()
        await stream.aclose()
        assert closed.is_set()
        assert gateway.GENERATIONS.state(response.headers["x-generation-id"]) == "cancelled"
    asyncio.run(scenario())


def test_asgi_disconnect_cancellation_scope_does_not_interrupt_owned_cleanup(monkeypatch, tmp_path):
    import anyio
    from farm import client
    gateway = install(monkeypatch, tmp_path)
    async def scenario():
        closed = asyncio.Event()
        class Client:
            def __init__(self, *args, **kw): self.tag, self.extra_options = "fake", {}
            async def chat_stream(self, *args, **kw):
                try:
                    yield {"message": {"content": "first"}}
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(.02)
                    closed.set()
        monkeypatch.setattr(client, "LocalClient", Client)
        response = await gateway.chat_completions(gateway._GenerationRequest({
            "model": "farm/fake", "chat_only": True, "stream": True,
            "messages": [{"role": "user", "content": "hello"}]}))
        stream = response.body_iterator
        async for frame in stream:
            if '"content": "first"' in frame: break
        with anyio.CancelScope() as scope:
            scope.cancel()
            await stream.aclose()
        assert closed.is_set(), "ASGI cancellation interrupted model cleanup"
    asyncio.run(scenario())


def test_desktop_job_emits_incremental_delta_once_and_timings(monkeypatch, tmp_path):
    from farm import client
    gateway = install(monkeypatch, tmp_path)
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        class Client:
            def __init__(self, *args, **kw): self.tag, self.extra_options = "fake", {}
            async def chat_stream(self, *args, **kw):
                yield {"message": {"content": "first"}}
                entered.set()
                await release.wait()
                yield {"message": {"content": " last"}, "done": True, "eval_count": 2,
                       "eval_duration": 1_000_000_000, "load_duration": 100_000_000}
        monkeypatch.setattr(client, "LocalClient", Client)
        response = await gateway.create_generation(gateway._GenerationRequest({
            "model": "farm/fake", "chat_only": True, "messages": [{"role": "user", "content": "hello"}]}))
        job = json.loads(response.body)["id"]
        await asyncio.wait_for(entered.wait(), .5)
        assert [e["data"]["content"] for e in gateway.GENERATIONS.events(job) if e["type"] == "delta"] == ["first"]
        task = gateway.GENERATIONS.task(job)
        release.set()
        await asyncio.wait_for(task, .5)
        events = gateway.GENERATIONS.events(job)
        assert [e["data"]["content"] for e in events if e["type"] == "delta"] == ["first", " last"]
        assert events[-1]["data"]["tokens_per_second"] == 2
        assert events[-1]["data"]["loading_ms"] == 100
    asyncio.run(scenario())


def test_cancel_waits_for_owned_runner_cleanup():
    from server.generation_jobs import GenerationRegistry
    async def scenario():
        registry = GenerationRegistry()
        job = registry.start()
        started, closed = asyncio.Event(), asyncio.Event()
        async def run():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(.01)
                closed.set()
        task = asyncio.create_task(run())
        registry.bind_task(job, task)
        await started.wait()
        await registry.cancel(job)
        assert closed.is_set()
    asyncio.run(scenario())


def test_event_stream_drains_completion_added_while_consumer_was_suspended(monkeypatch, tmp_path):
    gateway = install(monkeypatch, tmp_path)
    async def scenario():
        job = gateway.GENERATIONS.start()
        response = await gateway.generation_events(job)
        stream = response.body_iterator
        first = await anext(stream)
        assert "meta" in first
        gateway.GENERATIONS.emit(job, "delta", {"content": "answer"})
        gateway.GENERATIONS.complete(job)
        remaining = "".join([frame async for frame in stream])
        assert "answer" in remaining
        assert "done" in remaining
    asyncio.run(scenario())
