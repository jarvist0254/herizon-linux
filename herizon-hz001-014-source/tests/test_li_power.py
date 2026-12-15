"""Tests for `li`'s GPU power control and its guard.

The guard is the load-bearing part: this UI and the tournament share one 16 GiB
card, and evicting a model mid-cell does not merely slow a benchmark, it changes
what that cell measured after the fact.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from li import cli, power                                   # noqa: E402


def test_gpu_sampler_retains_actual_free_memory(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(power.subprocess, "run", lambda *args, **kwargs:
                        SimpleNamespace(stdout="2, 14700, 16303, 50, 1295\n"))
    assert power._gpu_once()["free_mib"] == 1295


@pytest.fixture(autouse=True)
def isolated_parser_default(monkeypatch, tmp_path):
    # These tests exercise the raw-model power API. A user's persisted farm
    # selection must not redirect them into real lifecycle transactions.
    monkeypatch.setattr(cli, "default_model_context", lambda: ("isolated-test-model", 8192))
    monkeypatch.setattr(cli, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(cli, "MODEL_SET_STATE_PATH", tmp_path / "active_model_set.json")


def test_gpu_returns_empty_not_zeros_when_unavailable(monkeypatch):
    """A zero here reads as "the card is idle", which is the wrong conclusion.
    Absence must look like absence."""
    def boom(*a, **k):
        raise OSError("no nvidia-smi")
    monkeypatch.setattr(power.subprocess, "run", boom)
    assert power.gpu() == {}


def test_runner_pids_does_not_match_the_matcher(monkeypatch):
    """`pgrep -f` matches the command doing the matching; this must not (SPEC 91)."""
    fake = ("  PID CMD\n"
            "  111 python3 -m farm.bench.runner --arms every\n"
            "  222 awk /farm.bench.runner/\n"
            "  333 grep farm.bench.runner\n")
    monkeypatch.setattr(
        cli.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=fake, stderr=""))
    assert cli._runner_pids() == ["111"]


def test_runner_pids_recognizes_the_current_tournament_launcher(monkeypatch):
    from li import power

    fake = "  3662 python3 scripts/run_current_model_tournament.py --tasks all\n"
    monkeypatch.setattr(power._sp, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=fake, stderr=""))

    assert power.runner_pids() == ["3662"]


def test_down_refuses_while_a_tournament_runs(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["999"])
    called = {"down": False}
    monkeypatch.setattr(cli.power, "down",
                        lambda: called.__setitem__("down", True))
    ns = cli.build().parse_args(["down"])
    rc = cli.cmd_down(ns)
    assert rc == 2, "must refuse"
    assert called["down"] is False, "must not evict anything"
    assert "refusing" in capsys.readouterr().err


def test_down_proceeds_with_force(monkeypatch):
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["999"])
    monkeypatch.setattr(cli.power, "down", lambda: {
        "unloaded": ["m"], "still_loaded": [], "freed_mib": 100,
        "before": {"used_mib": 100}, "after": {"used_mib": 0}})
    assert cli.cmd_down(cli.build().parse_args(["down", "--force"])) == 0


def test_down_with_no_tournament_needs_no_force(monkeypatch):
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: [])
    monkeypatch.setattr(cli.power, "down", lambda: {
        "unloaded": ["m"], "still_loaded": [], "freed_mib": 10,
        "before": {"used_mib": 10}, "after": {"used_mib": 0}})
    assert cli.cmd_down(cli.build().parse_args(["down"])) == 0


def test_legacy_down_records_stop_intent_under_shared_lease(monkeypatch):
    import sqlite3
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: [])
    cli.MODEL_SET_STATE_PATH.write_text("previous managed intent", encoding="utf-8")
    def down():
        assert not cli.MODEL_SET_STATE_PATH.exists()
        lock = sqlite3.connect(str(cli.MODEL_SET_STATE_PATH) + ".lifecycle-lock.sqlite3", timeout=0)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                lock.execute("BEGIN IMMEDIATE")
        finally: lock.close()
        return {"unloaded": [], "still_loaded": []}
    monkeypatch.setattr(cli.power, "down", down)
    assert cli.cmd_down(cli.build().parse_args(["down"])) == 0


def test_up_fails_loudly_when_nothing_becomes_resident(monkeypatch, capsys):
    """The first version of `up` EVICTED the model and reported success."""
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    # Stub the evict guard: without this the test reads REAL process state and
    # fails whenever a tournament happens to be running, which is a test that
    # depends on the machine rather than the code.
    monkeypatch.setattr(cli, "_would_evict", lambda m: None)
    monkeypatch.setattr(cli.power, "up", lambda *a, **k: {
        "model": "m", "load_s": 1.0, "before": {"used_mib": 5000},
        "after": {"used_mib": 800}, "loaded": [], "ok": False})
    rc = cli.cmd_up(cli.build().parse_args(["up"]))
    assert rc == 1
    assert "did NOT leave the model resident" in capsys.readouterr().err


def test_down_reports_what_it_failed_to_free(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: [])
    monkeypatch.setattr(cli.power, "down", lambda: {
        "unloaded": [], "still_loaded": ["stuck"], "freed_mib": 0,
        "before": {"used_mib": 100}, "after": {"used_mib": 100}})
    assert cli.cmd_down(cli.build().parse_args(["down"])) == 1
    assert "STILL RESIDENT" in capsys.readouterr().err


def test_bare_li_defaults_to_the_interactive_shell():
    assert cli.build().parse_args(["shell"]).fn is cli.cmd_shell


def test_ask_root_defaults_to_the_caller_s_directory():
    """`li ask` answers from where you are standing.

    The launcher used to `cd` into the farm first, which made this default
    resolve to the farm from everywhere -- the feature was inert. The launcher
    now sets PYTHONPATH instead of moving the caller.
    """
    ns = cli.build().parse_args(["ask", "q"])
    assert ns.root == ".", "must default to the caller's cwd, not the farm"


def test_launcher_does_not_cd_into_the_farm():
    launcher = Path.home() / ".local/bin/li"
    if not launcher.exists():
        return
    body = launcher.read_text()
    assert 'cd "$FARM"' not in body, \
        "cd-ing into the farm defeats `li ask --root .`"
    assert "PYTHONPATH" in body


# -- the warm-up guard --------------------------------------------------
def test_warmup_is_free_when_no_tournament_runs(monkeypatch):
    monkeypatch.setattr(cli, "_runner_pids", lambda: [])
    monkeypatch.setattr(cli.power, "loaded", lambda: [])
    assert cli._would_evict("qwen3.5:4b") is None


def test_warmup_is_free_when_the_model_is_already_resident(monkeypatch):
    """Warming something already loaded costs nothing and disturbs nobody."""
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["1"])
    monkeypatch.setattr(cli.power, "loaded",
                        lambda: [{"name": "qwen3.5:4b"}])
    assert cli._would_evict("qwen3.5:4b") is None


def test_warmup_is_refused_when_it_could_evict(monkeypatch):
    """Measured on this box: the tournament held coder-14b at 12,709 MiB with
    3,287 MiB free — warming a 3.5 GB model does not fit, so Ollama would evict
    the 14B mid-cell and the cell would record an ordinary-looking failure."""
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["724578"])
    monkeypatch.setattr(cli.power, "loaded",
                        lambda: [{"name": "qwen2.5-coder:14b-instruct-q4_K_M"}])
    why = cli._would_evict("qwen3.5:4b")
    assert why and "could evict" in why and "qwen2.5-coder" in why


def test_up_refuses_rather_than_evicting(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_would_evict", lambda m: "it would evict X")
    called = {"up": False}
    monkeypatch.setattr(cli.power, "up",
                        lambda *a, **k: called.__setitem__("up", True))
    assert cli.cmd_up(cli.build().parse_args(["up"])) == 2
    assert called["up"] is False, "must not load anything"
    assert "refusing" in capsys.readouterr().err


def test_up_proceeds_with_force(monkeypatch):
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_would_evict", lambda m: "it would evict X")
    monkeypatch.setattr(cli.power, "up", lambda *a, **k: {
        "model": "m", "load_s": 1.0, "before": {"used_mib": 0},
        "after": {"used_mib": 100}, "loaded": ["m"], "ok": True})
    assert cli.cmd_up(cli.build().parse_args(["up", "--force"])) == 0


def test_tui_and_cli_answer_from_the_same_tree():
    """`li ask` and the interactive `ask` are the same command wearing two faces.

    They answered from different trees: `li ask` from where you stood, the
    interactive one from the farm — whatever project you had opened the terminal
    in. Both now follow the caller's directory.
    """
    src = (Path(__file__).resolve().parents[1] / "li/tui.py").read_text()
    assert "if root else Path.cwd()" in src, \
        "the interactive ask must use the caller unless an explicit project root was requested"
    assert "index_root = ROOT" not in src


def test_tui_handles_the_oversized_tree_refusal():
    """Refusing must be caught and explained, not raised through the REPL."""
    src = (Path(__file__).resolve().parents[1] / "li/tui.py").read_text()
    assert "except TreeTooLarge" in src
    assert "index <path>" in src, "the TUI must offer the TUI-shaped fix"


# -- error paths --------------------------------------------------------
def test_ask_rejects_a_nonexistent_root(capsys):
    """A typo'd path must not be answered as "your codebase doesn't cover this".

    All three of these used to print "The retrieved excerpts do not answer this."
    and exit 0 — a retrieval failure wearing the shape of a substantive negative,
    which is the one answer a user might act on.
    """
    rc = cli.cmd_ask(cli.build().parse_args(["ask", "q", "--root", "/does/not/exist"]))
    assert rc == 2
    assert "no such directory" in capsys.readouterr().err


def test_ask_rejects_a_file_as_root(tmp_path, capsys):
    f = tmp_path / "a.py"
    f.write_text("x")
    rc = cli.cmd_ask(cli.build().parse_args(["ask", "q", "--root", str(f)]))
    assert rc == 2
    assert "not a directory" in capsys.readouterr().err


def test_ask_reports_an_empty_index_as_empty(tmp_path, monkeypatch, capsys):
    """"Nothing was indexed" and "nothing was relevant" need different fixes."""
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    (tmp_path / "notes.bin").write_bytes(b"\x00")      # no indexable suffix
    rc = cli.cmd_ask(cli.build().parse_args(["ask", "q", "--root", str(tmp_path)]))
    assert rc == 2
    assert "indexed 0 files" in capsys.readouterr().err


def test_options_are_accepted_after_the_subcommand():
    """`li ask "..." --model X` is the natural form; it used to be rejected."""
    ns = cli.build().parse_args(["ask", "q", "--model", "m:1b"])
    assert ns.model == "m:1b"
    ns2 = cli.build().parse_args(["status", "--num-ctx", "4096"])
    assert ns2.num_ctx == 4096


# -- cooperative model selection ---------------------------------------
def test_cooperative_uses_the_requested_model_when_nothing_is_at_risk(monkeypatch):
    monkeypatch.setattr(cli, "_would_evict", lambda m: None)
    assert cli._cooperative_model("qwen3.5:4b") == ("qwen3.5:4b", None)


def test_cooperative_substitutes_the_resident_model(monkeypatch):
    """`ask` and `chat` load models directly, bypassing admission — exactly as
    the warm-up did. Refusing for the tournament's 24 hours would make the tool
    useless, so it answers with whatever is already loaded instead."""
    monkeypatch.setattr(cli, "_would_evict", lambda m: "would evict")
    monkeypatch.setattr(cli.power, "loaded", lambda: [
        {"name": "small:1b", "size_vram": 1_000_000_000},
        {"name": "coder:7b", "size_vram": 5_000_000_000},
    ])
    pick, note = cli._cooperative_model("qwen3.5:4b")
    assert pick == "coder:7b", "must prefer the largest resident model"
    assert note and "instead of qwen3.5:4b" in note


def test_cooperative_loads_normally_when_nothing_is_resident(monkeypatch):
    """Nothing loaded means nothing to evict."""
    monkeypatch.setattr(cli, "_would_evict", lambda m: "would evict")
    monkeypatch.setattr(cli.power, "loaded", lambda: [])
    assert cli._cooperative_model("qwen3.5:4b") == ("qwen3.5:4b", None)


def test_ask_and_chat_are_guarded_not_just_up():
    """The guard covered `up` and the warm-up only — the two commands nobody
    runs by accident — while `ask` and `chat` went unguarded."""
    cli_src = (Path(__file__).resolve().parents[1] / "li/cli.py").read_text()
    tui_src = (Path(__file__).resolve().parents[1] / "li/tui.py").read_text()
    assert cli_src.count("_cooperative_model") >= 2
    assert tui_src.count("_cooperative_model") >= 2, "both ask and chat in the TUI"


def test_tui_help_matches_the_actual_index_default():
    """The help table said `index` defaults to "the farm repo" for two iterations
    after the default became the caller's directory. A tool whose help
    contradicts the tool is worse than a tool with no help: it is trusted."""
    src = (Path(__file__).resolve().parents[1] / "li/tui.py").read_text()
    assert "if root else Path.cwd()" in src
    assert "default: the farm repo" not in src, \
        "help text must track the behaviour it documents"


def test_a_substituted_model_s_refusal_is_never_ambiguous():
    """A refusal from a SUBSTITUTED model reads identically to "your codebase
    does not cover this" — the one answer a user acts on (SPEC 112). Both the
    CLI and the TUI must say which model refused and why it was chosen."""
    root = Path(__file__).resolve().parents[1]
    for f in ("li/cli.py", "li/tui.py"):
        src = (root / f).read_text()
        assert "substituted for" in src, f"{f} must label a substituted refusal"


def test_down_refuses_without_prompting_when_not_interactive(monkeypatch, capsys):
    """Scripts and pipes must get a clean refusal, never a hanging prompt."""
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["999"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    called = {"down": False, "input": False}
    monkeypatch.setattr(cli.power, "down",
                        lambda: called.__setitem__("down", True))
    monkeypatch.setattr("builtins.input",
                        lambda *a: called.__setitem__("input", True))
    assert cli.cmd_down(cli.build().parse_args(["down"])) == 2
    assert called == {"down": False, "input": False}
    assert "--force" in capsys.readouterr().err


def test_down_offers_force_when_a_human_is_present(monkeypatch):
    """An ICON has no command line. Telling a desktop user to "re-run with
    --force" names a remedy unreachable from the path that hit the refusal."""
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["999"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: "y")
    monkeypatch.setattr(cli.power, "down", lambda: {
        "unloaded": ["m"], "still_loaded": [], "freed_mib": 1,
        "before": {"used_mib": 1}, "after": {"used_mib": 0}})
    assert cli.cmd_down(cli.build().parse_args(["down"])) == 0


