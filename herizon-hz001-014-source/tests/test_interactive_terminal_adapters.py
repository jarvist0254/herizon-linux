"""Task-5B2 legacy/Textual surfaces consume only injected shared seams."""
from __future__ import annotations

from io import StringIO
from pathlib import Path
from types import SimpleNamespace


def _choice(*, available=True):
    return SimpleNamespace(number=1, display_name="Friendly Primary", available=available, manual_only=False,
                           route="farm/primary", tags=("primary:tag",), evidence_level="measured", num_ctx=16384,
                           reason="verified")


def test_legacy_adapter_uses_shared_service_confirmation_and_no_curated_catalog():
    from li import tui
    choice, calls = _choice(), []
    receipt = SimpleNamespace(status="loaded", tags=choice.tags, error=None, cleanup_failed=())
    service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="choice", choice=choice),
                              select=lambda _value: calls.append("select") or choice, choices=lambda: (choice,))
    controller = SimpleNamespace(load=lambda *_args, **_kwargs: calls.append("load") or receipt)
    missing = tui.shared_command("load", "", service=service, controller=controller)
    assert missing.kind == "confirmation-required" and calls == []
    done = tui.shared_command("load", "1 confirm", service=service, controller=controller)
    assert done.exit_code == 0 and calls == ["load"]
    assert "Friendly Primary" in tui.model_line(choice)
    assert "curated_catalog" not in open("li/tui.py", encoding="utf-8").read()


def test_textual_command_injection_uses_shared_outcome_without_lifecycle_until_confirmed(monkeypatch, tmp_path):
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from li.chat_service import ChatTurnService
    choice, calls = _choice(), []
    receipt = SimpleNamespace(status="loaded", tags=choice.tags, error=None, cleanup_failed=())
    service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="choice", choice=choice),
                              select=lambda _value: calls.append("select") or choice, choices=lambda: (choice,))
    controller = SimpleNamespace(load=lambda *_args, **_kwargs: calls.append("load") or receipt)
    app = LocalIntelligenceApp("raw-model", 8192, tmp_path, store=ConversationStore(tmp_path / "c.sqlite3"),
                               operator_service=service, lifecycle_controller=controller,
                               status_provider=lambda: {"daemon": False, "models": (), "gpu": None})
    rendered = []
    monkeypatch.setattr(app, "_append", lambda value: rendered.append(value))
    monkeypatch.setattr(app, "_restore_transcript", lambda: None)
    async def drive():
        from li.tui_commands import SlashCommand
        await app._command(SlashCommand("load", ""))
        assert calls == [] and "confirmation required" in rendered[-1]
        await app._command(SlashCommand("load", "1 confirm"))
        assert calls == ["load"] and "Friendly Primary" in rendered[-1]
        await app._command(SlashCommand("models", ""))
        assert "Friendly Primary" in rendered[-1] and "farm/primary" not in rendered[-1]
        assert "farm/primary" in "\n".join(app._last_diagnostics)
    import asyncio
    asyncio.run(drive())
    assert "curated_catalog" not in open("li/textual_app.py", encoding="utf-8").read()


def test_shared_terminal_adapter_routes_project_find_audit_and_conversations_without_raw_roots():
    from li import tui
    project = SimpleNamespace(name="Friendly Project", id="project-1", root="/private/root")
    found = SimpleNamespace(source_chain=("live",), qrag_bound={}, manifest_bound={}, live_bound={}, completeness="CONFIRMED", persistence="CONFIRMED", hits=())
    audit = SimpleNamespace(target="src/a.py", before_hash="a" * 64, after_hash="a" * 64, tree_count=1, omitted=0,
                            truncated=False, integrity="CONFIRMED", analysis="CONFIRMED", persistence="CONFIRMED",
                            friendly_route="Auto", route="farm/auto", provenance="gateway:model")
    conversation = SimpleNamespace(id="c1", title="New conversation", project_name="Friendly Project", project_id="project-1",
                                   project_status="CONFIRMED", model_name="Auto", model_raw="farm/auto", model_status="available", updated_at="now")
    service = SimpleNamespace(project=lambda _arg: SimpleNamespace(kind="selected", project=project), find=lambda _arg: found,
                              audit=lambda _arg: audit, new_conversation=lambda _arg: SimpleNamespace(kind="selected", conversation=conversation, details=()),
                              conversation_summaries=lambda: (conversation,), resume=lambda _arg: SimpleNamespace(kind="selected", conversation=conversation, details=()))
    for name, argument in (("project", ""), ("find", "needle"), ("audit", "src/a.py"), ("new", ""), ("conversations", ""), ("resume", "c1")):
        outcome = tui.shared_command(name, argument, service=service)
        rendered = "\n".join(outcome.lines)
        assert outcome.exit_code == 0 and rendered and "/private/root" not in rendered
    assert "Friendly Project" in "\n".join(tui.shared_command("project", "", service=service).lines)


