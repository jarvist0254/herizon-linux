"""Task-5B1 pure command contract; no terminal, gateway, or lifecycle port."""
from __future__ import annotations

from types import SimpleNamespace


def _choice(number=1, *, available=True, route="farm/one", tags=("model:tag",), name="Primary One"):
    return SimpleNamespace(number=number, display_name=name, available=available, route=route, tags=tags,
                           manual_only=number >= 101, evidence_level="measured", num_ctx=16384,
                           reason="requires_request_isolated_dispatcher" if not available else "verified")


def test_model_command_loads_before_committing_selection():
    from li.operator_service import interactive_command
    from li.tui_commands import SlashCommand
    choice = _choice(9)
    order = []
    service = SimpleNamespace(resolve_result=lambda _: SimpleNamespace(kind="ok", choice=choice),
                              select=lambda _: order.append("selected") or choice)
    def switch(got, *, force, commit):
        assert got is choice and not force
        order.append("loaded")
        commit()
        return SimpleNamespace(status="loaded", tags=choice.tags, error=None, cleanup_failed=())
    result = interactive_command(SlashCommand("model", "9"), service=service,
                                 controller=SimpleNamespace(switch=switch))
    assert result.exit_code == 0 and order == ["loaded", "selected"]


def test_registry_has_canonical_order_aliases_and_plain_model_names():
    from li.tui_commands import CommandRegistry, SlashCommand, parse_input
    registry = CommandRegistry.default()
    assert tuple(spec.name for spec in registry.all())[:14] == (
        "auto", "models", "model", "load", "unload", "project", "find", "audit", "new", "conversations", "resume", "status", "help", "clear")
    assert tuple(spec.name for spec in registry.all())[14:16] == ("quit", "ask")
    assert registry.get("up").name == "load" and registry.get("down").name == "unload" and registry.get("files").name == "project"
    resolver = lambda value: SimpleNamespace(kind="ok", choice=_choice()) if value == "Primary One" else SimpleNamespace(kind="invalid", choice=None)
    assert parse_input("model Primary One", model_resolver=resolver) == SlashCommand("model", "Primary One")
    assert parse_input("ordinary chat") .__class__.__name__ == "ChatInput"


def test_interactive_load_requires_exact_confirmation_and_never_calls_controller_before_it():
    from li.operator_service import interactive_command
    from li.tui_commands import SlashCommand
    choice = _choice(); calls = []
    service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="choice", choice=choice), select=lambda _value: choice)
    controller = SimpleNamespace(load=lambda *_args, **_kwargs: calls.append("load"))
    for argument in ("", "Confirm", "confirm extra"):
        outcome = interactive_command(SlashCommand("load", argument), service=service, controller=controller)
        assert outcome.kind == "confirmation-required" and outcome.exit_code == 1
    assert calls == []


def test_interactive_load_confirms_only_available_choice_and_presents_same_friendly_choice_as_cli():
    from li.operator_service import interactive_command, present_choice
    from li.tui_commands import SlashCommand
    choice = _choice(); calls = []
    receipt = SimpleNamespace(status="loaded", tags=choice.tags, error=None, cleanup_failed=())
    service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="choice", choice=choice), select=lambda _value: choice)
    controller = SimpleNamespace(load=lambda got, **kwargs: (calls.append((got, kwargs)), receipt)[1])
    outcome = interactive_command(SlashCommand("load", "1 confirm"), service=service, controller=controller)
    assert outcome.exit_code == 0 and calls and calls[0][0] is choice
    from li import cli
    assert cli._choice_line(choice) == present_choice(choice)
    unavailable = _choice(101, available=False, route="farm/manual", name="Advanced Manual")
    bad_service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="unavailable", choice=unavailable), select=lambda _value: None)
    refused = interactive_command(SlashCommand("load", "101 confirm"), service=bad_service, controller=controller)
    assert refused.exit_code == 2 and "Advanced Manual" in "\n".join(refused.lines) and len(calls) == 1


