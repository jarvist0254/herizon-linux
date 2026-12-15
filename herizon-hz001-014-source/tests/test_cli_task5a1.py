from __future__ import annotations

from types import SimpleNamespace

import pytest


def test_parser_exposes_auto_models_and_optional_model_without_lifecycle():
    from li import cli
    parser = cli.build()
    assert parser.parse_args(["auto"]).cmd == "auto"
    assert parser.parse_args(["models"]).cmd == "models"
    assert parser.parse_args(["model"]).selection is None
    assert parser.parse_args(["model", "2"]).selection == "2"


def test_plural_models_with_selection_switches_instead_of_listing(monkeypatch, capsys):
    """`li models 9` is a natural switch command and must not be rejected by argparse."""
    from li import cli

    choice = SimpleNamespace(number=9, available=True, display_name="Ninth model", route="farm/nine", tags=("nine",))
    selected = []

    class Service:
        def resolve_result(self, value):
            return SimpleNamespace(kind="ok", choice=choice, candidates=())

        def select(self, value):
            selected.append(value)
            return choice

    monkeypatch.setattr(cli, "_operator_service", lambda: Service())
    def switch(choice, *, force, commit):
        commit()
        return SimpleNamespace(status="loaded", tags=choice.tags, error=None, cleanup_failed=())
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: SimpleNamespace(switch=switch))

    assert cli.main(["models", "9"]) == 0
    # Resolve the number once; commit exact route to preserve operating modes.
    assert selected == ["farm/nine"]
    assert "Ninth model" in capsys.readouterr().out


def test_cli_audit_renders_safe_receipt_and_stable_exit(monkeypatch, capsys):
    from li import cli
    receipt = SimpleNamespace(kind="confirmed", target="src/audit.py", before_hash="a" * 64, after_hash="a" * 64,
                              tree_count=2, omitted=0, truncated=False, integrity="CONFIRMED", analysis="CONFIRMED",
                              persistence="CONFIRMED", provenance="fake", text="safe review", warnings=())
    monkeypatch.setattr(cli, "_operator_service", lambda: SimpleNamespace(audit=lambda path: receipt if path == "src/audit.py" else None))
    assert cli.build().parse_args(["audit", "src/audit.py"]).path == "src/audit.py"
    assert cli.main(["audit", "src/audit.py"]) == 0
    rendered = capsys.readouterr().out
    assert "path=src/audit.py" in rendered and "safe review" in rendered and "traceback" not in rendered.casefold()


@pytest.mark.parametrize(("receipt", "expected"), [
    (SimpleNamespace(kind="partial", target="a.py", before_hash=None, after_hash=None, tree_count=0, omitted=1,
                     truncated=True, integrity="NOT_CHECKED", analysis="NOT_CHECKED", persistence="NOT_CHECKED",
                     provenance=None, text="", warnings=("safe warning",)), 1),
    (SimpleNamespace(kind="refused", target=None, before_hash=None, after_hash=None, tree_count=0, omitted=0,
                     truncated=False, integrity="NOT_CHECKED", analysis="NOT_CHECKED", persistence="NOT_CHECKED",
                     provenance=None, text="", warnings=("policy_refused",)), 2),
])
def test_cli_audit_stable_nonconfirm_and_refusal_exits(monkeypatch, capsys, receipt, expected):
    from li import cli
    monkeypatch.setattr(cli, "_operator_service", lambda: SimpleNamespace(audit=lambda _path: receipt))
    assert cli.main(["audit", "a.py"]) == expected
    rendered = capsys.readouterr()
    assert "None" not in rendered.out and "traceback" not in (rendered.out + rendered.err).casefold()