def test_textual_routes_project_find_audit_and_conversation_commands_through_injected_service(monkeypatch, tmp_path):
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from li.tui_commands import SlashCommand
    project = SimpleNamespace(name="Friendly Project", id="project-1", root="/private/root")
    conversation = SimpleNamespace(id="c1", title="New conversation", project_name="Friendly Project", project_id="project-1",
                                   project_status="CONFIRMED", model_name="Auto", model_raw="farm/auto", model_status="available", updated_at="now")
    found = SimpleNamespace(source_chain=("live",), qrag_bound={}, manifest_bound={}, live_bound={}, completeness="CONFIRMED", persistence="CONFIRMED", hits=())
    audit = SimpleNamespace(target="src/a.py", before_hash="a" * 64, after_hash="a" * 64, tree_count=1, omitted=0, truncated=False,
                            integrity="CONFIRMED", analysis="CONFIRMED", persistence="CONFIRMED", friendly_route="Auto", route="farm/auto", provenance="gateway:model")
    service = SimpleNamespace(project=lambda _arg: SimpleNamespace(kind="selected", project=project), find=lambda _arg: found, audit=lambda _arg: audit,
                              new_conversation=lambda _arg: SimpleNamespace(kind="selected", conversation=conversation, details=()),
                              conversation_summaries=lambda: (conversation,), resume=lambda _arg: SimpleNamespace(kind="selected", conversation=conversation, details=()))
    app = LocalIntelligenceApp("raw", 8192, tmp_path, store=ConversationStore(tmp_path / "c.sqlite3"), operator_service=service)
    rendered = []
    monkeypatch.setattr(app, "_append", lambda value: rendered.append(value))
    monkeypatch.setattr(app, "_refresh_conversations", lambda: __import__("asyncio").sleep(0))
    monkeypatch.setattr(app, "_paint_transcript", lambda: None)
    monkeypatch.setattr(app, "_restore_transcript", lambda: None)
    async def drive():
        for name, arg in (("project", ""), ("find", "needle"), ("audit", "src/a.py"), ("new", ""), ("conversations", ""), ("resume", "c1")):
            await app._command(SlashCommand(name, arg))
    import asyncio
    asyncio.run(drive())
    combined = "\n".join(rendered)
    assert "Friendly Project" in combined and "/private/root" not in combined and "farm/auto" in combined


def test_operator_choice_routes_are_chat_targets_for_primary_choices_one_through_five():
    from li.tui import model_target
    for number in range(1, 6):
        choice = SimpleNamespace(number=number, route=f"farm/route-{number}", tags=(f"component-{number}",))
        assert model_target(choice) == f"farm/route-{number}"


def test_loaded_choice_refreshes_terminal_route_without_second_selection(monkeypatch, tmp_path):
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from li.tui_commands import SlashCommand
    choice = SimpleNamespace(number=1, display_name="Friendly Primary", available=True, manual_only=False,
                             route="farm/primary", tags=("component",), num_ctx=16384, evidence_level="measured", reason="verified")
    calls = []
    service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="ok", choice=choice),
                              select=lambda _value: calls.append("select") or choice)
    receipt = SimpleNamespace(status="loaded", tags=choice.tags, error=None, cleanup_failed=())
    controller = SimpleNamespace(load=lambda _choice, **kwargs: (kwargs["commit"](), receipt)[1])
    app = LocalIntelligenceApp("stale-route", 8192, tmp_path, store=ConversationStore(tmp_path / "c.sqlite3"),
                               operator_service=service, lifecycle_controller=controller)
    monkeypatch.setattr(app, "_append", lambda _value: None)
    import asyncio
    asyncio.run(app._command(SlashCommand("load", "1 confirm")))
    assert app.model == "farm/primary" and app.num_ctx == 16384 and calls == ["select"]


