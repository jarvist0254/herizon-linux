import asyncio
from pathlib import Path
from types import SimpleNamespace

from li.chat_service import ChatTurnService
from li.conversations import ConversationStore


def test_tui_dispatches_real_ttys_to_textual_and_pipes_to_legacy(monkeypatch):
    from li import tui

    calls = []
    monkeypatch.setattr(tui, "legacy_main", lambda *args: calls.append(("legacy", args)) or 17)
    monkeypatch.setattr("li.textual_app.run", lambda *args: calls.append(("textual", args)) or 23)
    monkeypatch.setattr(tui.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(tui.sys, "stdout", SimpleNamespace(isatty=lambda: True))
    assert tui.main("model", 128, ".") == 23
    monkeypatch.setattr(tui.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert tui.main("model", 128, ".") == 17
    assert [call[0] for call in calls] == ["textual", "legacy"]


def test_plain_hi_is_a_streamed_durable_chat_turn(tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp

    store = ConversationStore(tmp_path / "conversations.sqlite3")

    async def stream(_messages, _model, _num_ctx):
        yield {"type": "delta", "content": "Hello from "}
        yield {"type": "delta", "content": "your local model."}
        yield {"type": "usage", "total_tokens": 9}
        yield {"type": "timing", "first_activity_ms": 100, "first_token_ms": 500,
               "tokens_per_second": 42, "generation_includes_reasoning": True}
        yield {"type": "done"}

    factory = lambda current: ChatTurnService(
        current, stream_factory=stream, model_selector=lambda model: (model, None)
    )
    app = LocalIntelligenceApp("local-model", 256, tmp_path, store=store,
                               service_factory=factory)

    async def drive():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("h", "i", "enter")
            for _ in range(30):
                if "Hello from your local model." in app.transcript_text:
                    break
                await pilot.pause(0.02)
            assert "hi" in app.transcript_text
            assert "**You**" not in app.transcript_text
            assert "Hello from your local model." in app.transcript_text
            assert app.status_text == "Ready · 9 tokens · first activity 0.1s · first text 0.5s · 42.0 tok/s (includes reasoning)"
            await pilot.press("/", "h", "e", "l", "p", "enter")
            await pilot.pause()
            assert "/model" in app.transcript_text

    asyncio.run(drive())
    conversations = store.list()
    assert len(conversations) == 1
    assert [(message.role, message.content) for message in store.messages(conversations[0].id)] == [
        ("user", "hi"), ("assistant", "Hello from your local model.")
    ]


def test_escape_cancels_a_stalled_turn_and_existing_history_restores(tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("restored chat")
    store.append_message(conversation.id, "user", "remember me", None)
    store.append_message(conversation.id, "assistant", "remembered", "local-model")

    async def stalled(_messages, _model, _num_ctx):
        yield {"type": "delta", "content": "partial output"}
        await asyncio.Event().wait()

    factory = lambda current: ChatTurnService(
        current, stream_factory=stalled, model_selector=lambda model: (model, None)
    )
    app = LocalIntelligenceApp("local-model", 256, tmp_path, store=store,
                               service_factory=factory)

    async def drive():
        async with app.run_test(size=(100, 32)) as pilot:
            assert "remembered" in app.transcript_text
            await pilot.press("n", "e", "v", "e", "r", "space", "f", "i", "n", "i", "s", "h", "enter")
            for _ in range(30):
                if "partial output" in app.transcript_text:
                    break
                await pilot.pause(0.02)
            await pilot.press("escape")
            for _ in range(30):
                if app.status_text.startswith("Cancelled"):
                    break
                await pilot.pause(0.02)
            assert app.status_text.startswith("Cancelled")
            assert "partial output" in app.transcript_text
            assert "not saved" in app.transcript_text

    asyncio.run(drive())
    assert [message.content for message in store.messages(conversation.id)] == ["remember me", "remembered"]


def test_ask_renders_sources_and_persists_after_background_retrieval(monkeypatch, tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    monkeypatch.setattr("li.verified_context.verified_context", lambda *_args: {
        "sources": [{"label": "README.md", "id": "qrag-1", "kind": "retrieval"}],
        "contexts": [("qrag-1", "Verified local context")], "status": "CONFIRMED"})
    async def stream(messages, _model, _ctx):
        assert any("Verified local context" in message["content"] for message in messages)
        yield {"type": "delta", "content": "The local answer."}
        yield {"type": "usage", "total_tokens": 5}
        yield {"type": "done"}
    app = LocalIntelligenceApp("local-model", 256, tmp_path, store=store,
        service_factory=lambda current: ChatTurnService(current, stream_factory=stream, model_selector=lambda model: (model, None)))

    async def drive():
        async with app.run_test(size=(110, 34)) as pilot:
            await pilot.press("/", "a", "s", "k", "space", "w", "h", "e", "r", "e", "enter")
            for _ in range(50):
                if "The local answer." in app.transcript_text and not app._generating:
                    break
                await pilot.pause(0.02)
            assert "The local answer." in app.transcript_text
            assert "README.md" in "\n".join(app._last_diagnostics)
            assert app.status_text == "Ready · 5 tokens"

    asyncio.run(drive())
    conversation = store.list()[0]
    assert [(message.role, message.content) for message in store.messages(conversation.id)] == [
        ("user", "where"),
        ("assistant", "The local answer."),
    ]


def test_failed_stream_marks_partial_and_does_not_persist_turn(tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp

    store = ConversationStore(tmp_path / "conversations.sqlite3")

    async def failing(_messages, _model, _num_ctx):
        yield {"type": "delta", "content": "unfinished"}
        raise RuntimeError("forced stream failure")

    factory = lambda current: ChatTurnService(
        current, stream_factory=failing, model_selector=lambda model: (model, None)
    )
    app = LocalIntelligenceApp("local-model", 256, tmp_path, store=store,
                               service_factory=factory)

    async def drive():
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.press("f", "a", "i", "l", "enter")
            for _ in range(30):
                if app.status_text.startswith("Generation failed"):
                    break
                await pilot.pause(0.02)
            assert "**Partial response**" in app.transcript_text
            assert "unfinished" in app.transcript_text
            assert "not saved as a completed answer" in app.transcript_text

    asyncio.run(drive())
    conversation = store.list()[0]
    assert store.messages(conversation.id) == []


def test_textual_renders_structured_route_fallback_and_safe_receipt_once(tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    async def stream(_messages, _model, _num_ctx):
        yield {"type": "route", "route": "farm/primary", "display_name": "Friendly Primary"}
        yield {"type": "route_change", "from": "farm/primary", "to": "farm/fast", "failure_kind": "timeout"}
        yield {"type": "route_change", "from": "farm/fast", "to": "farm/other", "failure_kind": "timeout"}
        yield {"type": "metadata", "usage": {"total_tokens": 4}, "farm": {
            "route": {"selected_route": "farm/fast", "selected_name": "Friendly Fast"},
            "retrieval_sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}],
            "checkpoint": "checkpoint-1", "touched": ["src/safe.py"], "tdr": "pass"}}
        yield {"type": "delta", "content": "done"}
        yield {"type": "done"}
    app = LocalIntelligenceApp("farm/auto", 256, tmp_path, store=store,
                               service_factory=lambda current: ChatTurnService(current, stream_factory=stream, model_selector=lambda model: (model, None)))
    async def drive():
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.press("h", "i", "enter")
            for _ in range(30):
                if "Friendly Fast" in app.transcript_text:
                    break
                await pilot.pause(0.02)
    asyncio.run(drive())
    assert "\n".join(app._last_diagnostics).count("Route changed") == 1
    assert "Friendly Fast" in app.transcript_text and "farm/fast" in "\n".join(app._last_diagnostics)
    assert "guide.md" in "\n".join(app._last_diagnostics) and "checkpoint-1" in "\n".join(app._last_diagnostics)


def test_textual_renders_one_standalone_source_and_safe_project_diff_receipt(tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp
    store = ConversationStore(tmp_path / "c.sqlite3")
    async def stream(_m, _model, _ctx):
        yield {"type": "sources", "sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}]}
        yield {"type": "metadata", "usage": {}, "farm": {"retrieval_sources": [{"label": "guide.md", "kind": "retrieval", "id": "r1"}], "diff": {"status": "changed", "files": ["src/a.py"], "added": 2}, "project": {"id": "project-1", "name": "Friendly Project"}, "retrieval": {"status": "CONFIRMED", "source_count": 1}}}
        yield {"type": "delta", "content": "ok"}; yield {"type": "done"}
    app = LocalIntelligenceApp("farm/auto", 256, tmp_path, store=store, service_factory=lambda current: ChatTurnService(current, stream_factory=stream, model_selector=lambda m: (m, None)))
    async def drive():
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.press("h", "i", "enter")
            for _ in range(20):
                if "Friendly Project" in app.transcript_text: break
                await pilot.pause(0.02)
    asyncio.run(drive())
    assert "\n".join(app._last_diagnostics).count("guide.md") == 1
    assert "diff=changed" in "\n".join(app._last_diagnostics) and "Friendly Project (project-1)" in "\n".join(app._last_diagnostics)


def test_up_confirm_uses_injected_lifecycle_tournament_refusal(tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp

    choice = SimpleNamespace(number=1, display_name="Friendly Primary", available=True, manual_only=False,
                             route="farm/primary", tags=("primary:tag",), num_ctx=16384, evidence_level="measured", reason="verified")
    service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="ok", choice=choice), select=lambda _value: choice)
    controller = SimpleNamespace(load=lambda *_args, **_kwargs: SimpleNamespace(status="refused", tags=(), error="tournament", cleanup_failed=()))
    app = LocalIntelligenceApp(
        "other-model", 256, tmp_path,
        store=ConversationStore(tmp_path / "conversations.sqlite3"),
        operator_service=service, lifecycle_controller=controller,
    )

    async def drive():
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.press("/", "u", "p", "space", "c", "o", "n", "f", "i", "r", "m", "enter")
            for _ in range(30):
                if "refused" in app.transcript_text:
                    break
                await pilot.pause(0.02)
            assert "Friendly Primary" in app.transcript_text and "refused" in app.transcript_text

    asyncio.run(drive())


def test_operator_catalog_and_atomic_numeric_selection(tmp_path: Path):
    from li.textual_app import LocalIntelligenceApp
    from li.operator_catalog import OperatorChoice
    from li.operator_service import OperatorService, LifecycleController
    from server.settings import SettingsStore
    from types import SimpleNamespace
    auto = OperatorChoice(1, "primary", "farm/auto", (), "Auto - fastest qualified option", 8192, "ok", "e", (), "policy", True, False, ())
    team = OperatorChoice(4, "primary", "farm/team", ("team",), "Team", 8192, "ok", "e", (), "sealed", False, False, ())
    choices = lambda: (auto, team)
    service = OperatorService(choices, settings=SettingsStore(tmp_path / "settings.json", retrieval_root=tmp_path))
    resident = set()
    port = SimpleNamespace(tournament_pids=lambda: (), resident=lambda: tuple(resident),
                           load=lambda tag, **kwargs: resident.add(tag), unload=lambda tag, **kwargs: resident.discard(tag))

    app = LocalIntelligenceApp(
        "starting-model", 256, tmp_path,
        store=ConversationStore(tmp_path / "conversations.sqlite3"),
        operator_service=service, lifecycle_controller=LifecycleController(port, tmp_path / "managed.json", choices=choices),
    )

    async def drive():
        async with app.run_test(size=(120, 42)) as pilot:
            await pilot.press("/", "m", "o", "d", "e", "l", "s", "enter")
            for _ in range(30):
                if "Auto - fastest qualified option" in app.transcript_text:
                    break
                await pilot.pause(0.02)
            assert "Auto - fastest qualified option" in app.transcript_text
            assert "route: farm/auto" not in app.transcript_text
            assert "route: farm/auto" in "\n".join(app._last_diagnostics)

            await pilot.press("m", "o", "d", "e", "l", "space", "1", "enter")
            await pilot.pause()
            assert app.model == "farm/auto"
            assert "cleanup_failed=" not in app.transcript_text

            await pilot.press("/", "m", "o", "d", "e", "l", "space", "4", "enter")
            await pilot.pause()
            assert app.model != "farm/auto"
            selected = app.model

            await pilot.press("/", "m", "o", "d", "e", "l", "space", "9", "9", "enter")
            await pilot.pause()
            assert app.model == selected
            assert "unavailable" in app.transcript_text

    asyncio.run(drive())