def test_down_declined_at_the_prompt_evicts_nothing(monkeypatch):
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["999"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    called = {"down": False}
    monkeypatch.setattr(cli.power, "down",
                        lambda: called.__setitem__("down", True))
    assert cli.cmd_down(cli.build().parse_args(["down"])) == 2
    assert called["down"] is False


# --------------------------------------------------------------------------
# `current_cell()` — the fact that reconciles a low GPU reading with a healthy
# run (SPEC 185/186). Parsed from the runner's own log line.
# --------------------------------------------------------------------------
def test_current_cell_parses_the_grid_line(tmp_path, monkeypatch):
    from li import power
    root = tmp_path
    (root / "logs").mkdir()
    (root / "logs" / "full_grid.log").write_text(
        "[121/1189] 25|c-01-implement-to-spec|r1|c16384|dirty (timeout 315s)\n"
        "[122/1189] 19-TDR|d-03-config-env-failure|r1|c16384|dirty (timeout 315s)\n")
    monkeypatch.setattr(power, "__file__", str(root / "li" / "power.py"))
    (root / "li").mkdir()
    cell = power.current_cell()
    assert cell["arm"] == "19-TDR", "must read the LAST line, not the first"
    assert cell["task"] == "d-03-config-env-failure"
    assert (cell["done"], cell["total"]) == (122, 1189)


def test_current_cell_is_empty_without_a_log(tmp_path, monkeypatch):
    """A status command that dies because a log is missing is worse than one
    that omits a line."""
    from li import power
    (tmp_path / "li").mkdir()
    monkeypatch.setattr(power, "__file__", str(tmp_path / "li" / "power.py"))
    assert power.current_cell() == {}


def test_offload_markers_cover_the_moe_actually_used():
    from li import power
    assert any(k in "qwen3:30b-a3b" for k in power.OFFLOAD_MARKERS), (
        "the marker set must match the MoE this box actually runs, or the "
        "'low GPU is expected' note never fires when it is needed")


# --------------------------------------------------------------------------
# The gateway probe asks the service, it does not look for a process (SPEC 187).
# --------------------------------------------------------------------------
def test_gateway_reports_down_on_a_dead_port():
    """A closed port must report DOWN quickly, not raise and not hang."""
    import time
    from li import power
    t0 = time.time()
    g = power.gateway(port=59999, timeout=2.0)   # nothing listens here
    assert g["up"] is False
    assert g["models"] is None
    assert "59999" in g["detail"], "the failure must name the port it tried"
    assert time.time() - t0 < 8, "a dead gateway must not hang the status command"


def test_gateway_probe_asks_rather_than_greps_for_a_process():
    """Regression on the standard, not the value: a process can be alive and not
    serving, so `up` must come from a response. Asserted by pointing the probe at
    a port with no listener while this very process is running -- a process-based
    check would report up."""
    from li import power
    assert power.gateway(port=59998, timeout=1.5)["up"] is False


def test_gateway_probe_uses_supervisor_bearer_without_exposing_it(monkeypatch, tmp_path):
    from li import power

    token_path = tmp_path / "gateway.token"
    token_path.write_text("private-local-token")
    monkeypatch.setenv("LOCAL_AI_GATEWAY_TOKEN_PATH", str(token_path))
    requests = []

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self.payload

    def urlopen(request, timeout):
        requests.append((request, timeout))
        payload = b'{"ok": true, "recipes_available": 2}' if request.full_url.endswith("/health") else b'{"data": [{}, {}]}'
        return Response(payload)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    result = power.gateway(port=8077)

    assert result == {"up": True, "models": 2, "advertised": 2, "detail": "port 8077"}
    assert [request.get_header("Authorization") for request, _timeout in requests] == [
        "Bearer private-local-token", "Bearer private-local-token"
    ]
    assert "private-local-token" not in repr(result)


def test_gateway_authorization_header_reads_supervisor_token(monkeypatch, tmp_path):
    from li import power

    token_path = tmp_path / "gateway.token"
    token_path.write_text("private-local-token")
    monkeypatch.setenv("LOCAL_AI_GATEWAY_TOKEN_PATH", str(token_path))

    assert power.gateway_authorization_header() == {
        "Authorization": "Bearer private-local-token"}


def test_current_cell_skips_trailing_notices(tmp_path, monkeypatch):
    """The runner interleaves notices. Parsing only the last line made the cell
    vanish from `li status` whenever a retry was in progress (SPEC 196)."""
    from li import power
    (tmp_path / "li").mkdir()
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "full_grid.log").write_text(
        "[168/1189] 23-TDR|ops.log_triage|r1|c16384|dirty (timeout 315s)\n"
        "[169/1189] 23-TDR|ops.metrics_triage|r1|c16384|dirty (timeout 315s)\n"
        "      overflow at 16384 -> retrying at 32768\n")
    monkeypatch.setattr(power, "__file__", str(tmp_path / "li" / "power.py"))
    cell = power.current_cell()
    assert cell.get("arm") == "23-TDR", "a trailing notice must not hide the cell"
    assert cell.get("done") == 169, "the MOST RECENT cell line wins, not the first"