def test_read_only_operator_commands_never_construct_project_or_conversation_stores(monkeypatch, capsys):
    """A locked legacy conversation DB must not make status/catalog unusable."""
    from li import cli, operator_catalog
    from li.operator_catalog import OperatorChoice
    from server import settings
    choice = OperatorChoice(0, "primary", "farm/auto", (), "Auto - fastest qualified option", None,
                            "ready", "measured", (), "evidence", True, False, (), True, True)
    opened = []
    class Settings:
        def __init__(self, *_args, **_kwargs): pass
        def read(self, **_kwargs): return {"default_model": "farm/auto", "default_context": 8192}
        def patch(self, *_args, **_kwargs): return None
    def forbidden(label):
        def factory(*_args, **_kwargs):
            opened.append(label)
            raise AssertionError(f"{label} store opened")
        return factory
    monkeypatch.setattr(operator_catalog, "operator_choices", lambda _results: (choice,))
    monkeypatch.setattr(settings, "SettingsStore", Settings)
    monkeypatch.setattr("li.projects.ProjectStore", forbidden("project"))
    monkeypatch.setattr("li.conversations.ConversationStore", forbidden("conversation"))
    monkeypatch.setattr(cli.power, "loaded", lambda: ())
    monkeypatch.setattr(cli.power, "status", lambda: {"daemon": True, "gpu": None, "models": []})
    monkeypatch.setattr(cli.power, "gateway", lambda *_args: {"up": True, "models": 0, "detail": "ok"})
    monkeypatch.setattr(cli.power, "host", lambda: "127.0.0.1")
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: SimpleNamespace(read_managed=lambda: SimpleNamespace(kind="missing", tags=())))
    assert cli.cmd_auto(None) == 0
    assert cli.cmd_models(None) == 0
    assert cli.cmd_model(SimpleNamespace(selection=None)) == 0
    assert cli.cmd_status(None) == 1  # GPU is deliberately unavailable, not the catalog/store.
    assert opened == []
    assert "traceback" not in capsys.readouterr().out.casefold()


def test_project_conversation_and_find_commands_still_construct_their_required_stores(monkeypatch):
    from li import cli, operator_catalog
    from li.operator_catalog import OperatorChoice
    from server import settings
    choice = OperatorChoice(0, "primary", "farm/auto", (), "Auto - fastest qualified option", None,
                            "ready", "measured", (), "evidence", True, False, (), True, True)
    opened = []
    class Settings:
        def __init__(self, *_args, **_kwargs): pass
    monkeypatch.setattr(operator_catalog, "operator_choices", lambda _results: (choice,))
    monkeypatch.setattr(settings, "SettingsStore", Settings)
    monkeypatch.setattr("li.projects.ProjectStore", lambda *_args, **_kwargs: opened.append("project"))
    monkeypatch.setattr("li.conversations.ConversationStore", lambda *_args, **_kwargs: opened.append("conversation"))
    assert cli.cmd_project(SimpleNamespace(selection=None)) == 1
    assert cli.cmd_new(SimpleNamespace(title=None)) == 1
    assert cli.cmd_conversations(None) == 0
    assert cli.cmd_resume(SimpleNamespace(conversation_id="00000000-0000-0000-0000-000000000000")) == 1
    assert cli.cmd_find(SimpleNamespace(description=["needle"])) == 1
    assert "project" in opened and "conversation" in opened


def test_model_refusal_preserves_settings_and_auto_never_calls_power(monkeypatch, capsys):
    from li import cli
    class Service:
        def __init__(self): self.calls = []
        def select(self, value): self.calls.append(value); return self.current() if value == "farm/auto" else None
        def current(self): return type("C", (), {"display_name": "Auto - fastest qualified option", "route": "farm/auto"})()
        def resolve_result(self, value): return SimpleNamespace(kind="invalid", choice=None)
    service = Service()
    monkeypatch.setattr(cli, "_operator_service", lambda: service)
    monkeypatch.setattr(cli.power, "up", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("lifecycle")))
    assert cli.main(["auto"]) == 0
    assert cli.main(["model", "bad"]) == 2
    assert service.calls == ["farm/auto"]
    assert "Auto - fastest qualified option" in capsys.readouterr().out


