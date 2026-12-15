"""The default terminal model must agree with the operator-selected Qwen 3.8."""
from __future__ import annotations


WINNER_TAG = "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K"
WINNER_CONTEXT = 16384


def test_terminal_reopens_exact_operating_mode(monkeypatch):
    from li import cli
    from li.operator_catalog import operating_choices
    mode = next(choice for choice in operating_choices(cli.RESULTS_PATH) if choice.number == 6)
    monkeypatch.setattr(cli, "_active_model_set", lambda: {
        "route": mode.route, "tags": list(mode.tags), "status": "loaded"})
    assert cli.default_model_context() == (mode.route, 32768)


def test_warm_model_with_correct_context_does_not_reload(monkeypatch):
    from li import cli
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    monkeypatch.setattr(cli.power, "loaded", lambda: [{"name": "warm-model", "context_length": 16384}])
    monkeypatch.setattr(cli.power, "up", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("unnecessary reload")))
    assert cli._PowerLifecyclePort().load("warm-model", num_ctx=16384)["ok"] is True


def test_shell_warms_numbered_route_through_lifecycle_not_as_ollama_tag(monkeypatch):
    from li import cli, tui
    from types import SimpleNamespace
    calls = []
    choice = SimpleNamespace(route="farm/nine", available=True)
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_would_evict", lambda _: None)
    monkeypatch.setattr(cli, "_operator_service", lambda: SimpleNamespace(resolve_result=lambda _: SimpleNamespace(choice=choice)))
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: SimpleNamespace(switch=lambda selected: calls.append(selected) or SimpleNamespace(status="loaded")))
    monkeypatch.setattr(cli.power, "up", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("route is not a model tag")))
    monkeypatch.setattr(tui, "main", lambda *a: 0)
    assert cli.cmd_shell(SimpleNamespace(model="farm/nine", cold=False, num_ctx=16384)) == 0
    assert calls == [choice]


def test_terminal_reopens_the_successfully_loaded_numbered_choice(monkeypatch):
    from li import cli
    from types import SimpleNamespace
    monkeypatch.setattr(cli, "_active_model_set", lambda: {"route": "farm/nine", "tags": ["a", "b"], "status": "loaded"})
    choice = SimpleNamespace(route="farm/nine", tags=("a", "b"), num_ctx=16384, available=True)
    monkeypatch.setattr("li.operator_catalog.operator_choices", lambda _: (choice,))
    assert cli.default_model_context() == ("farm/nine", 16384)


def test_cli_defaults_to_the_admitted_winner_at_its_measured_context(monkeypatch):
    from li import cli
    monkeypatch.setattr(cli, "_active_model_set", lambda: {})

    parsed = cli.build().parse_args(["shell"])

    assert parsed.model == WINNER_TAG
    assert parsed.num_ctx == WINNER_CONTEXT


def test_tui_starts_with_the_same_admitted_winner():
    from li import tui

    assert tui.DEFAULT_MODEL == WINNER_TAG


def test_default_model_prefers_the_operator_selected_qwen38_profile(monkeypatch, tmp_path):
    """The explicit Qwen 3.8 default supersedes the sealed-winner fallback."""
    from li import cli
    import json

    (tmp_path / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json").write_text(json.dumps({
        "candidates": {"current_0": {"tag": "qwen36:q3", "resident_admitted": True},
                       "current_1": {"tag": "qwen38:q2", "resident_admitted": True}},
        "profiles": [
            {"id": "qwen36-q3-16k", "status": "ready", "context": 16384,
             "budget_mib": 13700, "slots": {"worker": "current_0"}},
            {"id": "qwen38-q2-16k", "status": "ready", "context": 16384,
             "budget_mib": 13700, "slots": {"worker": "current_1"}},
        ],
    }))
    (tmp_path / "qwen27b_16k_head_to_head_selection.json").write_text(json.dumps({
        "arms": {"current::qwen36-q3-16k": {"rows": 30},
                 "current::qwen38-q2-16k": {"rows": 30}},
        "winner": {"arm": "current::qwen36-q3-16k", "rows": 30},
    }))
    monkeypatch.setattr(cli, "RESULTS_PATH", tmp_path)
    monkeypatch.setattr(cli, "MODEL_SET_STATE_PATH", tmp_path / "no-active-set.json")

    assert cli.default_model_context() == ("qwen38:q2", 16384)
