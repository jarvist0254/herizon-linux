"""Production terminal protocol with real ASGI/jobs/SQLite; only inference is fake."""
import asyncio


def test_terminal_gateway_owns_history_evidence_and_single_journal_commit(monkeypatch, tmp_path):
    import httpx
    from li.chat_service import ChatTurnService
    from li.conversations import ConversationStore
    from li import power, verified_context
    from farm import client
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from server.local_auth import LocalAuth
    db = tmp_path / "conversations.sqlite3"
    store = ConversationStore(db)
    conversation = store.create("shared protocol")
    store.append_message(conversation.id, "user", "old question", None)
    store.append_message(conversation.id, "assistant", "old answer", "old")
    token_path = tmp_path / "gateway.token"
    token_path.write_text("isolated-test-token")
    monkeypatch.setattr(gateway, "AUTH", LocalAuth(token_path))
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", db)
    monkeypatch.setattr(gateway, "RUNTIME_STATE_PATH", tmp_path / "active_model_set.json")
    monkeypatch.setattr(gateway, "GENERATIONS", GenerationRegistry())
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(gateway, "_resolve", lambda model: ("direct::fake", {"vision": False}))
    monkeypatch.setattr(gateway, "_workspace_root", lambda body: tmp_path)
    monkeypatch.setattr(power, "gateway_authorization_header", lambda: {"Authorization": "Bearer isolated-test-token"})
    retrieved = []
    def evidence(query, root, **options):
        retrieved.append((query, root, options))
        return {"status": "CONFIRMED", "sources": [{"id": "source-one", "label": "notes.md", "kind": "retrieval"}],
                "contexts": [("source-one", "live verified canary")]}
    monkeypatch.setattr(verified_context, "verified_context", evidence)
    prompts = []
    async def inference(self, messages, **options):
        prompts.append((messages, self.num_ctx, options))
        yield {"message": {"content": "complete answer"}}
        yield {"done": True, "done_reason": "stop", "eval_count": 2, "prompt_eval_count": 30}
    monkeypatch.setattr(client.LocalClient, "chat_stream", inference)
    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **options: original_client(
        transport=httpx.ASGITransport(app=gateway.app), **options))
    service = ChatTurnService(store, model_selector=lambda model: (model, None))
    async def run():
        return [event async for event in service.start(conversation.id, "new question", "ollama:fake", 4096, tmp_path, True)]
    try:
        events = asyncio.run(run())
        assert events[-1].kind == "done", [(event.kind, event.data) for event in events]
        assert len(store.messages(conversation.id)) == 4
        assert [message.content for message in store.messages(conversation.id)][-2:] == ["new question", "complete answer"]
        assert len(prompts) == 1
        messages, context, options = prompts[0]
        assert context == 4096 and options["max_tokens"] == 1024
        assert any("old answer" in message["content"] for message in messages)
        assert any("live verified canary" in message["content"] for message in messages)
        assert retrieved == [("new question", tmp_path, {"byte_budget": 1024})]
        assert any(event.kind == "status" and "context_budget" in event.data for event in events)
    finally:
        store.close()
