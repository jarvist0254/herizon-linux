from li.tui_commands import ChatInput, CommandRegistry, SlashCommand, parse_input
from types import SimpleNamespace


def test_shell_style_model_commands_in_chat_are_commands():
    resolver = lambda value: SimpleNamespace(kind="ok", choice=SimpleNamespace(available=True))
    for prefix in ("", "li ", "/li ", "/"):
        for number in range(1, 13):
            assert parse_input(f"{prefix}models {number}", model_resolver=resolver) == SlashCommand("model", str(number))
    assert parse_input("li models can be confusing", model_resolver=lambda _: None) == ChatInput("li models can be confusing")


def test_plain_text_is_always_chat_and_multiline_is_preserved():
    assert parse_input("hi") == ChatInput("hi")
    assert parse_input("first line\nsecond line") == ChatInput("first line\nsecond line")
    assert parse_input("status is confusing") == ChatInput("status is confusing")


def test_slash_commands_are_explicit_and_preserve_arguments():
    assert parse_input("/model gemma3:4b") == SlashCommand("model", "gemma3:4b")
    assert parse_input("/help") == SlashCommand("help", "")


def test_unknown_slash_command_suggests_without_swallowing_normal_chat():
    registry = CommandRegistry.default()
    parsed = parse_input("/modle qwen")
    assert isinstance(parsed, SlashCommand)
    assert registry.suggestion(parsed.name) == "model"
    assert registry.get("down").requires_confirmation is True
    assert registry.get("quit").requires_confirmation is False


def test_plain_model_selection_uses_shared_resolver_and_preserves_prose_as_chat():
    available = SimpleNamespace(available=True)
    unavailable = SimpleNamespace(available=False)
    def resolve(value):
        return {
            "1": SimpleNamespace(kind="ok", choice=available),
            "Friendly Primary": SimpleNamespace(kind="ok", choice=available),
            "farm/primary": SimpleNamespace(kind="ok", choice=available),
            "component:primary": SimpleNamespace(kind="ok", choice=available),
            "quick": SimpleNamespace(kind="ok", choice=available),
            "Advanced Manual": SimpleNamespace(kind="ok", choice=unavailable),
            "shared": SimpleNamespace(kind="ambiguous", choice=None),
        }.get(value, SimpleNamespace(kind="invalid", choice=None))

    for text, argument in (("model 1", "1"), ("model Friendly Primary", "Friendly Primary"),
                           ("model farm/primary", "farm/primary"), ("model component:primary", "component:primary"),
                           ("model quick", "quick"), ("model Advanced Manual", "Advanced Manual"),
                           ("model shared", "shared")):
        parsed = parse_input(text, model_resolver=resolve)
        assert parsed == SlashCommand("model", argument)
        assert parsed.origin == "plain"
    assert parse_input("model I need help with this file", model_resolver=resolve) == ChatInput("model I need help with this file")
    assert parse_input("model exact prose", model_resolver=resolve) == ChatInput("model exact prose")
    slash = parse_input("/model invalid", model_resolver=resolve)
    assert slash == SlashCommand("model", "invalid") and slash.origin == "slash"


def test_plural_models_with_a_choice_selects_the_choice_in_plain_and_slash_forms():
    """Treating `models 9` only as prose/listing makes the natural switch command inert."""
    resolved = SimpleNamespace(kind="ok", choice=SimpleNamespace(available=True))
    resolver = lambda value: resolved if value == "9" else SimpleNamespace(kind="invalid", choice=None)

    assert parse_input("models 9", model_resolver=resolver) == SlashCommand("model", "9", origin="plain")
    assert parse_input("/models 9", model_resolver=resolver) == SlashCommand("model", "9")


def test_literal_model_prefix_requires_a_resolver_but_other_prose_stays_chat():
    assert parse_input("model Primary One") == ChatInput("model Primary One")
    assert parse_input("model farm/auto") == ChatInput("model farm/auto")
    assert parse_input("modeling a unit test") == ChatInput("modeling a unit test")
    assert parse_input("the model is selected") == ChatInput("the model is selected")


def test_slash_model_invalid_remains_explicit_and_shared_command_refuses_it():
    from li.operator_service import interactive_command

    service = SimpleNamespace(resolve_result=lambda _value: SimpleNamespace(kind="invalid", choice=None))
    command = parse_input("/model invalid")
    outcome = interactive_command(command, service=service)
    assert command == SlashCommand("model", "invalid")
    assert outcome.kind == "unavailable" and outcome.exit_code == 2