def test_current_cell_survives_a_log_with_no_cell_lines(tmp_path, monkeypatch):
    """Degrade to no arm rather than raising: a status command must still print."""
    from li import power
    (tmp_path / "li").mkdir()
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "full_grid.log").write_text("starting up\nno cells yet\n")
    monkeypatch.setattr(power, "__file__", str(tmp_path / "li" / "power.py"))
    cell = power.current_cell()
    assert cell.get("arm") is None
    assert cell.get("line"), "the raw line is still returned for display"


def test_loaded_windows_an_empty_reading_only_when_a_runner_is_live():
    """SPEC 235: an empty /api/ps reading is ambiguous only while models cycle.

    The grid releases one model before loading the next, so a single sample can
    land in that gap. §143, §202, §220 and §234 were all this same mistake at
    four different sample sites, each fixed locally. The window belongs in the
    primitive so callers inherit it.

    It must cost nothing when it cannot help: a non-empty reading returns at
    once, and on an idle box empty is the truth, so `li status` must not stall.
    """
    import time
    from li import power

    api, pids = power._api, power.runner_pids
    try:
        power._api = lambda *a, **k: {"models": []}

        power.runner_pids = lambda: []                 # idle box: empty is true
        t0 = time.monotonic()
        assert power.loaded() == []
        assert time.monotonic() - t0 < 0.5, "stalled on an idle box"

        power.runner_pids = lambda: ["1"]              # cycling: empty is suspect
        t0 = time.monotonic()
        assert power.loaded(settle_s=1.0) == []
        assert time.monotonic() - t0 >= 0.9, "gave up without waiting out the gap"

        t0 = time.monotonic()                          # explicit instant honoured
        assert power.loaded(settle_s=0) == []
        assert time.monotonic() - t0 < 0.5

        power._api = lambda *a, **k: {"models": [{"name": "m"}]}
        t0 = time.monotonic()                          # non-empty never waits
        assert len(power.loaded()) == 1
        assert time.monotonic() - t0 < 0.5, "waited despite a usable reading"
    finally:
        power._api, power.runner_pids = api, pids