def test_load_uses_current_and_renders_partial_without_traceback(monkeypatch, capsys):
    from li import cli
    choice = type("C", (), {"number": 3, "available": True, "display_name": "Coding team", "route": "farm/team", "reason": "e"})()
    service = type("S", (), {"current": lambda _s: choice, "select": lambda _s, _n: choice})()
    receipt = type("R", (), {"status": "partial", "tags": ("a",), "error": "RuntimeError"})()
    controller = type("L", (), {"load": lambda _s, got, force, commit: receipt})()
    monkeypatch.setattr(cli, "_operator_service", lambda: service)
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: controller)
    assert cli.main(["load"]) == 1
    assert "Coding team" in capsys.readouterr().err


def test_load_adapter_source_has_no_model_pull_or_delete():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "li/cli.py").read_text(encoding="utf-8").lower()
    assert ".pull(" not in source and ".delete(" not in source


def test_power_lifecycle_adapter_forwards_context_and_validates_load(monkeypatch):
    from li import cli
    calls=[]
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    monkeypatch.setattr(cli.power, "up", lambda tag, num_ctx: calls.append((tag, num_ctx)) or {"ok": True})
    cli._PowerLifecyclePort().load("tag", num_ctx=16384, force=True)
    assert calls == [("tag", 16384)]
    monkeypatch.setattr(cli.power, "up", lambda *_a, **_k: {"ok": False})
    with pytest.raises(RuntimeError): cli._PowerLifecyclePort().load("tag", num_ctx=16384)


def test_power_lifecycle_adapter_unload_uses_exact_target_and_all(monkeypatch):
    from li import cli
    calls=[]
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    monkeypatch.setattr(cli.power, "down", lambda models=None: calls.append(models) or {"still_requested": []})
    port=cli._PowerLifecyclePort(); port.unload("tag"); port.release_all()
    assert calls == [("tag",), None]
    monkeypatch.setattr(cli.power, "down", lambda models=None: {"still_requested": ["tag"]})
    with pytest.raises(RuntimeError): port.unload("tag")


def test_cli_load_commits_default_or_explicit_choice_only_after_verified_load(monkeypatch, capsys):
    from li import cli
    current = SimpleNamespace(number=1, available=True, display_name="General", route="farm/general",
                              reason="measured", tags=("general:latest",), num_ctx=8192)
    explicit = SimpleNamespace(number=2, available=True, display_name="Code", route="farm/code",
                               reason="measured", tags=("code:latest",), num_ctx=16384)
    calls = []
    class Service:
        def current(self): return current
        def resolve_result(self, value):
            calls.append(("resolve", value))
            return SimpleNamespace(kind="ok", choice=explicit, candidates=())
        def select(self, value):
                calls.append(("select", value)); return current if value == current.route else explicit
    class Controller:
        def load(self, choice, *, force, commit):
            calls.append(("load", choice.number, force))
            commit(); return SimpleNamespace(status="loaded", tags=choice.tags, cleanup_failed=(), error=None)
    monkeypatch.setattr(cli, "_operator_service", lambda: Service())
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: Controller())
    assert cli.main(["load"]) == 0
    assert cli.main(["load", "2", "--force"]) == 0
    assert calls == [("load", 1, False), ("select", "farm/general"), ("resolve", "2"), ("load", 2, True), ("select", "farm/code")]
    assert "General: loaded" in capsys.readouterr().out


def test_cli_load_auto_defers_without_power_and_tournament_refusal_does_not_commit(monkeypatch, capsys):
    from li import cli
    auto = SimpleNamespace(number=1, available=True, display_name="Auto", route="farm/auto", reason="policy",
                           tags=(), num_ctx=None)
    selected = []
    class Service:
        def current(self): return auto
        def select(self, value): selected.append(value); return auto
    class Deferred:
        def load(self, choice, *, force, commit):
            commit(); return SimpleNamespace(status="deferred", tags=(), cleanup_failed=(), error=None)
    monkeypatch.setattr(cli, "_operator_service", lambda: Service())
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: Deferred())
    monkeypatch.setattr(cli.power, "up", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("power")))
    assert cli.main(["load"]) == 0
    assert selected == ["farm/auto"]
    class Refused:
        def load(self, choice, *, force, commit): return SimpleNamespace(status="refused", tags=(), cleanup_failed=(), error=None)
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: Refused())
    assert cli.main(["load"]) == 2
    assert selected == ["farm/auto"]
    assert "tournament ownership" in capsys.readouterr().err