def test_safe_status_presentation_retains_gateway_gpu_and_residency_without_sensitive_detail():
    from li.operator_service import present_status_facts
    rendered = "\n".join(present_status_facts({"daemon": True, "gateway": {"up": True, "detail": "ok"},
                                                  "gpu": {"used_mib": 100, "total_mib": 200},
                                                  "models": [{"name": "safe-model", "vram_gib": 3}],
                                                  "token": "secret=never"}))
    assert "gateway" in rendered and "safe-model" in rendered and "used_mib" in rendered
    assert "secret" not in rendered


def test_resume_partial_project_restores_valid_model_only_and_preserves_invalid_ui_state():
    from li.tui import resumed_terminal_state
    choice = SimpleNamespace(display_name="Friendly Primary", available=True, route="farm/primary", num_ctx=16384)
    service = SimpleNamespace(current=lambda: choice)
    partial = SimpleNamespace(kind="partial", model_name="Friendly Primary", project=SimpleNamespace(root="/safe/project"))
    assert resumed_terminal_state("old", 8192, partial, service) == ("farm/primary", 16384)
    invalid = SimpleNamespace(kind="partial", model_name=None, project=None)
    assert resumed_terminal_state("old", 8192, invalid, service) == ("old", 8192)


def test_shared_status_collector_includes_selection_managed_residency_gateway_and_tournament():
    from li.operator_service import collect_status_facts, present_status_facts
    choice = SimpleNamespace(display_name="Friendly Primary", route="farm/primary", manual_only=False)
    controller = SimpleNamespace(read_managed=lambda: SimpleNamespace(kind="valid", tags=("managed:tag",)))
    facts = collect_status_facts(SimpleNamespace(current=lambda **_kwargs: choice), lifecycle=controller,
                                 power_provider=lambda: {"daemon": True, "gpu": {"used_mib": 4},
                                                         "models": [{"name": "managed:tag", "vram_gib": 3}, {"name": "other", "vram_gib": 1}]},
                                 gateway_provider=lambda: {"up": True, "models": 5, "detail": "ok"},
                                 tournament_provider=lambda: ("123",))
    rendered = "\n".join(present_status_facts(facts))
    assert "Friendly Primary" in rendered and "managed" in rendered and "unmanaged" in rendered
    assert "gateway" in rendered and "tournament" in rendered and "123" not in rendered


def test_legacy_project_result_refreshes_next_index_root_only_when_project_is_valid(tmp_path):
    """A selected/resumed workspace replaces the next ask/index cache, not terminal output."""
    from li.tui import legacy_project_index_state

    old_root = tmp_path / "old"
    selected_root = tmp_path / "selected"
    old_root.mkdir()
    selected_root.mkdir()
    cached_index = object()
    selected = SimpleNamespace(kind="selected", project=SimpleNamespace(root=str(selected_root)))
    root, index = legacy_project_index_state(old_root, cached_index, selected)
    assert root == selected_root.resolve() and index is None
    # A partial result with no validated project must continue using the old
    # retrieval cache; it cannot redirect the next ask/index operation.
    partial = SimpleNamespace(kind="partial", project=None)
    assert legacy_project_index_state(old_root, cached_index, partial) == (old_root, cached_index)
    assert str(selected_root) not in "project selected"


def test_legacy_project_selection_rebuilds_next_ask_index_without_printing_root(monkeypatch, tmp_path, capsys):
    """The actual legacy ask seam must use the selected safe root, never display it."""
    from li import tui

    selected_root = tmp_path / "selected"
    selected_root.mkdir()
    project = SimpleNamespace(name="Friendly Project", id="project-1", root=str(selected_root))
    service = SimpleNamespace(project=lambda _value: SimpleNamespace(kind="selected", project=project))
    seen_roots = []
    fake_index = SimpleNamespace(n=1)
    class Input(StringIO):
        def isatty(self):
            return False
    monkeypatch.setattr(tui.sys, "stdin", Input(f"project {selected_root}\nask safe question\nquit\n"))
    monkeypatch.setattr(tui, "gpu_line", lambda: "GPU NOT_CHECKED")
    monkeypatch.setattr(tui.Index, "cached", staticmethod(lambda root, **_kwargs: (seen_roots.append(Path(root)), (fake_index, False))[1]))
    monkeypatch.setattr(tui, "rag_answer", lambda *_args, **_kwargs: SimpleNamespace(text="safe", kept=0, considered=0, citations=(), refused=False))
    monkeypatch.setattr("li.cli._cooperative_model", lambda model: (model, None))

    assert tui.legacy_main("farm/primary", 8192, root=tmp_path, operator_service=service) == 0
    assert seen_roots == [selected_root.resolve()]
    assert str(selected_root) not in capsys.readouterr().out