def test_down_reports_what_it_freed_not_what_it_asked_for(monkeypatch):
    """SPEC 251: `power.down` is what the shutdown icon runs, and had no test.

    Every `cmd_down` test stubs `power.down`, so the decision layer was covered
    and the function that actually evicts was not. Its docstring makes a specific
    claim — "reports what it actually freed rather than asserting success" — and
    that claim is the thing worth pinning: a model that refuses to leave must
    appear in `still_loaded`, never in `unloaded`.
    """
    from li import power

    residency = {"models": [{"name": "a"}, {"name": "stuck"}]}
    calls = []
    monkeypatch.setattr(power, "_api",
                        lambda path, *a, **k: calls.append(path) or {})
    monkeypatch.setattr(power, "loaded", lambda *a, **k: residency["models"])
    monkeypatch.setattr(power.time, "sleep", lambda _s: None)
    gpus = iter([{"used_mib": 9000}, {"used_mib": 1000}])
    monkeypatch.setattr(power, "gpu", lambda *a, **k: next(gpus))

    def _evict_one_only(_s):
        residency["models"] = [{"name": "stuck"}]
    monkeypatch.setattr(power.time, "sleep", _evict_one_only)

    out = power.down()
    assert out["unloaded"] == ["a"], "only the model that actually left may be claimed"
    assert out["still_loaded"] == ["stuck"], "a model that stayed must be reported"
    assert out["freed_mib"] == 8000, "freed is measured before-minus-after, not assumed"
    assert calls, "it must actually ask the daemon to release"