@pytest.mark.parametrize("kind,choice,candidates,expected", [
    ("invalid", None, (), "invalid model choice"),
    ("ambiguous", None, ("General", "Code"), "candidates: General, Code"),
    ("ok", SimpleNamespace(number=101, available=False, display_name="Qwen Manual", route="farm/qwen",
                            reason="requires_request_isolated_dispatcher", tags=(), num_ctx=None), (),
     "Qwen Manual unavailable: requires_request_isolated_dispatcher"),
])
def test_cli_load_refusals_preserve_selection_and_partial_reports_cleanup(monkeypatch, capsys, kind, choice, candidates, expected):
    from li import cli
    selected = []
    class Service:
        def current(self): return choice
        def resolve_result(self, value): return SimpleNamespace(kind=kind, choice=choice, candidates=candidates)
        def select(self, value): selected.append(value); return choice
    monkeypatch.setattr(cli, "_operator_service", lambda: Service())
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: (_ for _ in ()).throw(AssertionError("controller")))
    assert cli.main(["load", "input"]) == 2
    assert selected == []
    assert expected in capsys.readouterr().err

    usable = SimpleNamespace(number=3, available=True, display_name="Writing", route="farm/write", reason="ok",
                             tags=("write:latest",), num_ctx=8192)
    monkeypatch.setattr(cli, "_operator_service", lambda: type("Service", (), {
        "current": lambda _self: usable, "select": lambda _self, value: usable})())
    receipt = SimpleNamespace(status="partial", tags=("write:latest",), cleanup_failed=("write:latest",), error="redacted-error")
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: type("Controller", (), {
        "load": lambda _self, choice, *, force, commit: receipt})())
    assert cli.main(["load"]) == 1
    error = capsys.readouterr().err
    assert "tags=write:latest" in error
    assert "cleanup_failed=write:latest" in error
    assert "redacted-error" in error and "traceback" not in error.casefold()


def test_cli_unload_dispatches_managed_or_all_with_force_and_preserves_unmanaged(monkeypatch, capsys):
    from li import cli
    calls = []
    class Controller:
        def unload(self, *, all, force):
            calls.append((all, force))
            tags = ("managed",) if not all else ("managed", "unmanaged")
            return SimpleNamespace(status="unloaded", tags=tags, error=None)
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: Controller())
    assert cli.main(["unload"]) == 0
    assert cli.main(["unload", "--all", "--force"]) == 0
    assert calls == [(False, False), (True, True)]
    output = capsys.readouterr().out
    assert "managed choice: unloaded; unloaded=managed; residual=none; error=none" in output
    assert "all local models: unloaded; unloaded=managed, unmanaged; residual=none; error=none" in output


@pytest.mark.parametrize("status,tags,error,exit_code,expected", [
    ("no-managed", (), None, 0, "managed choice: no-managed"),
    ("corrupt", (), None, 1, "managed choice: corrupt"),
    ("stale", (), None, 1, "managed choice: stale"),
    ("partial", ("managed",), "RuntimeError", 1, "residual=managed; error=RuntimeError"),
    ("state-clear", (), None, 1, "managed choice: state-clear"),
    ("refused", (), None, 2, "tournament ownership refused unload"),
])
def test_cli_unload_outcomes_are_bounded_and_do_not_clear_state(monkeypatch, tmp_path, capsys, status, tags, error, exit_code, expected):
    from li import cli
    state = tmp_path / "managed.json"; state.write_text('{"keep":"prior"}', encoding="utf-8")
    receipt = SimpleNamespace(status=status, tags=tags, error=error)
    calls = []
    monkeypatch.setattr(cli, "MODEL_SET_STATE_PATH", state)
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: type("Controller", (), {
        "unload": lambda _self, *, all, force: calls.append((all, force)) or receipt})())
    assert cli.main(["unload"]) == exit_code
    assert calls == [(False, False)]
    assert state.read_text(encoding="utf-8") == '{"keep":"prior"}'
    rendered = capsys.readouterr()
    assert expected in (rendered.out + rendered.err)


