import asyncio
import json
import sys
from types import SimpleNamespace
from pathlib import Path

from li.chat_service import ChatTurnService
from li.conversations import ConversationStore


def test_source_relative_paths_reject_absolute_and_traversal_on_every_host():
    from li.chat_service import _safe_relative
    for path in ("/private/file", "\\private\\file", "../file", "..\\file", "C:\\private\\file", "//server/share/file"):
        assert _safe_relative(path) is None
    assert _safe_relative("src/module.py") == "src/module.py"


def test_verified_sources_only_report_context_actually_selected(tmp_path, monkeypatch):
    import li.verified_context
    store = ConversationStore(tmp_path / "sources.sqlite3")
    conversation = store.create("bounded sources")
    store.append_message(conversation.id, "assistant", "history " * 70, "model")
    source = lambda key: {"id": key, "label": key + ".md", "kind": "retrieval"}
    monkeypatch.setattr(li.verified_context, "verified_context", lambda *_: {
        "contexts": [("included", "evidence " * 10), ("omitted", "overflow " * 100)],
        "sources": [source("included"), source("omitted")], "status": "CONFIRMED"})
    captured = []
    async def stream(messages, *_):
        captured.extend(messages)
        yield {"type": "delta", "content": "answer"}
        yield {"type": "done"}
    service = ChatTurnService(store, stream_factory=stream, model_selector=lambda model: (model, None))
    async def collect():
        return [event async for event in service.start(conversation.id, "query", "model", 128, tmp_path, True)]
    events = asyncio.run(collect())
    receipt = next(event.data for event in events if event.kind == "sources")
    assert receipt["sources"] == [source("included")]
    assert receipt["omitted_count"] == 1
    assert any("omitted" in str(event.data.get("note", "")).lower() for event in events)
    assert not any("overflow" in item["content"] for item in captured)


def test_verified_sources_all_omitted_are_not_confirmed(tmp_path, monkeypatch):
    import li.verified_context
    store = ConversationStore(tmp_path / "omitted.sqlite3")
    conversation = store.create("full context")
    monkeypatch.setattr(li.verified_context, "verified_context", lambda *_: {
        "contexts": [("large", "overflow " * 100)],
        "sources": [{"id": "large", "label": "large.md", "kind": "retrieval"}], "status": "CONFIRMED"})
    async def stream(*_):
        yield {"type": "delta", "content": "answer"}
        yield {"type": "done"}
    service = ChatTurnService(store, stream_factory=stream, model_selector=lambda model: (model, None))
    async def collect():
        return [event async for event in service.start(conversation.id, "query", "model", 128, tmp_path, True)]
    receipt = next(event.data for event in asyncio.run(collect()) if event.kind == "sources")
    assert receipt["sources"] == []
    assert receipt["status"] == "NOT_CHECKED"
    assert receipt["omitted_count"] == 1