def test_down_waits_rather_than_reporting_the_request(monkeypatch):
    """Eviction is asynchronous: a single read right after the request is the
    §143/§220 instantaneous-sample mistake, and this function is where that
    lesson is encoded. It must re-read until the card gives the memory back."""
    from li import power

    state = {"models": [{"name": "slow"}], "reads": 0}

    def _loaded(*_a, **_k):
        state["reads"] += 1
        if state["reads"] > 3:          # leaves only after several polls
            state["models"] = []
        return state["models"]

    monkeypatch.setattr(power, "_api", lambda *a, **k: {})
    monkeypatch.setattr(power, "loaded", _loaded)
    monkeypatch.setattr(power.time, "sleep", lambda _s: None)
    monkeypatch.setattr(power, "gpu", lambda *a, **k: {"used_mib": 0})

    out = power.down()
    assert out["still_loaded"] == [], "it gave up before the card released"
    assert state["reads"] > 2, "it reported the request instead of waiting for the result"


def test_down_can_release_only_the_named_managed_models(monkeypatch):
    from li import power

    residency = {"models": [{"name": "managed"}, {"name": "unmanaged"}]}
    released = []
    monkeypatch.setattr(power, "loaded", lambda *a, **k: residency["models"])
    monkeypatch.setattr(power, "gpu", lambda *a, **k: {"used_mib": 0})
    monkeypatch.setattr(power.time, "sleep", lambda _s: None)

    def _api(_path, body, **_kwargs):
        released.append(body["model"])
        residency["models"] = [{"name": "unmanaged"}]
        return {}
    monkeypatch.setattr(power, "_api", _api)

    out = power.down(models=("managed",))

    assert released == ["managed"]
    assert out["unloaded"] == ["managed"]
    assert out["still_loaded"] == ["unmanaged"]