def test_cli_kill_is_guarded_all_unload_alias_and_never_renders_secret_exception(monkeypatch, capsys):
    from li import cli
    calls = []
    real_unload = cli.cmd_unload
    monkeypatch.setattr(cli, "cmd_unload", lambda args: calls.append((args.all, args.force)) or 1)
    monkeypatch.setattr(cli, "cmd_down", lambda _args: (_ for _ in ()).throw(AssertionError("direct down")))
    assert cli.main(["kill", "--force"]) == 1
    assert calls == [(True, True)]

    receipt = SimpleNamespace(status="partial", tags=("left",), error="token=never-render-this")
    monkeypatch.setattr(cli, "cmd_unload", real_unload)
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: type("Controller", (), {
        "unload": lambda _self, *, all, force: receipt})())
    assert cli.main(["unload", "--all"]) == 1
    error = capsys.readouterr().err
    assert "residual=left" in error and "token" not in error.casefold() and "traceback" not in error.casefold()


def _healthy_status_snapshots(monkeypatch, cli, choice, managed, models=(), *, gateway_up=True, gpu=True):
    gpu_value = {"util_pct": 12.0, "util_min": 4.0, "util_max": 20.0, "used_mib": 1024,
                 "total_mib": 16384, "power_w": 51.0, "samples": 3} if gpu else None
    monkeypatch.setattr(cli, "_status_selection_snapshot", lambda: {
        "kind": "ok", "choice": choice, "managed": managed})
    monkeypatch.setattr(cli, "_status_power_snapshot", lambda: {
        "kind": "ok", "daemon": True, "gpu": gpu_value, "models": list(models)})
    monkeypatch.setattr(cli, "_status_gateway_snapshot", lambda: {
        "kind": "ok", "value": {"up": gateway_up, "models": 3, "detail": "test gateway"}})