def test_streams_ordered_events_with_bounded_history_and_completed_persistence(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("terminal chat")
    store.append_message(conversation.id, "user", "earlier question", None)
    store.append_message(conversation.id, "assistant", "earlier answer", "old-model")
    captured = {}

    async def stream(messages, model, num_ctx):
        captured.update(messages=messages, model=model, num_ctx=num_ctx)
        yield {"type": "delta", "content": "Hello "}
        yield {"type": "delta", "content": "locally"}
        yield {"type": "usage", "total_tokens": 7}
        yield {"type": "done"}

    service = ChatTurnService(store, stream_factory=stream,
                              model_selector=lambda _model: ("resident-model", "substituted safely"))

    async def collect():
        return [event async for event in service.start(
            conversation.id, "hi", "requested-model", 128, Path("."), False
        )]

    events = asyncio.run(collect())
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert [event.kind for event in events] == ["status", "status", "delta", "delta", "usage", "done"]
    assert all(event.actual_model == "resident-model" for event in events)
    assert captured["messages"][-1] == {"role": "user", "content": "hi"}
    assert captured["messages"][0]["content"] == "earlier question"
    assert [(message.role, message.content) for message in store.messages(conversation.id)][-2:] == [
        ("user", "hi"), ("assistant", "Hello locally")
    ]


def test_output_limit_is_not_saved_as_a_complete_answer(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("long answer")
    async def limited(*_args):
        yield {"type": "delta", "content": "Ada Lovelace was born in"}
        yield {"type": "done", "finish_reason": "length"}
    service = ChatTurnService(store, stream_factory=limited, model_selector=lambda model: (model, None))
    async def collect():
        return [event async for event in service.start(conversation.id, "essay", "model", 16384, Path("."), False)]
    events = asyncio.run(collect())
    assert events[-1].kind == "error"
    assert "output limit" in events[-1].data["message"]
    assert store.messages(conversation.id) == []


def test_cancel_and_failure_do_not_persist_fake_completed_answers(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("cancel")

    async def cancellable(_messages, _model, _num_ctx):
        yield {"type": "delta", "content": "partial"}
        yield {"type": "delta", "content": " ignored"}
        yield {"type": "done"}

    service = ChatTurnService(store, stream_factory=cancellable,
                              model_selector=lambda model: (model, None))

    async def cancel_after_delta():
        seen = []
        async for event in service.start(conversation.id, "cancel me", "model", 128, Path("."), False):
            seen.append(event)
            if event.kind == "delta":
                await service.cancel()
        return seen

    events = asyncio.run(cancel_after_delta())
    assert events[-1].kind == "cancelled"
    assert store.messages(conversation.id) == []

    async def failing(_messages, _model, _num_ctx):
        raise RuntimeError("offline")
        yield  # pragma: no cover

    failed = ChatTurnService(store, stream_factory=failing,
                             model_selector=lambda model: (model, None))

    async def collect_failure():
        return [event async for event in failed.start(
            conversation.id, "will fail", "model", 128, Path("."), False
        )]

    failure_events = asyncio.run(collect_failure())
    assert failure_events[-1].kind == "error"
    assert store.messages(conversation.id) == []


def test_cancel_interrupts_a_stream_stalled_between_tokens(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("stalled")
    first_delta = asyncio.Event()

    async def stalled(_messages, _model, _num_ctx):
        yield {"type": "delta", "content": "partial"}
        first_delta.set()
        await asyncio.Event().wait()

    service = ChatTurnService(store, stream_factory=stalled,
                              model_selector=lambda model: (model, None))

    async def exercise():
        events = []

        async def collect():
            async for event in service.start(conversation.id, "stop", "model", 128, Path("."), False):
                events.append(event)

        task = asyncio.create_task(collect())
        while not any(event.kind == "delta" for event in events):
            await asyncio.sleep(0)
        await service.cancel()
        await asyncio.wait_for(task, timeout=1)
        return events

    events = asyncio.run(exercise())
    assert events[-1].kind == "cancelled"
    assert store.messages(conversation.id) == []


@__import__("pytest").mark.parametrize("selected", ["farm/arm:arm25", "ollama:hf.co/owner/model:Q4_K_M"])
def test_default_stream_routes_winning_recipe_through_gateway(monkeypatch, tmp_path: Path, selected):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("recipe")
    store.append_message(conversation.id, "user", "previous question", None)
    store.append_message(conversation.id, "assistant", "previous answer", "prior")
    service = ChatTurnService(store, model_selector=lambda model: (model, None))
    called = {}

    async def gateway(messages, model, num_ctx, root):
        assert messages == [{"role": "user", "content": "solve it"}]
        called.update(messages=messages, model=model, num_ctx=num_ctx, root=root)
        yield {"type": "delta", "content": "recipe answer"}
        from li.cli import record_turn
        record_turn(store, conversation.id, "solve it", "recipe answer", model)
        yield {"type": "done"}

    async def direct(*_args):
        raise AssertionError("recipe selection must not call Ollama directly")
        yield

    monkeypatch.setattr(service, "_gateway_stream", gateway)
    monkeypatch.setattr(service, "_ollama_stream", direct)

    async def collect():
        return [event async for event in service.start(
            conversation.id, "solve it", selected, 4096, tmp_path, False
        )]

    events = asyncio.run(collect())
    assert events[-1].kind == "done"
    assert called["model"] == selected
    assert called["root"] == tmp_path
    assert store.messages(conversation.id)[-1].content == "recipe answer"
    assert len(store.messages(conversation.id)) == 4


def test_structured_gateway_provenance_metadata_and_one_fallback_are_visible_and_durable(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("provenance")

    async def stream(_messages, _model, _num_ctx):
        yield {"type": "route", "route": "farm/primary", "display_name": "Friendly Primary"}
        yield {"type": "route_change", "from": "farm/primary", "to": "farm/fast", "failure_kind": "timeout"}
        yield {"type": "route_change", "from": "farm/fast", "to": "farm/other", "failure_kind": "timeout"}
        yield {"type": "metadata", "usage": {"total_tokens": 7}, "farm": {
            "route": {"selected_route": "farm/fast", "selected_name": "Friendly Fast"},
            "retrieval_sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}],
            "touched": ["src/safe.py"], "checkpoint": "checkpoint-1", "diff": None, "tdr": "pass",
            "conversation_id": conversation.id,
        }}
        yield {"type": "delta", "content": "answer"}
        yield {"type": "done"}

    service = ChatTurnService(store, stream_factory=stream, model_selector=lambda model: (model, None))
    events = asyncio.run(_collect(service, conversation.id, "question", "farm/auto", tmp_path))
    kinds = [event.kind for event in events]
    assert kinds.count("route_change") == 1
    assert any(event.kind == "provenance" and event.data["display_name"] == "Friendly Fast" for event in events)
    receipt = next(event.data for event in events if event.kind == "metadata")
    assert receipt["usage"] == {"total_tokens": 7}
    assert receipt["sources"] == [{"label": "guide.md", "kind": "retrieval", "id": "r1"}]
    assert receipt["touched"] == ["src/safe.py"] and receipt["checkpoint"] == "checkpoint-1"
    assert store.messages(conversation.id)[-1].model == "farm/fast"


def test_malformed_or_secret_stream_metadata_is_redacted_and_partial_turns_are_not_committed(tmp_path: Path):
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("safe metadata")

    async def malformed(_messages, _model, _num_ctx):
        yield {"type": "metadata", "usage": "bad", "farm": {"checkpoint": "token=secret", "touched": ["/private/file"],
                                                                  "retrieval_sources": [{"label": ".env", "id": "secret"}]}}
        yield {"type": "delta", "content": "partial"}
        raise RuntimeError("token=must-not-render")

    service = ChatTurnService(store, stream_factory=malformed, model_selector=lambda model: (model, None))
    events = asyncio.run(_collect(service, conversation.id, "question", "farm/auto", tmp_path))
    assert all("secret" not in repr(event.data).lower() for event in events)
    assert not any(event.kind == "metadata" for event in events)
    assert events[-1].kind == "error"
    assert "must-not-render" not in events[-1].data["message"]
    assert "[redacted]" in events[-1].data["message"]
    assert store.messages(conversation.id) == []


async def _collect(service, conversation_id, text, model, root):
    return [event async for event in service.start(conversation_id, text, model, 128, root, False)]


def test_gateway_sse_parser_preserves_only_structured_route_and_metadata_frames(monkeypatch, tmp_path: Path):
    service = ChatTurnService(ConversationStore(tmp_path / "c.sqlite3"))
    service._terminal_conversation_id = "conversation-fixture"
    service._terminal_retrieval = True
    captured = {}
    lines = [
        "event: route", "data: {\"selected_route\": \"farm/primary\", \"selected_name\": \"Friendly Primary\"}", "",
        "event: route_change", "data: {\"from\": \"farm/primary\", \"to\": \"farm/fast\", \"failure_kind\": \"timeout\"}", "",
        "event: farm_metadata", "data: {\"usage\": {\"total_tokens\": 2}, \"farm\": {\"checkpoint\": null, \"touched\": []}}", "",
        "data: {\"choices\": [{\"delta\": {\"content\": \"answer\"}, \"finish_reason\": null}]}",
        "data: {\"choices\": [{\"delta\": {}, \"finish_reason\": \"stop\"}]}",
    ]
    class Response:
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): return False
        def raise_for_status(self): pass
        async def aiter_lines(self):
            for line in lines: yield line
    class Client:
        def __init__(self, **_kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): return False
        def stream(self, method, url, **kwargs):
            captured.update(method=method, url=url, **kwargs); return Response()
    monkeypatch.setitem(sys.modules, "httpx", SimpleNamespace(Timeout=lambda **_kwargs: object(), AsyncClient=Client))
    monkeypatch.setattr("li.power.gateway_authorization_header", lambda: {"Authorization": "Bearer hidden"})
    events = asyncio.run(_drain(service._gateway_stream([], "farm/auto", 128, tmp_path)))
    assert [item["type"] for item in events] == ["route", "route_change", "metadata", "delta", "done"]
    assert captured["json"]["model"] == "farm/auto" and "hidden" not in repr(events)
    assert captured["json"]["conversation_id"] == "conversation-fixture"
    assert captured["json"]["qrag_retrieval"] is True
    assert captured["json"]["metadata"]["workspace"] == str(tmp_path)


@__import__("pytest").mark.parametrize("ack_state", ["cancelled", "running"])
def test_terminal_cancellation_waits_for_explicit_gateway_job_ack(monkeypatch, tmp_path, ack_state):
    from li import power
    posted, acknowledged = asyncio.Event(), asyncio.Event()
    calls, closed = [], []
    class Response:
        headers = {"x-generation-id": "11111111-2222-3333-4444-555555555555"}
        async def __aenter__(self): return self
        async def __aexit__(self, *_): closed.append(True); return False
        def raise_for_status(self): pass
        def json(self): return {"state": ack_state}
        async def aiter_lines(self):
            yield 'data: {"choices": [{"delta": {"content": "partial"}}]}'
            await asyncio.Event().wait()
    class Client:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
        def stream(self, *_args, **_kwargs): return Response()
        async def post(self, url, **kwargs):
            calls.append((url, kwargs)); posted.set()
            await acknowledged.wait()
            return Response()
    monkeypatch.setitem(sys.modules, "httpx", SimpleNamespace(Timeout=lambda **_: object(), AsyncClient=Client))
    monkeypatch.setattr(power, "gateway_authorization_header", lambda: {"Authorization": "Bearer private-fixture"})
    store = ConversationStore(tmp_path / "cancel-ack.sqlite3")
    conversation = store.create("cancel ack")
    service = ChatTurnService(store, model_selector=lambda model: (model, None))
    async def exercise():
        events = []
        async def collect():
            async for event in service.start(conversation.id, "query", "farm/auto", 128, tmp_path, False):
                events.append(event)
        consumer = asyncio.create_task(collect())
        while not any(event.kind == "delta" for event in events): await asyncio.sleep(0)
        cancel = asyncio.create_task(service.cancel())
        await asyncio.sleep(.02)
        assert posted.is_set(), "Cancellation only disconnected SSE; no backend cancel request"
        assert not any(event.kind == "cancelled" for event in events)
        acknowledged.set()
        await cancel
        await consumer
        assert events[-1].kind == ("cancelled" if ack_state == "cancelled" else "error")
        assert closed, "Gateway streaming response must close even when cancellation acknowledgement fails"
    asyncio.run(exercise())
    assert calls[0][0].endswith('/v1/generations/11111111-2222-3333-4444-555555555555/cancel')
    assert calls[0][1]["headers"]["Authorization"] == "Bearer private-fixture"
    assert not store.messages(conversation.id)


def test_ollama_prefix_is_stripped_only_for_ollama_request_body(monkeypatch, tmp_path: Path):
    service = ChatTurnService(ConversationStore(tmp_path / "c.sqlite3"))
    captured = {}
    class Response:
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): return False
        def raise_for_status(self): pass
        async def aiter_lines(self): yield json.dumps({"message": {"content": "ok"}, "done": True, "prompt_eval_count": 1, "eval_count": 1})
    class Client:
        def __init__(self, **_kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): return False
        def stream(self, _method, _url, **kwargs): captured.update(kwargs); return Response()
    monkeypatch.setitem(sys.modules, "httpx", SimpleNamespace(Timeout=lambda **_kwargs: object(), AsyncClient=Client))
    monkeypatch.setattr("li.power.host", lambda: "127.0.0.1")
    events = asyncio.run(_drain(service._ollama_stream([], "ollama:qwen:tag", 128)))
    assert captured["json"]["model"] == "qwen:tag"
    assert [item["type"] for item in events] == ["delta", "usage", "done"]
    asyncio.run(_drain(service._ollama_stream([], "ollama:qwen:tag", 16384)))
    assert captured["json"]["options"]["num_predict"] >= 4096


async def _drain(iterator):
    return [item async for item in iterator]


def test_standalone_sources_dedupe_metadata_and_reject_unsafe_values(tmp_path: Path):
    store = ConversationStore(tmp_path / "c.sqlite3"); conversation = store.create("sources")
    async def stream(_m, _model, _ctx):
        yield {"type": "sources", "sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}]}
        yield {"type": "metadata", "usage": {}, "farm": {"retrieval_sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}]}}
        yield {"type": "sources", "sources": [{"label": ".env", "kind": "retrieval", "id": "token=secret"}, {"label": "/root/a", "kind": "retrieval", "id": "r2"}]}
        yield {"type": "delta", "content": "ok"}; yield {"type": "done"}
    events = asyncio.run(_collect(ChatTurnService(store, stream_factory=stream, model_selector=lambda m: (m, None)), conversation.id, "q", "farm/auto", tmp_path))
    sources = [event.data for event in events if event.kind == "sources"]
    assert sources == [{"sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}], "status": "CONFIRMED"}, {"sources": [], "status": "NOT_CHECKED"}]
    assert next(event.data for event in events if event.kind == "metadata")["sources"] == []
    assert "secret" not in repr(events).lower() and "/root" not in repr(events)


def test_metadata_carries_safe_diff_project_retrieval_and_conversation_only(tmp_path: Path):
    store = ConversationStore(tmp_path / "c.sqlite3"); conversation = store.create("metadata")
    async def stream(_m, _model, _ctx):
        yield {"type": "metadata", "usage": {}, "farm": {"diff": {"status": "changed", "files": ["src/a.py"], "added": 2, "removed": 1}, "project": {"id": "project-1", "name": "Friendly Project"}, "retrieval": {"status": "CONFIRMED", "source_count": 1}, "conversation_id": conversation.id}}
        yield {"type": "delta", "content": "ok"}; yield {"type": "done"}
    events = asyncio.run(_collect(ChatTurnService(store, stream_factory=stream, model_selector=lambda m: (m, None)), conversation.id, "q", "farm/auto", tmp_path))
    receipt = next(event.data for event in events if event.kind == "metadata")
    assert receipt["diff"] == {"status": "changed", "files": ["src/a.py"], "added": 2, "removed": 1}
    assert receipt["project"] == {"id": "project-1", "name": "Friendly Project"}
    assert receipt["retrieval"] == {"status": "CONFIRMED", "source_count": 1}
    assert receipt["conversation_id"] == conversation.id


def test_stream_sources_are_globally_capped_across_frames(tmp_path: Path):
    store = ConversationStore(tmp_path / "c.sqlite3"); conversation = store.create("cap")
    rows = [{"label": f"file{i}.md", "kind": "retrieval", "id": f"r{i}"} for i in range(66)]
    async def stream(_m, _model, _ctx):
        yield {"type": "sources", "sources": rows[:40]}
        yield {"type": "metadata", "usage": {}, "farm": {"retrieval_sources": rows[40:]}}
        yield {"type": "delta", "content": "ok"}; yield {"type": "done"}
    events = asyncio.run(_collect(ChatTurnService(store, stream_factory=stream, model_selector=lambda m: (m, None)), conversation.id, "q", "farm/auto", tmp_path))
    retained = [item for event in events if event.kind in {"sources", "metadata"} for item in event.data.get("sources", [])]
    assert len(retained) == 64 and len({item["id"] for item in retained}) == 64