def test_up_never_sends_the_payload_that_evicted(monkeypatch):
    """SPEC 252: `power.up` records the bug that made it power the model OFF.

    An earlier version sent `prompt: ""` with `num_predict: 0`; Ollama read that
    as an eviction, VRAM fell 4,637 MiB, `/api/ps` came back empty — and the
    function reported success. The comment describing that is the only thing
    holding the payload shape in place, and a comment is not a check.
    """
    from li import power

    sent = {}
    monkeypatch.setattr(power, "_api",
                        lambda path, payload=None, **k: sent.update(payload or {}) or {})
    monkeypatch.setattr(power, "loaded", lambda *a, **k: [{"name": "m:tag"}])
    monkeypatch.setattr(power, "gpu", lambda *a, **k: {"used_mib": 1})
    monkeypatch.setattr(power.time, "sleep", lambda _s: None)

    power.up("m:tag")
    assert "prompt" not in sent, "an empty prompt is how this evicted instead of loading"
    assert (sent.get("options") or {}).get("num_predict") != 0, \
        "num_predict=0 is the other half of the eviction payload"
    assert sent.get("keep_alive"), "a load with no keep_alive does not stay resident"


def test_up_reports_failure_when_nothing_becomes_resident(monkeypatch):
    """The recorded failure REPORTED SUCCESS, so `ok` must come from residency."""
    from li import power

    monkeypatch.setattr(power, "_api", lambda *a, **k: {})
    monkeypatch.setattr(power, "loaded", lambda *a, **k: [])      # nothing loads
    monkeypatch.setattr(power, "gpu", lambda *a, **k: {"used_mib": 0})
    monkeypatch.setattr(power.time, "sleep", lambda _s: None)

    out = power.up("m:tag")
    assert out["ok"] is False, "an empty card must not read as a successful load"
    assert out["loaded"] == []


def _fake_nvsmi(monkeypatch, line):
    """Drive farm.telemetry's parser with one crafted nvidia-smi line."""
    import subprocess as _sp
    from farm import telemetry

    monkeypatch.setattr(telemetry, "NVSMI", "/fake/nvidia-smi", raising=False)

    class _R:
        stdout = line + "\n"
    monkeypatch.setattr(telemetry.subprocess, "run", lambda *a, **k: _R())
    return telemetry


def test_unsupported_power_is_none_never_a_number(monkeypatch):
    """SPEC 254: the deepest measurement primitive had no test.

    `_gpu_sample_full` parses nvidia-smi and its docstring states the rule that
    matters: cards without a power sensor report `[N/A]`, and inventing a watt
    there "would silently corrupt S/Wh, which decides the always-on-daemon
    winner". S/Wh is a published Pareto axis; a 0.0 here would read as infinite
    efficiency rather than as absence. Nothing checked it.
    """
    for missing in ("[N/A]", "[Not Supported]", "N/A"):
        for mp in (monkeypatch,):
            with mp.context() as m:
                t = _fake_nvsmi(m, f"4096, 12207, 37, {missing}")
                used, free, util, power = t._gpu_sample_full()
                assert (used, free, util) == (4096, 12207, 37)
                assert power is None, f"{missing!r} must be absence, not a number"
                assert power != 0.0


def test_power_and_memory_come_from_one_sample(monkeypatch):
    """A real reading parses, and the four values come from the SAME line —
    the docstring's other claim, which exists because a second subprocess per
    sample would double the sampler's own CPU cost, and CPU is a scored axis."""
    with monkeypatch.context() as m:
        t = _fake_nvsmi(m, "5000.4, 11000.9, 88, 213.75")
        used, free, util, power = t._gpu_sample_full()
        assert (used, free, util) == (5000, 11000, 88), "nounits values truncate, not round"
        assert power == 213.75

    with monkeypatch.context() as m:      # power column absent entirely
        t = _fake_nvsmi(m, "1, 2, 3")
        assert t._gpu_sample_full()[3] is None


# --- desktop shortcut argument quoting (SPEC 292) -------------------------------
#
# The installer wraps its inner command in [char]34, so a double quote inside that
# command nests quotes inside quotes. wsl.exe then collapses them and bash receives
#
#     read -n1 -r -p [enter] to close
#
# which takes `[enter]` as the entire prompt and `to`/`close` as variable NAMES to
# read into. The icon still pauses, so the failure is invisible from the outside --
# it just stops saying what it is waiting for. Confirmed by printing
# $BASH_EXECUTION_STRING through a real CreateProcess launch.
#
# Tested on the INSTALLER, not on the .lnk: the shortcut lives on the Windows
# desktop, outside the repo, and a test that reads it would pass or fail on which
# machine it ran. The installer is what decides the string.

_ICON_PS1 = pathlib.Path(__file__).resolve().parents[1] / "scripts/install_desktop_icon.ps1"


def test_installer_defines_native_and_named_fallback_shortcuts():
    source = _ICON_PS1.read_text()
    assert "New-Shortcut 'local_intelligence.lnk' $ApplicationPath ''" in source
    assert "New-Shortcut 'local_intelligence (terminal fallback).lnk'" in source
    assert "New-Shortcut 'local_intelligence (browser console fallback).lnk'" in source


def test_the_pause_prompt_survives_intact():
    source = _ICON_PS1.read_text()
    assert "read -n1 -r -p ''[enter] to close''" in source


