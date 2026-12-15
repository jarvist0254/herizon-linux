"""Gateway streaming contracts use a fake native Ollama iterator only."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace


class _Request:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


async def _body_text(response) -> str:
    chunks: list[bytes] = []
    async for chunk in response.body_iterator:
        chunks.append(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
    return b"".join(chunks).decode("utf-8")


def _assert_strict_openai_data_frames(text: str) -> None:
    allowed_finish_reasons = {"stop", "length", "tool_calls", "content_filter", "function_call"}
    event_name = ""
    for line in text.splitlines():
        if line.startswith("event: "):
            event_name = line[7:]
            continue
        if not line.startswith("data: "):
            continue
        payload = line[6:]
        if payload == "[DONE]":
            continue
        if event_name:
            event_name = ""
            continue
        chunk = json.loads(payload)
        assert chunk["object"] == "chat.completion.chunk"
        for choice in chunk["choices"]:
            finish_reason = choice["finish_reason"]
            assert finish_reason is None or finish_reason in allowed_finish_reasons


def test_recipe_sse_emits_one_bounded_farm_metadata_envelope_before_openai_chunks():
    from server import gateway

    frame = gateway._sse_farm_metadata_frame({
        "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        "farm": {"route": {"selected_route": "farm/fast", "selected_name": "Friendly Fast"},
                 "retrieval_sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}],
                 "checkpoint": "checkpoint-1", "touched": ["src/safe.py"], "tdr": "pass", "diff": None},
    })
    assert frame.startswith("event: farm_metadata\n") and frame.endswith("\n\n")
    assert json.loads(frame.split("data: ", 1)[1]) == {
        "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        "farm": {"route": {"selected_route": "farm/fast", "selected_name": "Friendly Fast"},
                 "retrieval_sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}],
                 "checkpoint": "checkpoint-1", "touched": ["src/safe.py"], "tdr": "pass", "diff": None,
                 "conversation_id": None, "project": None, "retrieval": None},
    }


def test_stream_project_metadata_requires_registered_associated_conversation(monkeypatch, tmp_path):
    from li.conversations import ConversationStore
    from li.projects import ProjectStore
    from server import gateway
    root = tmp_path / "project"; root.mkdir()
    projects = ProjectStore(tmp_path / "projects.sqlite3"); project = projects.add_project(root, "Friendly Project", active=True)
    conversations = ConversationStore(tmp_path / "conversations.sqlite3"); conversation = conversations.create("Chat"); conversations.associate_project(conversation.id, project.id)
    monkeypatch.setattr(gateway, "_project_store", lambda: ProjectStore(tmp_path / "projects.sqlite3"))
    monkeypatch.setattr(gateway, "_conversation_store", lambda: ConversationStore(tmp_path / "conversations.sqlite3"))
    assert gateway._stream_project_metadata(root, conversation.id, [])["conversation_id"] == conversation.id
    assert gateway._stream_project_metadata(root, "0" * 32, [])["conversation_id"] is None


def test_stream_project_metadata_skips_stale_row_before_safe_registered_project(monkeypatch, tmp_path):
    from li.projects import ProjectStore
    from server import gateway

    root = tmp_path / "registered"; root.mkdir()
    stale = tmp_path / "stale"; stale.mkdir()
    db = tmp_path / "projects.sqlite3"
    with ProjectStore(db) as store:
        store.add_project(stale, "Stale project")
        project = store.add_project(root, "Safe Project")
    stale.rmdir()
    monkeypatch.setattr(gateway, "_project_store", lambda: ProjectStore(db))

    metadata = gateway._stream_project_metadata(root, None, [])
    assert metadata["project"] == {"id": project.id, "name": "Safe Project"}
    assert str(root) not in json.dumps(metadata)


def test_direct_stream_emits_real_deltas_before_completion_and_then_journals(monkeypatch, tmp_path):
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("stream")
    observed_before_done: list[list[str]] = []

    async def fake_native_stream(_self, _messages, **_kw):
        for token in ("one ", "two ", "three"):
            yield {"message": {"role": "assistant", "content": token}, "done": False}
        observed_before_done.append([message.content for message in store.messages(conversation.id)])
        yield {"message": {"role": "assistant", "content": ""}, "done": True,
               "prompt_eval_count": 4, "eval_count": 3,
               "eval_duration": 1_000_000, "prompt_eval_duration": 1_000_000}

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client.LocalClient, "chat_stream", fake_native_stream)

    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:fake", "conversation_id": conversation.id, "stream": True,
        "messages": [{"role": "user", "content": "count"}],
    })))
    text = asyncio.run(_body_text(response))

    payloads = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]
    deltas = [item for item in payloads if item["choices"][0]["delta"].get("content")]
    assert [item["choices"][0]["delta"]["content"] for item in deltas] == ["one ", "two ", "three"]
    assert observed_before_done == [[]]
    assert [message.content for message in store.messages(conversation.id)] == ["count", "one two three"]

    job_events = gateway.GENERATIONS.events(response.headers["x-generation-id"])
    assert [event["seq"] for event in job_events] == sorted(event["seq"] for event in job_events)
    assert [event["type"] for event in job_events][-1] == "done"


def test_direct_stream_uses_text_attachment_as_labeled_context_but_journals_raw_turn(monkeypatch, tmp_path):
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server.attachments import AttachmentStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("text attachment")
    attachments = AttachmentStore(tmp_path / "attachments", store)
    note = attachments.create_draft(conversation.id, name="evidence.md", mime_type="text/markdown",
                                    data=b"bounded local evidence")
    observed: list[list[dict]] = []

    async def fake_native_stream(_self, messages, **_kw):
        observed.append(messages)
        yield {"message": {"role": "assistant", "content": "used it"}, "done": True,
               "prompt_eval_count": 4, "eval_count": 2}

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client.LocalClient, "chat_stream", fake_native_stream)

    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:fake", "conversation_id": conversation.id, "stream": True,
        "messages": [{"role": "user", "content": "use my note"}], "attachment_ids": [note.id],
    })))
    asyncio.run(_body_text(response))

    assert observed and "[Attached file: evidence.md]" in observed[0][-1]["content"]
    assert "bounded local evidence" in observed[0][-1]["content"]
    assert [message.content for message in store.messages(conversation.id)] == ["use my note", "used it"]
    events = gateway.GENERATIONS.events(response.headers["x-generation-id"])
    sources = next(event["data"]["sources"] for event in events if event["type"] == "sources")
    assert sources == [{"label": "evidence.md", "kind": "attachment", "id": note.id}]
    assert "blobs/" not in repr(sources)


def test_direct_attachment_turn_preserves_exact_user_whitespace(monkeypatch, tmp_path):
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server.attachments import AttachmentStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("raw whitespace")
    attachments = AttachmentStore(tmp_path / "attachments", store)
    note = attachments.create_draft(conversation.id, name="evidence.md", mime_type="text/markdown", data=b"evidence")
    observed: list[list[dict]] = []

    async def fake_native_stream(_self, messages, **_kw):
        observed.append(messages)
        yield {"message": {"role": "assistant", "content": "done"}, "done": True,
               "prompt_eval_count": 1, "eval_count": 1}

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client.LocalClient, "chat_stream", fake_native_stream)

    raw = "  keep these edges  \n"
    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:fake", "conversation_id": conversation.id, "stream": True,
        "messages": [{"role": "user", "content": raw}], "attachment_ids": [note.id],
    })))
    asyncio.run(_body_text(response))

    assert observed[0][-1]["content"].startswith(raw + "\n\n[Attached file: evidence.md]")
    assert [message.content for message in store.messages(conversation.id)] == [raw, "done"]


def test_recipe_generation_refuses_attachments_before_job_or_journal(monkeypatch, tmp_path):
    import pytest
    from fastapi import HTTPException
    from li.conversations import ConversationStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("recipe refusal")
    starts: list[dict] = []
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("fake-recipe", {}))
    monkeypatch.setattr(gateway.GENERATIONS, "start", lambda metadata=None: starts.append(metadata) or "unexpected")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(gateway.create_generation(_Request({
            "model": "farm/fake", "conversation_id": conversation.id,
            "messages": [{"role": "user", "content": "do not clear"}], "attachment_ids": ["draft-id"],
        })))
    assert exc.value.status_code == 422
    assert "direct installed model" in str(exc.value.detail)
    assert starts == []
    assert store.messages(conversation.id) == []


def test_direct_metrics_failure_marks_failed_without_journaling(monkeypatch, tmp_path):
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("metric failure")

    async def fake_native_stream(_self, _messages, **_kw):
        yield {"message": {"role": "assistant", "content": "answer"}, "done": True,
               "prompt_eval_count": 1, "eval_count": 1}

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "METRICS", tmp_path)
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client.LocalClient, "chat_stream", fake_native_stream)

    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:fake", "conversation_id": conversation.id, "stream": True,
        "messages": [{"role": "user", "content": "do not journal"}],
    })))
    asyncio.run(_body_text(response))

    assert gateway.GENERATIONS.state(response.headers["x-generation-id"]) == "failed"
    assert store.messages(conversation.id) == []


def test_cancelled_generation_closes_upstream_and_does_not_persist_partial_reply(monkeypatch, tmp_path):
    from farm import client as farm_client
    from li.conversations import ConversationStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("cancel")
    entered = asyncio.Event()
    released = asyncio.Event()
    closed: list[bool] = []

    async def fake_native_stream(_self, _messages, **_kw):
        try:
            yield {"message": {"role": "assistant", "content": "partial"}, "done": False}
            entered.set()
            await released.wait()
        finally:
            closed.append(True)

    async def scenario() -> None:
        monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
        monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
        monkeypatch.setattr(gateway, "_runner_live", lambda: None)
        monkeypatch.setattr(farm_client.LocalClient, "chat_stream", fake_native_stream)

        started = await gateway.create_generation(_Request({
            "model": "ollama:fake", "conversation_id": conversation.id,
            "messages": [{"role": "user", "content": "cancel me"}],
        }))
        job_id = json.loads(started.body)["id"]
        await entered.wait()
        cancelled = await gateway.cancel_generation(job_id)
        assert json.loads(cancelled.body)["state"] == "cancelled"
        await asyncio.sleep(0)

        assert closed == [True]
        assert store.messages(conversation.id) == []
        assert gateway.GENERATIONS.events(job_id)[-1]["type"] == "done"

    asyncio.run(scenario())


def test_direct_stream_disconnect_marks_job_cancelled_and_closes_upstream(monkeypatch):
    from farm import client as farm_client
    from server import gateway

    closed: list[bool] = []

    async def fake_native_stream(_self, _messages, **_kw):
        try:
            yield {"message": {"role": "assistant", "content": "partial"}, "done": False}
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    async def scenario() -> None:
        monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
        monkeypatch.setattr(gateway, "_runner_live", lambda: None)
        monkeypatch.setattr(farm_client.LocalClient, "chat_stream", fake_native_stream)

        response = await gateway.chat_completions(_Request({
            "model": "ollama:fake", "stream": True,
            "messages": [{"role": "user", "content": "disconnect"}],
        }))
        job_id = response.headers["x-generation-id"]
        await response.body_iterator.__anext__()
        await response.body_iterator.aclose()

        assert gateway.GENERATIONS.state(job_id) == "cancelled"
        assert closed == [True]

    asyncio.run(scenario())


def test_immediate_generation_cancel_does_not_start_the_upstream(monkeypatch):
    from farm import client as farm_client
    from server import gateway

    calls: list[str] = []

    async def fake_native_stream(_self, _messages, **_kw):
        calls.append("started")
        yield {"message": {"role": "assistant", "content": "unexpected"}, "done": True}

    async def scenario() -> None:
        monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
        monkeypatch.setattr(gateway, "_runner_live", lambda: None)
        monkeypatch.setattr(farm_client.LocalClient, "chat_stream", fake_native_stream)

        started = await gateway.create_generation(_Request({
            "model": "ollama:fake", "messages": [{"role": "user", "content": "cancel now"}],
        }))
        job_id = json.loads(started.body)["id"]
        await gateway.cancel_generation(job_id)
        await asyncio.sleep(0)

        assert calls == []
        assert gateway.GENERATIONS.state(job_id) == "cancelled"

    asyncio.run(scenario())


def test_recipe_stream_marks_its_single_final_delta_as_buffered(monkeypatch, tmp_path):
    """Recipes must not disguise a completed multi-agent answer as token streaming."""
    from farm.bench import runner
    from farm import sandbox
    from server import gateway

    class FakeSandbox:
        def __init__(self, *_args):
            self.touched = set()

        def checkpoint(self, _label):
            return "checkpoint"

    class Recipe:
        async def run(self, _task, _sandbox):
            return SimpleNamespace(answer="buffered answer", stats=[], models=["fake"],
                                   residency="single", telemetry={}, notes={})

    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("fake-recipe", {"routed_by": "test"}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(gateway, "_audit", lambda **_fields: None)
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    monkeypatch.setattr(runner, "resolve_recipe", lambda _arm: Recipe())
    monkeypatch.setattr(sandbox, "Sandbox", FakeSandbox)

    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "farm/fake", "stream": True,
        "messages": [{"role": "user", "content": "answer"}],
    })))
    text = asyncio.run(_body_text(response))

    assert ": buffered recipe completion" in text
    _assert_strict_openai_data_frames(text)
    chunks = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]
    content_chunks = [item for item in chunks
                      if item.get("choices") and item["choices"][0]["delta"].get("content")]
    assert [item["choices"][0]["delta"]["content"] for item in content_chunks] == ["buffered answer"]


def test_direct_stream_error_still_uses_only_openai_data_frames(monkeypatch):
    from farm import client as farm_client
    from server import gateway

    async def truncated_native_stream(_self, _messages, **_kw):
        yield {"message": {"role": "assistant", "content": "partial"}, "done": False}

    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {"vision": False}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(farm_client.LocalClient, "chat_stream", truncated_native_stream)

    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "ollama:fake", "stream": True,
        "messages": [{"role": "user", "content": "fail"}],
    })))
    _assert_strict_openai_data_frames(asyncio.run(_body_text(response)))


def test_recipe_generation_job_reports_buffering_then_one_final_delta(monkeypatch, tmp_path):
    from farm.bench import runner
    from farm import sandbox
    from server import gateway

    class FakeSandbox:
        def __init__(self, *_args):
            self.touched = set()

        def checkpoint(self, _label):
            return "checkpoint"

    class Recipe:
        async def run(self, _task, _sandbox):
            return SimpleNamespace(answer="buffered answer", stats=[], models=["fake"],
                                   residency="single", telemetry={}, notes={})

    async def scenario() -> None:
        monkeypatch.setattr(gateway, "_resolve", lambda _model: ("fake-recipe", {"routed_by": "test"}))
        monkeypatch.setattr(gateway, "_runner_live", lambda: None)
        monkeypatch.setattr(gateway, "_audit", lambda **_fields: None)
        monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
        monkeypatch.setattr(runner, "resolve_recipe", lambda _arm: Recipe())
        monkeypatch.setattr(sandbox, "Sandbox", FakeSandbox)

        created = await gateway.create_generation(_Request({
            "model": "farm/fake", "messages": [{"role": "user", "content": "answer"}],
        }))
        job_id = json.loads(created.body)["id"]
        for _ in range(20):
            if gateway.GENERATIONS.state(job_id) in {"completed", "failed"}:
                break
            await asyncio.sleep(0)

        events = gateway.GENERATIONS.events(job_id)
        assert any(event["type"] == "status" and event["data"].get("buffered") for event in events)
        assert [event["data"]["content"] for event in events if event["type"] == "delta"] == ["buffered answer"]
        assert events[-1]["type"] == "done"

    asyncio.run(scenario())


def test_direct_generation_closes_owned_store_after_success_failure_and_cancel(monkeypatch):
    from farm import client as farm_client
    from server import gateway

    class Store:
        def __init__(self): self.closed = False
        def close(self): self.closed = True

    class Attachments:
        def finalize_turn(self, *_args): assert not success_store.closed
        def release_reservation(self, *_args): return None

    async def scenario() -> None:
        async def success(_self, _messages, **_kw):
            yield {"message": {"content": "done"}, "done": True,
                   "prompt_eval_count": 1, "eval_count": 1}
        monkeypatch.setattr(farm_client.LocalClient, "chat_stream", success)
        global success_store
        success_store = Store()
        success_job = gateway.GENERATIONS.start()
        async for _kind, _payload in gateway._direct_generation_deltas(
                success_job, model="ollama:fake", tag="fake", direct_messages=[],
                conversation_store=success_store, conversation_id="conversation",
                conversation_user_content="user", retrieval_sources=[], attachment_store=Attachments(),
                attachment_ids=["attachment"], attachment_reservation="reservation"):
            pass
        assert success_store.closed

        async def broken(_self, _messages, **_kw):
            raise RuntimeError("upstream failed")
            yield  # pragma: no cover
        monkeypatch.setattr(farm_client.LocalClient, "chat_stream", broken)
        failed_store = Store()
        failed_job = gateway.GENERATIONS.start()
        async for _kind, _payload in gateway._direct_generation_deltas(
                failed_job, model="ollama:fake", tag="fake", direct_messages=[],
                conversation_store=failed_store, conversation_id="conversation",
                conversation_user_content="user", retrieval_sources=[], attachment_store=None,
                attachment_ids=[], attachment_reservation=None):
            pass
        assert failed_store.closed

        entered = asyncio.Event()
        async def pending(_self, _messages, **_kw):
            yield {"message": {"content": "partial"}, "done": False}
            entered.set()
            await asyncio.Event().wait()
        monkeypatch.setattr(farm_client.LocalClient, "chat_stream", pending)
        cancelled_store = Store()
        cancelled_job = gateway.GENERATIONS.start()
        stream = gateway._direct_generation_deltas(
            cancelled_job, model="ollama:fake", tag="fake", direct_messages=[],
            conversation_store=cancelled_store, conversation_id="conversation",
            conversation_user_content="user", retrieval_sources=[], attachment_store=None,
            attachment_ids=[], attachment_reservation=None)
        await stream.__anext__()
        await stream.aclose()
        assert cancelled_store.closed

    asyncio.run(scenario())


def test_recipe_journaling_closes_owned_store_for_sync_and_deferred_terminal_paths(monkeypatch, tmp_path):
    from farm.bench import runner
    from farm import sandbox
    from li import cli
    from server import gateway

    class Store:
        def __init__(self): self.closed = False
        def close(self): self.closed = True

    class FakeSandbox:
        def __init__(self, *_args): self.touched = set()
        def checkpoint(self, _label): return "checkpoint"

    class Recipe:
        async def run(self, _task, _sandbox):
            return SimpleNamespace(answer="answer", stats=[], models=["fake"], residency="single", telemetry={}, notes={})

    def setup(store, *, fail_journal=False):
        monkeypatch.setattr(gateway, "_persistent_direct_messages", lambda *_args: ([{"role": "user", "content": "user"}], store, "conversation", "user", []))
        monkeypatch.setattr(gateway, "_workspace_root", lambda _body: tmp_path)
        monkeypatch.setattr(gateway, "_resolve", lambda _model: ("fake-recipe", {"routed_by": "test"}))
        monkeypatch.setattr(gateway, "_runner_live", lambda: None)
        monkeypatch.setattr(gateway, "_audit", lambda **_fields: None)
        monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
        monkeypatch.setattr(runner, "resolve_recipe", lambda _arm: Recipe())
        monkeypatch.setattr(sandbox, "Sandbox", FakeSandbox)
        def record(*_args):
            assert not store.closed
            if fail_journal: raise RuntimeError("journal failed")
        monkeypatch.setattr(cli, "record_turn", record)

    async def scenario() -> None:
        sync_store = Store(); setup(sync_store)
        await gateway.chat_completions(_Request({"model": "farm/fake", "messages": [{"role": "user", "content": "user"}]}))
        assert sync_store.closed

        deferred_store = Store(); setup(deferred_store)
        created = await gateway.create_generation(_Request({"model": "farm/fake", "messages": [{"role": "user", "content": "user"}]}))
        job_id = json.loads(created.body)["id"]
        await asyncio.wait_for(asyncio.shield(gateway.GENERATIONS.task(job_id)), timeout=2)
        assert gateway.GENERATIONS.state(job_id) == "completed" and deferred_store.closed

        failed_store = Store(); setup(failed_store, fail_journal=True)
        created = await gateway.create_generation(_Request({"model": "farm/fake", "messages": [{"role": "user", "content": "user"}]}))
        job_id = json.loads(created.body)["id"]
        await asyncio.wait_for(asyncio.shield(gateway.GENERATIONS.task(job_id)), timeout=2)
        assert gateway.GENERATIONS.state(job_id) == "failed" and failed_store.closed

    asyncio.run(scenario())


def test_recipe_metrics_failure_marks_job_failed_without_journaling(monkeypatch, tmp_path):
    from farm.bench import runner
    from farm import sandbox
    from li.conversations import ConversationStore
    from server import gateway

    class FakeSandbox:
        def __init__(self, *_args):
            self.touched = set()

        def checkpoint(self, _label):
            return "checkpoint"

    class Recipe:
        async def run(self, _task, _sandbox):
            return SimpleNamespace(answer="answer", stats=[], models=["fake"],
                                   residency="single", telemetry={}, notes={})

    async def scenario() -> None:
        store = ConversationStore(tmp_path / "conversations.sqlite3")
        conversation = store.create("recipe metric failure")
        monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
        monkeypatch.setattr(gateway, "METRICS", tmp_path)
        monkeypatch.setattr(gateway, "_resolve", lambda _model: ("fake-recipe", {"routed_by": "test"}))
        monkeypatch.setattr(gateway, "_runner_live", lambda: None)
        monkeypatch.setattr(gateway, "_audit", lambda **_fields: None)
        monkeypatch.setattr(runner, "resolve_recipe", lambda _arm: Recipe())
        monkeypatch.setattr(sandbox, "Sandbox", FakeSandbox)

        created = await gateway.create_generation(_Request({
            "model": "farm/fake", "conversation_id": conversation.id,
            "messages": [{"role": "user", "content": "do not journal"}],
        }))
        job_id = json.loads(created.body)["id"]
        for _ in range(20):
            if gateway.GENERATIONS.state(job_id) in {"completed", "failed"}:
                break
            await asyncio.sleep(0)

        assert gateway.GENERATIONS.state(job_id) == "failed"
        assert store.messages(conversation.id) == []

    asyncio.run(scenario())
