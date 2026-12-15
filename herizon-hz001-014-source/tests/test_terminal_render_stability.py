import asyncio


def test_stream_updates_only_active_block_and_does_not_force_scroll(tmp_path):
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from textual.widgets import Static
    from textual.containers import VerticalScroll
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    app = LocalIntelligenceApp("farm/current:qwen38-q2-16k", 16384, tmp_path, store=store)
    async def scenario():
        async with app.run_test(size=(100, 30)) as pilot:
            app.transcript_text = "\n\n---\n\n".join(f"Message {i}\n\n" + "line\n\n" * 10 for i in range(8))
            app._paint_transcript()
            await pilot.pause()
            blocks = list(app.query(".message-block"))
            assert len(blocks) == 8
            first = blocks[0]
            scroller = app.query_one("#transcript-scroll", VerticalScroll)
            scroller.scroll_home(animate=False)
            await pilot.pause()
            updates = []
            original = first.update
            first.update = lambda value: (updates.append(value), original(value))[-1]
            app.transcript_text += " newest token"
            app._paint_transcript()
            await pilot.pause()
            assert app.query(".message-block").first() is first
            assert updates == []
            assert scroller.scroll_y == 0
            assert "qwen38-q2-16k" not in str(app.query_one("#locality", Static).render())
    try: asyncio.run(scenario())
    finally: store.close()


def test_locality_renders_friendly_24k_reasoning_name(tmp_path):
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from textual.widgets import Static
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    app = LocalIntelligenceApp("farm/operating:qwen38-q2-24k-b128-reasoning-v1", 24576, tmp_path, store=store)

    async def scenario():
        async with app.run_test():
            locality = str(app.query_one("#locality", Static).render())
            assert "Qwen 3.8 · 24K reasoning" in locality
            assert "operating:qwen38-q2-24k-b128-reasoning-v1" not in locality

    try: asyncio.run(scenario())
    finally: store.close()


def test_sidebar_cannot_replace_active_generation_conversation(tmp_path):
    from types import SimpleNamespace
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    first, second = store.create("first"), store.create("second")
    app = LocalIntelligenceApp("model", 8192, tmp_path, store=store)
    async def run():
        async with app.run_test() as pilot:
            app.active_id = first.id
            app.transcript_text = "first conversation partial answer"
            app._generating = True
            item_id = next(key for key, value in app._conversation_items.items() if value == second.id)
            await app.on_list_view_selected(SimpleNamespace(item=SimpleNamespace(id=item_id)))
            assert app.active_id == first.id
            assert app.transcript_text == "first conversation partial answer"
            app._generating = False
    try: asyncio.run(run())
    finally: store.close()