def test_primary_shortcut_is_native_and_terminal_fallback_starts_cold():
    source = _ICON_PS1.read_text()
    assert "New-Shortcut 'local_intelligence.lnk' $ApplicationPath ''" in source
    assert "li shell --cold" in source
    assert "li down" not in source


# --- the settle window guards two failures, not one (SPEC 306) -----------------
#
# `loaded()` re-polls an empty reading while a runner is live, and the reason on
# record is that an empty reading is AMBIGUOUS mid-cycle (§143/§202/§220/§234).
# §305 supplies a second, independent reason discovered a month later: an empty
# reading during a live runner means the tournament just evicted, and a cold load
# of a >=4B model into a just-emptied card kills llama-server 43.8% of the time
# against 6.8% warm (z=+6.05, p=1.4e-09).
#
# So `_cooperative_model` must not read residency with the window disabled. Every
# existing test covers `loaded()` itself; none covers the CALL SITE, and a later
# `settle_s=0` "for speed" would pass all of them while turning `li ask` into the
# thing that crashes the daemon.

def test_cooperative_model_does_not_disable_the_settle_window(monkeypatch):
    from li import cli, power
    seen: list[dict] = []

    def _spy(*args, **kwargs):
        seen.append({"args": args, "kwargs": kwargs})
        return [{"name": "resident:4b", "size_vram": 4_000_000_000}]

    monkeypatch.setattr(cli, "_would_evict", lambda m: "a tournament is running")
    monkeypatch.setattr(power, "loaded", _spy)
    pick, note = cli._cooperative_model("qwen3.5:4b")

    assert pick == "resident:4b" and note
    assert seen, "_cooperative_model did not consult residency at all"
    for call in seen:
        passed = dict(zip(("settle_s",), call["args"]))
        passed.update(call["kwargs"])
        assert passed.get("settle_s", None) != 0, (
            "residency read with the settle window off: an empty reading here is "
            "the moment right after an eviction, which is exactly when a cold load "
            "kills the server (SPEC 305)")


# --- an uncited answer from a SUBSTITUTED model (SPEC 345) ---------------------
#
# §306's cooperative policy answers with whatever is already resident rather than
# evicting a tournament's model. Measured end to end: `qwen3:4b`, standing in for
# `qwen3.5:4b`, retrieved the right four files and emitted no `[file:line-line]`
# refs at all — it narrated its reasoning instead. The answer layer correctly said
# "no citations", which reads as "the excerpts did not support this".
#
# The REFUSAL case already carries this disclaimer (§112). The UNCITED case is the
# commoner one and carried nothing, so the two indistinguishable situations —
# "your codebase does not cover this" and "the stand-in does not cite" — printed
# the same thing.

def test_uncited_answer_from_a_substitute_says_so(monkeypatch, capsys):
    from li import cli

    class _Res:
        text = "an answer with no refs"
        citations: list = []
        refused = False
        widened: list = []
        rejected: list = []
        hits = 8
        kept = 4

    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_cooperative_model",
                        lambda m: ("resident:4b", "using the resident resident:4b"))
    import li.rag.index as _ix
    monkeypatch.setattr(_ix.Index, "cached",
                        classmethod(lambda cls, root, **kw: (type("I", (), {"n": 5})(), True)))
    monkeypatch.setattr("li.rag.answer.answer", lambda *a, **k: _Res())

    args = type("A", (), {"question": "q", "root": ".", "refresh": False,
                          "max_files": None, "model": "wanted:4b", "verbose": False})()
    cli.cmd_ask(args)
    err = capsys.readouterr().err
    assert "answered without citations" in err, err
    assert "not evidence that the excerpts lacked the answer" in err, err


def test_the_disclaimer_is_absent_when_no_substitution_happened(monkeypatch, capsys):
    # Without a substitution the ambiguity does not exist, and printing the
    # caveat anyway would train the reader to skip it.
    from li import cli

    class _Res:
        text = "x"
        citations: list = []
        refused = False
        widened: list = []
        rejected: list = []
        hits = 8
        kept = 4

    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_cooperative_model", lambda m: (m, None))
    import li.rag.index as _ix
    monkeypatch.setattr(_ix.Index, "cached",
                        classmethod(lambda cls, root, **kw: (type("I", (), {"n": 5})(), True)))
    monkeypatch.setattr("li.rag.answer.answer", lambda *a, **k: _Res())
    args = type("A", (), {"question": "q", "root": ".", "refresh": False,
                          "max_files": None, "model": "m", "verbose": False})()
    cli.cmd_ask(args)
    assert "answered without citations" not in capsys.readouterr().err


def test_both_entry_points_carry_the_substitution_caveat():
    """§345 fixed cli.py and left tui.py — the interactive one the brief names.

    Checked as SOURCE rather than behaviour because the TUI's loop needs a live
    console; the property that matters is that neither entry point presents an
    uncited answer from a stand-in without saying it is a stand-in.
    """
    root = pathlib.Path(__file__).resolve().parents[1]
    cli_src = (root / "li/cli.py").read_text()
    tui_src = (root / "li/tui.py").read_text()
    for name, src in (("cli", cli_src), ("tui", tui_src)):
        assert "not evidence" in src, f"{name} has no uncited-substitute caveat"
        # and it must be CONDITIONAL on a substitution having happened
        assert "if note" in src or "and note" in src, \
            f"{name} prints the caveat unconditionally"