def test_cli_status_auto_is_friendly_first_and_read_only(monkeypatch, capsys):
    from li import cli
    auto = SimpleNamespace(display_name="Auto - fastest qualified option", route="farm/auto", manual_only=False)
    _healthy_status_snapshots(monkeypatch, cli, auto, SimpleNamespace(kind="missing", tags=()))
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    monkeypatch.setattr(cli.power, "up", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("load")))
    monkeypatch.setattr(cli.power, "down", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unload")))
    assert cli.cmd_status(None) == 0
    output = capsys.readouterr().out.splitlines()
    assert output[0] == "selection: Auto - fastest qualified option"
    assert "mode=Auto; route=farm/auto" in output[1]
    assert "managed: missing" in "\n".join(output)
    assert "resident: nothing" in "\n".join(output)


def test_cli_status_classifies_actual_residency_not_managed_receipt(monkeypatch, capsys):
    from li import cli
    manual = SimpleNamespace(display_name="Manual parallel team", route="farm/parallel", manual_only=True)
    _healthy_status_snapshots(monkeypatch, cli, manual, SimpleNamespace(kind="valid", tags=("managed:latest",)),
                              models=({"name": "managed:latest", "vram_gib": 7.25},
                                      {"name": "unmanaged:latest", "vram_gib": 2.5}))
    monkeypatch.setattr(cli, "_runner_pids", lambda: ("4242",))
    assert cli.cmd_status(None) == 0
    output = capsys.readouterr().out
    assert output.splitlines()[0] == "selection: Manual parallel team"
    assert "mode=manual; route=farm/parallel" in output
    assert "resident: managed:latest (7.25 GiB; managed)" in output
    assert "resident: unmanaged:latest (2.50 GiB; unmanaged)" in output
    assert "tournament RUNNING (pid 4242)" in output


@pytest.mark.parametrize("managed_kind,gateway_up,gpu,pids,exit_code,expected", [
    ("partial", True, True, (), 1, "managed: partial"),
    ("stale", True, True, (), 1, "managed: stale"),
    ("corrupt", True, True, (), 1, "managed: corrupt"),
    ("missing", False, True, (), 1, "gateway: **DOWN**"),
    ("missing", True, False, (), 1, "gpu:     telemetry unavailable"),
    ("missing", True, True, ("88",), 0, "tournament RUNNING (pid 88)"),
])
def test_cli_status_reports_component_failures_without_tracebacks(monkeypatch, capsys, managed_kind, gateway_up, gpu, pids, exit_code, expected):
    from li import cli
    fixed = SimpleNamespace(display_name="General", route="farm/general", manual_only=False)
    _healthy_status_snapshots(monkeypatch, cli, fixed, SimpleNamespace(kind=managed_kind, tags=("claimed",)),
                              gateway_up=gateway_up, gpu=gpu)
    monkeypatch.setattr(cli, "_runner_pids", lambda: pids)
    assert cli.cmd_status(None) == exit_code
    rendered = capsys.readouterr()
    text = rendered.out + rendered.err
    assert expected in text and "traceback" not in text.casefold()


def test_status_uses_one_power_snapshot_and_honors_daemon_down_without_hiding_other_facts(monkeypatch, capsys):
    from li import cli
    calls = []
    fixed = SimpleNamespace(display_name="General", route="farm/general", manual_only=False)
    monkeypatch.setattr(cli, "_status_selection_snapshot", lambda: {
        "kind": "ok", "choice": fixed, "managed": SimpleNamespace(kind="missing", tags=())})
    monkeypatch.setattr(cli.power, "daemon_up", lambda: (_ for _ in ()).throw(AssertionError("second daemon probe")))
    monkeypatch.setattr(cli.power, "status", lambda: calls.append("status") or {
        "daemon": False, "gpu": None, "models": []})
    monkeypatch.setattr(cli, "_status_gateway_snapshot", lambda: {
        "kind": "ok", "value": {"up": True, "models": 3, "detail": "still independently checked"}})
    monkeypatch.setattr(cli, "_runner_pids", lambda: ("99",))
    assert cli.cmd_status(None) == 1
    output = capsys.readouterr().out
    assert calls == ["status"]
    assert "selection: General" in output and "managed: missing" in output
    assert "daemon:  DOWN" in output and "gateway: serving" in output
    assert "tournament RUNNING (pid 99)" in output


@pytest.mark.parametrize("models,exit_code,expected", [
    (({"name": "a", "vram_gib": 1.0}, {"name": "b", "vram_gib": 1.0}), 0,
     "managed residency: complete"),
    (({"name": "a", "vram_gib": 1.0},), 1,
     "managed residency: partial; missing=b"),
    (({"name": "unmanaged", "vram_gib": 1.0},), 1,
     "managed residency: absent; missing=a, b"),
])
def test_status_compares_valid_managed_receipt_to_actual_residency(monkeypatch, capsys, models, exit_code, expected):
    from li import cli
    fixed = SimpleNamespace(display_name="General", route="farm/general", manual_only=False)
    _healthy_status_snapshots(monkeypatch, cli, fixed, SimpleNamespace(kind="valid", tags=("a", "b")), models=models)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    assert cli.cmd_status(None) == exit_code
    assert expected in capsys.readouterr().out


def test_status_rejects_malformed_or_duplicate_runtime_rows_and_gateway_data(monkeypatch, capsys):
    from li import cli
    real_gateway_snapshot = cli._status_gateway_snapshot
    fixed = SimpleNamespace(display_name="General", route="farm/general", manual_only=False)
    _healthy_status_snapshots(monkeypatch, cli, fixed, SimpleNamespace(kind="missing", tags=()),
                              models=({"name": "dup", "vram_gib": 1.0}, {"name": "dup", "vram_gib": 1.0}), gpu=True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    assert cli.cmd_status(None) == 1
    assert "resident: unavailable" in capsys.readouterr().out

    monkeypatch.setattr(cli.power, "gateway", lambda: {"up": True, "models": "three", "detail": []})
    monkeypatch.setattr(cli, "_status_gateway_snapshot", real_gateway_snapshot)
    snapshot = cli._status_gateway_snapshot()
    assert snapshot["kind"] == "unavailable" and snapshot["error"] == "malformed"

    monkeypatch.setattr(cli, "_status_power_snapshot", lambda: {
        "kind": "ok", "daemon": True, "gpu": {"util_pct": "bad"}, "models": []})
    monkeypatch.setattr(cli, "_status_gateway_snapshot", lambda: {
        "kind": "ok", "value": {"up": True, "models": 1, "detail": "valid"}})
    assert cli.cmd_status(None) == 1
    assert "gpu:     telemetry unavailable" in capsys.readouterr().out


def test_cli_project_and_conversation_commands_use_shared_service_without_lifecycle(monkeypatch, capsys):
    from li import cli
    project = SimpleNamespace(id="project-1", name="Friendly project")
    conversation = SimpleNamespace(id="12345678-1234-4123-8123-123456789abc", title="New conversation")
    summary = SimpleNamespace(id=conversation.id, title="New conversation", updated_at="2026-09-04T00:00:00Z",
                              project_name="Friendly project", project_id="project-1", project_status="available",
                              model_name="Best Qwen", model_raw="farm/qwen", model_status="available")
    calls = []
    class Service:
        def project(self, value=None):
            calls.append(("project", value))
            if value == "bad": return SimpleNamespace(kind="refused", project=None, reason="invalid-project")
            return SimpleNamespace(kind="active" if value is None else "selected", project=project, details=())
        def new_conversation(self, title=None):
            calls.append(("new", title)); return SimpleNamespace(kind="selected", conversation=conversation, project=project, details=())
        def conversation_summaries(self):
            calls.append(("list",)); return (summary,)
        def resume(self, value):
            calls.append(("resume", value))
            if value == "partial": return SimpleNamespace(kind="partial", conversation=conversation, project=None,
                                                            model_name=None, details=("project=NOT_CHECKED", "model=NOT_CHECKED"))
            if value == "pointer": return SimpleNamespace(kind="partial", conversation=conversation, project=project,
                                                            model_name="Best Qwen", details=("pointer=NOT_CHECKED",))
            if value == "bad": return SimpleNamespace(kind="refused", conversation=None, project=None, details=("conversation=NOT_CHECKED",))
            return SimpleNamespace(kind="selected", conversation=conversation, project=project, model_name="Best Qwen", details=())
    monkeypatch.setattr(cli, "_operator_service", lambda: Service())
    monkeypatch.setattr(cli.power, "up", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("load")))
    monkeypatch.setattr(cli.power, "down", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unload")))
    parser = cli.build()
    assert parser.parse_args(["project"]).selection is None
    assert parser.parse_args(["new"]).title is None
    assert cli.main(["project"]) == 0
    assert cli.main(["project", "project-1"]) == 0
    assert cli.main(["project", "bad"]) == 2
    assert cli.main(["new"]) == 0
    assert cli.main(["conversations"]) == 0
    assert cli.main(["resume", conversation.id]) == 0
    assert cli.main(["resume", "partial"]) == 1
    assert cli.main(["resume", "pointer"]) == 1
    assert cli.main(["resume", "bad"]) == 2
    rendered = capsys.readouterr()
    assert "Friendly project (project-1)" in rendered.out
    assert "Best Qwen [farm/qwen]" in rendered.out
    assert "project=NOT_CHECKED" in rendered.err and "pointer=NOT_CHECKED" in rendered.err
    assert "traceback" not in (rendered.out + rendered.err).casefold()
    assert calls == [("project", None), ("project", "project-1"), ("project", "bad"), ("new", None),
                     ("list",), ("resume", conversation.id), ("resume", "partial"), ("resume", "pointer"), ("resume", "bad")]


def test_cli_find_renders_only_shared_safe_hits_and_stable_truth_exits(monkeypatch, capsys):
    from li import cli
    hit = SimpleNamespace(path="/safe/project/src/answer.py", sha256="a" * 64, line_start=4, line_end=6,
                          excerpt="durable answer", source="manifest_current")
    secret = SimpleNamespace(path="/safe/project/.env", sha256="b" * 64, line_start=1, line_end=1,
                             excerpt="token=never-render", source="live_current")
    def result(kind="confirmed", truth="CONFIRMED", completeness="CONFIRMED", persistence="CONFIRMED", hits=(hit,), **overrides):
        value = dict(kind=kind, status="confirmed" if hits else "not_checked", truth=truth, qrag_ready=False,
                     qrag_outcome="unavailable", qrag_status="UNAVAILABLE", qrag_truth="NOT_CHECKED",
                     source_chain=("qrag_ready", "manifest_current", "live_current"), qrag_bound={"candidate_cap": 64},
                     manifest_bound={"rows_examined": 4, "truncated": truth == "PARTIAL"},
                     live_bound={"files_examined": 2, "truncated": False}, warnings=("qrag_unavailable",),
                     skipped_count=1, hits=hits, completeness=completeness, truncated=truth == "PARTIAL",
                     persistence=persistence, project_root="/safe/project")
        value.update(overrides); return SimpleNamespace(**value)
    calls = []
    class Service:
        def find(self, description):
            calls.append(description)
            if description == "policy": return result(kind="refused", truth="NOT_CHECKED", completeness="NOT_CHECKED", persistence="NOT_CHECKED", hits=())
            if description == "missing": return result(kind="missing-project", truth="NOT_CHECKED", completeness="NOT_CHECKED", persistence="NOT_CHECKED", hits=())
            if description == "partial": return result(truth="PARTIAL", completeness="PARTIAL", persistence="PARTIAL", hits=(hit,))
            if description == "secret": return result(kind="partial", truth="NOT_CHECKED", completeness="NOT_CHECKED", persistence="NOT_CHECKED", hits=(secret,), skipped_count=2)
            return result()
    monkeypatch.setattr(cli, "_operator_service", lambda: Service())
    monkeypatch.setattr(cli.power, "up", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("load")))
    monkeypatch.setattr(cli.power, "down", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unload")))
    assert cli.build().parse_args(["find", "durable", "answer"]).description == ["durable", "answer"]
    assert cli.main(["find", "durable", "answer"]) == 0
    assert cli.main(["find", "partial"]) == 1
    assert cli.main(["find", "missing"]) == 1
    assert cli.main(["find", "policy"]) == 2
    assert cli.main(["find", "secret"]) == 1
    rendered = capsys.readouterr()
    assert "Q-RAG: ready=False; outcome=unavailable; status=UNAVAILABLE; truth=NOT_CHECKED" in rendered.out
    assert "source_chain: qrag_ready -> manifest_current -> live_current" in rendered.out
    assert 'manifest_bound: {"rows_examined":4,"truncated":false}' in rendered.out
    assert "path=src/answer.py" in rendered.out and "lines=4-6" in rendered.out
    assert "durable answer" in rendered.out and "never-render" not in (rendered.out + rendered.err)
    assert "traceback" not in (rendered.out + rendered.err).casefold()
    assert calls == ["durable answer", "partial", "missing", "policy", "secret"]
