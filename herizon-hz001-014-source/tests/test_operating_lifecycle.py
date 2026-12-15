from types import SimpleNamespace


def test_headroom_refusal_reaches_operator_without_exposing_arbitrary_errors(tmp_path):
    from li.operating_registry import validate_operating_residency
    from li.operator_service import LifecycleController
    profile = SimpleNamespace(model="exact:model", digest="a" * 64,
                              context_tokens=32768, minimum_headroom_mib=1300)
    class Port:
        sensitive_error = False
        def tournament_pids(self): return ()
        def resident(self): return ("exact:model",)
        def load(self, *args, **kwargs): pass
        def validate_choice(self, choice):
            if self.sensitive_error: raise ValueError("secret-value-must-not-escape")
            validate_operating_residency(profile, [{"name":profile.model, "digest":profile.digest,
                "context_length":32768,"size":1000,"size_vram":1000}],
                {"total_mib":16303,"used_mib":15022,"free_mib":1281})
    port = Port()
    controller = LifecycleController(port, tmp_path / "managed.json")
    choice = SimpleNamespace(tags=("exact:model",), num_ctx=32768, route="farm/operating:example-v1")
    refused = controller.load(choice)
    assert refused.status == "partial"
    assert "1281 MiB" in refused.error and "1300 MiB" in refused.error
    assert "GPU headroom" in refused.error
    port.sensitive_error = True
    assert controller.load(choice).error == "ValueError"


def test_fullscreen_terminal_service_resolves_operating_modes(tmp_path):
    from li.conversations import ConversationStore
    from li.textual_app import _terminal_operator_service
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    try:
        service = _terminal_operator_service(store)
        mode = service.resolve("farm/operating:qwen38-q2-32k-reasoning-v1")
        assert mode is not None and mode.num_ctx == 32768
    finally:
        store.close()


def test_cli_lists_copyable_operating_mode_commands(monkeypatch, capsys):
    from li import cli
    from li.operator_catalog import operator_choices, operating_choices
    from li.operator_service import OperatorService
    service = OperatorService(lambda: operator_choices(cli.RESULTS_PATH),
        variants=lambda: operating_choices(cli.RESULTS_PATH))
    monkeypatch.setattr(cli, "_operator_service", lambda: service)
    assert cli.cmd_models(None) == 0
    output = capsys.readouterr().out
    assert "li model farm/operating:qwen38-q2-32k-reasoning-v1" in output
    assert "li model farm/operating:qwen36-q3-32k-reasoning-v1" in output


def test_explicit_variant_selection_persists_without_changing_numbered_choice(tmp_path):
    from dataclasses import replace
    from li.operator_catalog import OperatorChoice
    from li.operator_service import OperatorService
    from server.settings import SettingsStore
    base = OperatorChoice(6, "experimental", "farm/current:qwen38-q2-16k", ("exact:model",),
        "Qwen 3.8 fast", 16384, "measured", None, ("worker",), "measured", True, True, ("completion",))
    variant = replace(base, route="farm/operating:qwen38-q2-32k-reasoning-v1",
                      display_name="Qwen 3.8 32K reasoning", num_ctx=32768)
    settings = SettingsStore(tmp_path / "settings.json", retrieval_root=tmp_path)
    service = OperatorService(lambda: (base,), variants=lambda: (variant,), settings=settings)
    assert service.select(variant.route) == variant
    assert service.current().route == variant.route
    assert settings.read(available_routes=[base.route, variant.route])["default_context"] == 32768
    assert service.resolve(6) == base
    assert service.choices() == (base,)
    assert {choice.route for choice in service.all_choices()} == {base.route, variant.route}

    from li.operator_service import interactive_command
    from li.tui_commands import SlashCommand
    class Controller:
        def switch(self, choice, *, force, commit):
            commit()
            return SimpleNamespace(status="loaded", tags=choice.tags, cleanup_failed=(), error=None)
        load = switch
    for command in (SlashCommand("model", variant.route), SlashCommand("load", variant.route + " confirm")):
        service.select(base.route)
        result = interactive_command(command, service=service, controller=Controller())
        assert result.exit_code == 0
        assert service.current().route == variant.route


def test_lifecycle_does_not_commit_selection_until_profile_validation_passes(tmp_path):
    from li.operator_service import LifecycleController
    class Port:
        def __init__(self): self.loaded, self.valid = {}, False
        def tournament_pids(self): return ()
        def resident(self): return tuple(self.loaded)
        def load(self, tag, *, num_ctx, force=False): self.loaded[tag] = num_ctx
        def unload(self, tag, *, force=False): self.loaded.pop(tag, None)
        def validate_choice(self, choice):
            if not self.valid: raise ValueError("effective context or headroom mismatch")
    port = Port()
    path = tmp_path / "managed.json"
    controller = LifecycleController(port, path)
    choice = SimpleNamespace(route="farm/operating:example-v1", tags=("exact:model",),
                             num_ctx=32768, display_name="32K reasoning")
    commits = []
    rejected = controller.load(choice, commit=lambda: commits.append("selected"))
    assert rejected.status == "partial"
    assert commits == [] and not path.exists() and port.loaded == {}
    port.valid = True
    accepted = controller.load(choice, commit=lambda: commits.append("selected"))
    assert accepted.status == "loaded"
    assert commits == ["selected"] and port.loaded == {"exact:model": 32768}
    assert controller.read_managed().route == choice.route
