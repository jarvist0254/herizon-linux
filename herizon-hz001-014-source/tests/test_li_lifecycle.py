from pathlib import Path
from types import SimpleNamespace


def test_li_creates_lists_and_resumes_durable_conversations(monkeypatch, tmp_path: Path, capsys):
    from li import cli

    monkeypatch.setattr(cli, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")

    assert cli.main(["new", "persistent handoff"]) == 0
    created = capsys.readouterr().out.strip()
    assert created
    assert cli.main(["conversations"]) == 0
    assert "persistent handoff" in capsys.readouterr().out
    assert cli.main(["resume", created]) == 1
    assert "NOT_CHECKED" in capsys.readouterr().err
    assert cli.active_conversation_id() == created


def test_li_parser_exposes_explicit_model_set_controls():
    from li import cli

    assert cli.build().parse_args(["sets"]).cmd == "sets"
    assert cli.build().parse_args(["load", "winner"]).cmd == "load"
    assert cli.build().parse_args(["unload"]).cmd == "unload"
    assert cli.build().parse_args(["kill"]).cmd == "kill"


def test_shell_accepts_the_project_root_used_by_the_pycharm_external_tool():
    """The installed cold PyCharm command must parse without warming a model."""
    from li import cli

    parsed = cli.build().parse_args(["shell", "--cold", "--root", "/workspace/project"])

    assert parsed.root == "/workspace/project"
    assert parsed.cold is True


def test_shell_passes_its_selected_model_and_context_to_the_interactive_ui(monkeypatch):
    """`li shell --model X` must not have the REPL silently revert to a legacy default."""
    from li import cli

    passed = []
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_would_evict", lambda model: None)
    monkeypatch.setattr(cli.power, "up", lambda *args, **kwargs: {"ok": True})
    monkeypatch.setattr("li.tui.main", lambda model, num_ctx, *rest:
                        passed.append((model, num_ctx)) or 0)

    result = cli.cmd_shell(SimpleNamespace(model="qwen36:q3", cold=True, num_ctx=16384))

    assert result == 0
    assert passed == [("qwen36:q3", 16384)]


def test_shell_passes_the_requested_project_root_to_the_interactive_ui(monkeypatch):
    from li import cli

    passed = []
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_would_evict", lambda model: None)
    monkeypatch.setattr("li.tui.main", lambda model, num_ctx, root:
                        passed.append((model, num_ctx, root)) or 0)

    result = cli.cmd_shell(SimpleNamespace(model="qwen36:q3", cold=True, num_ctx=16384,
                                            root="/workspace/project"))

    assert result == 0
    assert passed == [("qwen36:q3", 16384, "/workspace/project")]


def test_kill_is_the_tournament_guarded_all_unload_compatibility_alias(monkeypatch, tmp_path: Path):
    from li import cli

    state = tmp_path / "active_model_set.json"
    state.write_text('{"tags":["winner"]}', encoding="utf-8")
    calls = []
    monkeypatch.setattr(cli, "MODEL_SET_STATE_PATH", state)
    monkeypatch.setattr(cli, "cmd_unload", lambda args: calls.append((args.all, args.force)) or 0,
                        raising=False)

    result = cli.cmd_kill(SimpleNamespace(force=False))

    assert result == 0
    assert calls == [(True, False)]
    assert state.read_text(encoding="utf-8") == '{"tags":["winner"]}'
