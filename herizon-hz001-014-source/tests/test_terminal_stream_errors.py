import asyncio


def test_terminal_surfaces_failure_reason_without_journaling(tmp_path):
    from li.chat_service import ChatTurnService
    from li.conversations import ConversationStore
    store = ConversationStore(tmp_path / "chat.sqlite3")
    conversation = store.create("error")
    async def stream(*args):
        yield {"type": "delta", "content": "partial"}
        yield {"type": "error", "message": "Model runtime exhausted memory"}
    async def scenario():
        service = ChatTurnService(store, stream_factory=stream, model_selector=lambda model: (model, None))
        events = [e async for e in service.start(conversation.id, "hello", "farm/fake", 16384, tmp_path, False)]
        assert events[-1].kind == "error"
        assert "exhausted memory" in events[-1].data["message"]
        assert store.messages(conversation.id) == []
    try: asyncio.run(scenario())
    finally: store.close()


def test_terminal_passes_stage_status_and_measured_timing(tmp_path):
    from li.chat_service import ChatTurnService
    from li.conversations import ConversationStore
    store = ConversationStore(tmp_path / "chat.sqlite3")
    conversation = store.create("timing")
    async def stream(*args):
        yield {"type": "status", "state": "loading", "stage": 2, "stages": 2}
        yield {"type": "timing", "loading_ms": 200, "first_token_ms": 900, "tokens_per_second": 8}
        yield {"type": "delta", "content": "hello"}
        yield {"type": "done"}
    async def scenario():
        service = ChatTurnService(store, stream_factory=stream, model_selector=lambda model: (model, None))
        events = [e async for e in service.start(conversation.id, "hello", "farm/fake", 16384, tmp_path, False)]
        assert any(e.kind == "status" and e.data.get("state") == "loading" for e in events)
        assert next(e for e in events if e.kind == "timing").data["tokens_per_second"] == 8
    try: asyncio.run(scenario())
    finally: store.close()