def test_cold_banner_names_the_stand_in_it_will_actually_use(monkeypatch, capsys):
    """SPEC 368: the banner must not promise a load that never happens.

    Bare `li` said "the first question will pay the load" while a tournament was
    running. It never does: `_cooperative_model` answers with whatever is already
    resident, so no load occurs and the answer comes from a DIFFERENT model than
    the banner names. That sentence is the first thing a user of the desktop icon
    reads, and it described behaviour the code deliberately avoids.
    """
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["4242"])
    monkeypatch.setattr(cli.power, "loaded",
                        lambda *a, **k: [{"name": "resident-7b", "size_vram": 7_000_000_000},
                                         {"name": "smaller-3b", "size_vram": 3_000_000_000}])
    monkeypatch.setattr("li.tui.main", lambda *args: 0)

    class A:
        model, cold, num_ctx = "wanted-4b", False, 8192
    cli.cmd_shell(A())
    out = capsys.readouterr().out
    assert "pay the load" not in out, out
    assert "resident-7b" in out, out          # the LARGEST resident, as ask picks
    # ...and it must agree with what `ask` would actually do.
    pick, note = cli._cooperative_model("wanted-4b")
    assert pick == "resident-7b" and note, (pick, note)


def test_cold_banner_does_promise_the_load_when_nothing_is_resident(monkeypatch, capsys):
    """The negative control (SPEC 349): with nothing resident there IS no
    stand-in, a load really will be paid, and the banner must say so -- otherwise
    the fix above is just deleting a true sentence."""
    monkeypatch.setattr(cli, "_need_daemon", lambda: True)
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["4242"])
    monkeypatch.setattr(cli.power, "loaded", lambda *a, **k: [])
    monkeypatch.setattr("li.tui.main", lambda *args: 0)

    class A:
        model, cold, num_ctx = "wanted-4b", False, 8192
    cli.cmd_shell(A())
    out = capsys.readouterr().out
    assert "will pay the load" in out, out


def test_status_prints_the_range_not_just_the_mean(monkeypatch, capsys):
    """SPEC 379: `power.gpu()` samples three times and returns util_max/util_min
    precisely because "a lone low sample is evidence of nothing". `li status`
    printed the mean alone. Measured on a live suite: mean 32% over a range of
    0-95%, so the headline number reads as under-utilisation while the card is
    hitting 95%."""
    monkeypatch.setattr(cli.power, "daemon_up", lambda: True)
    monkeypatch.setattr(cli.power, "status", lambda: {
        "daemon": True,
        "gpu": {"util_pct": 32.0, "util_min": 0.0, "util_max": 95.0,
                "used_mib": 6750, "total_mib": 16303, "power_w": 119.0,
                "samples": 3},
        "models": []})
    monkeypatch.setattr(cli.power, "gateway", lambda *a, **k: {
        "up": False, "models": 0, "detail": "not under test"})
    monkeypatch.setattr(cli, "_runner_pids", lambda: [])
    cli.cmd_status(None)
    out = capsys.readouterr().out
    assert "range 0-95% over 3" in out, out


def test_status_explains_a_zero_while_a_runner_is_live(monkeypatch, capsys):
    """A 0% mean with work demonstrably in flight is a between-cell sample, and
    saying so is the difference between 'the card is free' and 'look again'."""
    monkeypatch.setattr(cli.power, "daemon_up", lambda: True)
    monkeypatch.setattr(cli.power, "status", lambda: {
        "daemon": True,
        "gpu": {"util_pct": 0.0, "util_min": 0.0, "util_max": 0.0,
                "used_mib": 1547, "total_mib": 16303, "power_w": 48.0,
                "samples": 3},
        "models": []})
    monkeypatch.setattr(cli.power, "gateway", lambda *a, **k: {
        "up": False, "models": 0, "detail": "not under test"})
    monkeypatch.setattr(cli, "_runner_pids", lambda: ["4242"])
    cli.cmd_status(None)
    out = capsys.readouterr().out
    assert "sampled between cells, not idle" in out, out


def test_status_says_nothing_extra_when_the_card_is_really_idle(monkeypatch, capsys):
    """The negative control (SPEC 349): with no runner, a 0% reading means what
    it says, and the note must NOT appear -- otherwise it is boilerplate."""
    monkeypatch.setattr(cli.power, "daemon_up", lambda: True)
    monkeypatch.setattr(cli.power, "status", lambda: {
        "daemon": True,
        "gpu": {"util_pct": 0.0, "util_min": 0.0, "util_max": 0.0,
                "used_mib": 1547, "total_mib": 16303, "power_w": 48.0,
                "samples": 3},
        "models": []})
    monkeypatch.setattr(cli.power, "gateway", lambda *a, **k: {
        "up": False, "models": 0, "detail": "not under test"})
    monkeypatch.setattr(cli, "_runner_pids", lambda: [])
    cli.cmd_status(None)
    assert "not idle" not in capsys.readouterr().out