def test_status_provider_failures_are_explicit_not_checked_not_invented_states():
    from li.operator_service import collect_status_facts, present_status_facts

    choice = SimpleNamespace(display_name="Friendly Primary", route="farm/primary", manual_only=False)
    def unavailable():
        raise OSError("provider unavailable")
    facts = collect_status_facts(SimpleNamespace(current=lambda **_kwargs: choice),
                                 power_provider=unavailable,
                                 gateway_provider=lambda: ["malformed"],
                                 tournament_provider=unavailable)
    rendered = "\n".join(present_status_facts(facts))
    assert facts["power"] == {"kind": "NOT_CHECKED"}
    assert facts["gateway"] == {"kind": "NOT_CHECKED"}
    assert facts["tournament"] == {"kind": "NOT_CHECKED"}
    assert rendered.count("NOT_CHECKED") >= 3
    assert '"running": false' not in rendered


def test_textual_uses_resolver_aware_plain_model_discriminator(tmp_path):
    from li.conversations import ConversationStore
    from li.textual_app import LocalIntelligenceApp
    from li.tui_commands import ChatInput, SlashCommand

    available = SimpleNamespace(available=True)
    service = SimpleNamespace(resolve_result=lambda value: SimpleNamespace(kind="ok", choice=available)
                              if value == "Friendly Primary" else SimpleNamespace(kind="invalid", choice=None))
    app = LocalIntelligenceApp("farm/auto", 8192, tmp_path, store=ConversationStore(tmp_path / "c.sqlite3"),
                               operator_service=service)
    parsed = app._parse_terminal_input("model Friendly Primary")
    assert parsed == SlashCommand("model", "Friendly Primary") and parsed.origin == "plain"
    assert app._parse_terminal_input("model I need help with this file") == ChatInput("model I need help with this file")


def test_textual_resume_partial_project_uses_restored_model_for_next_chat_and_status_is_shared(monkeypatch, tmp_path):
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from li.chat_service import ChatTurnService
    from li.tui_commands import SlashCommand
    conversation_store = ConversationStore(tmp_path / "c.sqlite3")
    conversation = conversation_store.create("Resume")
    choice = SimpleNamespace(display_name="Friendly Primary", available=True, route="farm/primary", num_ctx=16384, manual_only=False)
    result = SimpleNamespace(kind="partial", conversation=conversation, project=None, model_name="Friendly Primary", details=("project=NOT_CHECKED",))
    service = SimpleNamespace(resume=lambda _id: result, current=lambda: choice)
    controller = SimpleNamespace(read_managed=lambda: SimpleNamespace(kind="corrupt", tags=()))
    seen = []
    async def stream(_messages, model, _ctx):
        seen.append(model)
        yield {"type": "done"}
    app = LocalIntelligenceApp("old", 8192, tmp_path, store=conversation_store, operator_service=service, lifecycle_controller=controller,
                               status_provider=lambda: {"daemon": True, "models": [], "gpu": {}},
                               gateway_provider=lambda: {"up": True, "detail": "ok", "models": 1}, tournament_provider=lambda: ("pid",),
                               service_factory=lambda store: ChatTurnService(store, stream_factory=stream, model_selector=lambda model: (model, None)))
    rendered = []
    monkeypatch.setattr(app, "_append", lambda value: rendered.append(value))
    import asyncio
    async def drive():
        async with app.run_test(size=(100, 32)) as pilot:
            await app._command(SlashCommand("resume", conversation.id))
            await app._informational_command("status", "")
            await pilot.press("h", "i", "enter")
            for _ in range(20):
                if seen:
                    break
                await pilot.pause(0.02)
    asyncio.run(drive())
    assert app.model == "farm/primary" and app.num_ctx == 16384
    assert seen == ["farm/primary"]
    combined = "\n".join(rendered)
    assert "gateway" in combined and "tournament" in combined and "corrupt" in combined and "pid" not in combined