def test_interactive_auto_model_and_unload_grammar_are_nonmutating_or_guarded():
    from li.operator_service import interactive_command
    from li.tui_commands import SlashCommand
    choice = _choice(); calls = []
    service = SimpleNamespace(current=lambda: choice, resolve_result=lambda _value: SimpleNamespace(kind="choice", choice=choice), select=lambda _value: calls.append("select") or choice)
    controller = SimpleNamespace(load=lambda *_args, **_kwargs: calls.append("load"), unload=lambda **kwargs: calls.append(("unload", kwargs)) or SimpleNamespace(status="unloaded", tags=("model:tag",), error=None))
    controller.switch = lambda choice, **kwargs: (calls.append("switch"), kwargs["commit"](), SimpleNamespace(status="loaded", tags=choice.tags, error=None, cleanup_failed=()))[-1]
    assert interactive_command(SlashCommand("auto", ""), service=service, controller=controller).exit_code == 0
    assert interactive_command(SlashCommand("model", "1"), service=service, controller=controller).exit_code == 0
    # Auto is deferred; an explicit numbered switch invokes lifecycle.
    assert calls == ["select", "switch", "select"]
    assert interactive_command(SlashCommand("unload", "--all"), service=service, controller=controller).kind == "confirmation-required"
    done = interactive_command(SlashCommand("unload", "--all confirm"), service=service, controller=controller)
    assert done.exit_code == 0 and calls[-1] == ("unload", {"all": True, "force": False})


def test_shared_presenters_keep_friendly_facts_primary_without_catalog_or_secret_paths():
    from li.operator_service import present_audit, present_find, present_project
    assert present_project(SimpleNamespace(name="Safe Project", id="p1", root="/secret/root")) == "Safe Project (p1)"
    audit = SimpleNamespace(target="src/a.py", before_hash="a" * 64, after_hash="a" * 64, tree_count=1,
                            omitted=0, truncated=False, integrity="CONFIRMED", analysis="CONFIRMED",
                            persistence="CONFIRMED", friendly_route="Auto", route="farm/auto", provenance="gateway:model")
    assert "Auto" in present_audit(audit)[0] and "farm/auto" in present_audit(audit)[0] and "/secret" not in present_audit(audit)[0]
    found = SimpleNamespace(source_chain=("qrag", "live"), qrag_bound={"rows": 2}, manifest_bound={}, live_bound={"truncated": False},
                            completeness="CONFIRMED", persistence="CONFIRMED", hits=())
    assert "qrag" in present_find(found)[0]
    for source in ("li/tui_commands.py", "li/operator_service.py"):
        assert "curated_catalog" not in open(source, encoding="utf-8").read()


def test_interactive_ambiguity_and_controller_exception_preserve_settings_and_hide_prose():
    from li.operator_service import interactive_command, present_choice
    from li.tui_commands import SlashCommand
    primary, advanced = _choice(), _choice(104, available=False, name="Advanced 104")
    calls = []
    ambiguous = SimpleNamespace(kind="ambiguous", choice=None, candidates=(primary.display_name, advanced.display_name))
    service = SimpleNamespace(current=lambda: primary, resolve_result=lambda _value: ambiguous, select=lambda _value: calls.append("select"))
    controller = SimpleNamespace(load=lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("token=do-not-print")))
    result = interactive_command(SlashCommand("load", "shared confirm"), service=service, controller=controller)
    assert result.kind == "ambiguous" and result.exit_code == 2 and advanced.display_name in "\n".join(result.lines) and calls == []
    assert "unavailable/manual" in present_choice(advanced)
    selected = interactive_command(SlashCommand("load", "1 confirm"), service=SimpleNamespace(current=lambda: primary, resolve_result=lambda _value: SimpleNamespace(kind="choice", choice=primary), select=lambda _value: primary), controller=controller)
    assert selected.exit_code == 1 and "token" not in "\n".join(selected.lines).casefold()


def test_interactive_tournament_refusal_is_safety_exit_two():
    from li.operator_service import interactive_command
    from li.tui_commands import SlashCommand
    receipt = SimpleNamespace(status="refused", tags=(), error="tournament", cleanup_failed=())
    outcome = interactive_command(SlashCommand("unload", "confirm"), service=SimpleNamespace(), controller=SimpleNamespace(unload=lambda **_kwargs: receipt))
    assert outcome.kind == "refused" and outcome.exit_code == 2
