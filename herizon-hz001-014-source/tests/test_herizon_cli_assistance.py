from __future__ import annotations

import base64
import io
import sys
from types import SimpleNamespace

import pytest

from li.os_assistance_protocol import InsertText, SuggestionSet


class _TerminalFake:
    selection = InsertText("echo selected", len("echo selected"))

    def __init__(self, _client):
        self.calls = []

    def suggest(self, line, cursor):
        self.calls.append((line, cursor))
        from li.os_assistance_protocol import Suggestion

        suggestion = Suggestion("s-1", "echo selected", "echo", ("selected",), "1", (), (), "user", "ordinary", ())
        return SuggestionSet("available", (suggestion,), "fixture-generation", ())

    def choose_from_current(self):
        return self.selection


class _FixedStateFake(_TerminalFake):
    """A terminal fake that reports one non-available suggestion state."""

    def __init__(self, state, _client):
        super().__init__(_client)
        self.state = state

    def suggest(self, line, cursor):
        self.calls.append((line, cursor))
        return SuggestionSet(self.state, (), "fixture-generation", ("no suggestion is verified",))


class _BinaryStdin:
    def __init__(self, data):
        self.buffer = io.BytesIO(data)


def _cli(monkeypatch, assistance_factory=None):
    import li.herizon_cli as cli
    import li.os_assistance_client as assistance_client
    import li.terminal_assistance as terminal_assistance
    calls = []
    fake = assistance_factory if assistance_factory is not None else _TerminalFake
    monkeypatch.setattr(cli, "OfflineRuntime", lambda *_args, **_kwargs: pytest.fail("assistance must dispatch before OfflineRuntime construction"))
    monkeypatch.setattr(terminal_assistance, "TerminalAssistance", fake)
    monkeypatch.setattr(assistance_client, "AssistanceClient", lambda path, **kwargs: calls.append(("client", path, kwargs)) or object())
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    return cli, calls


def test_cli_binds_to_invoking_graphical_session_and_missing_session_fails_closed(monkeypatch):
    from li.assistance_session import session_token
    cli, calls = _cli(monkeypatch)
    monkeypatch.setenv("XDG_SESSION_ID", "fixture-session-a")
    monkeypatch.setenv("DISPLAY", ":3")
    cli._terminal_assistance()
    assert calls[-1][2]["expected_session_token"] == session_token("fixture-session-a", ":3")
    monkeypatch.delenv("XDG_SESSION_ID")
    cli._terminal_assistance()
    assert calls[-1][2]["expected_session_token"] == "0" * 64


def test_readline_entry_reads_line_from_stdin_and_encodes_insertion(monkeypatch):
    cli, calls = _cli(monkeypatch)
    line = "echo café"
    monkeypatch.setattr(cli.sys, "stdin", _BinaryStdin(line.encode("utf-8")))
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdout", output)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")

    result = cli.main(["assist", "readline", "--cursor-bytes", str(len(line.encode("utf-8")))])

    encoded = base64.b64encode(b"echo selected").decode("ascii")
    assert result == 0
    assert output.getvalue() == f"selected\t{encoded}\t13\t13\n"


def test_readline_entry_returns_character_cursor_for_multibyte_selection(monkeypatch):
    cli, calls = _cli(monkeypatch)
    line = "echo café"
    selected = "echo été"
    monkeypatch.setattr(_TerminalFake, "selection", InsertText(selected, len(selected)))
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdin", _BinaryStdin(line.encode("utf-8")))
    monkeypatch.setattr(cli.sys, "stdout", output)

    result = cli.main(["assist", "readline", "--cursor-bytes", str(len(line.encode("utf-8")))])

    encoded = base64.b64encode(selected.encode("utf-8")).decode("ascii")
    assert result == 0
    assert output.getvalue() == f"selected\t{encoded}\t{len(selected)}\t{len(selected.encode('utf-8'))}\n"
    assert calls[0][0] == "client"


def test_non_shell_cli_suggest_reads_one_line_without_shell_history(monkeypatch):
    cli, _calls = _cli(monkeypatch)
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("git status\n"))
    monkeypatch.setattr(cli.sys, "stdout", output)

    result = cli.main(["assist", "suggest"])

    assert result == 0
    assert output.getvalue() == "echo selected\n"


def test_search_dispatch_is_lazy_and_uses_only_selected_root_ids(monkeypatch):
    cli, _calls = _cli(monkeypatch)
    calls = []

    class Search:
        def __init__(self, client):
            calls.append(("init", client))

        def search(self, query, root_ids, cursor=None):
            calls.append(("search", query, root_ids, cursor))
            return {"results": [], "complete": True, "stale_reason": None, "next_cursor": None}

    monkeypatch.setitem(sys.modules, "li.assistance_search", SimpleNamespace(AssistanceSearch=Search))
    monkeypatch.setattr(cli.sys, "stdout", io.StringIO())

    result = cli.main(["search", "hello", "world", "--root-id", "approved-root"])

    assert result == 2
    assert calls[1] == ("search", "hello world", ["approved-root"], None)


def test_search_uri_dispatch_does_not_interpolate_uri_into_a_shell(monkeypatch):
    cli, _calls = _cli(monkeypatch)
    calls = []

    class Search:
        def __init__(self, _client):
            pass

        def add_selected_uri(self, uri):
            calls.append(uri)
            return {"state": "pending-confirmation", "uri": uri}

    monkeypatch.setitem(sys.modules, "li.assistance_search", SimpleNamespace(AssistanceSearch=Search))
    monkeypatch.setattr(cli.sys, "stdout", io.StringIO())

    result = cli.main(["search", "--root-uri", "file:///tmp/notes%20with%20spaces"])

    assert result == 0
    assert calls == ["file:///tmp/notes%20with%20spaces"]


@pytest.mark.parametrize("state", ["unavailable", "unknown", "cancelled"])
def test_readline_non_available_state_neither_selects_nor_touches_the_line(monkeypatch, state):
    cli, _calls = _cli(monkeypatch, lambda client: _FixedStateFake(state, client))
    line = b"git status"
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdin", _BinaryStdin(line))
    monkeypatch.setattr(cli.sys, "stdout", output)

    result = cli.main(["assist", "readline", "--cursor-bytes", str(len(line))])

    # Unavailable core, unknown command and cancelled requests all emit only the
    # "cancelled" protocol token; the Readline wrapper keeps the current line and
    # never swaps in replacement text.
    assert result == 2
    assert output.getvalue() == "cancelled\n"


def test_readline_chooser_cancel_never_emits_selected(monkeypatch):
    cli, _calls = _cli(monkeypatch)
    monkeypatch.setattr(_TerminalFake, "selection", None)
    line = b"echo caf\xc3\xa9"
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdin", _BinaryStdin(line))
    monkeypatch.setattr(cli.sys, "stdout", output)

    result = cli.main(["assist", "readline", "--cursor-bytes", str(len(line))])

    assert result == 2
    assert output.getvalue() == "cancelled\n"
    assert "selected" not in output.getvalue()


@pytest.mark.parametrize("label,data,cursor", [
    ("oversized line", b"x" * 16385, "16385"),
    ("nul byte", b"a\x00b", "3"),
    ("embedded newline", b"a\nb", "3"),
    ("embedded carriage return", b"a\rb", "3"),
    ("cursor beyond line", b"git", "999"),
    ("negative cursor", b"git", "-1"),
    ("utf-8 byte split", "git caf\xc3\xa9".encode("utf-8")[:8], "8"),
])
def test_readline_refuses_unbounded_or_binary_input_before_any_request(monkeypatch, label, data, cursor):
    received = []

    def factory(client):
        fake = _TerminalFake(client)
        received.append(fake)
        return fake

    cli, _calls = _cli(monkeypatch, factory)
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdin", _BinaryStdin(data))
    monkeypatch.setattr(cli.sys, "stdout", output)

    result = cli.main(["assist", "readline", "--cursor-bytes", cursor])

    # Fail closed before any suggest payload: no suggestion request is ever
    # dispatched for an unbounded, control-byte or unparseable cursor line.
    assert result == 2, label
    assert output.getvalue() == "cancelled\n", label
    assert received and all(fake.calls == [] for fake in received), label


def test_readline_sends_only_the_exact_current_line_to_the_local_socket(monkeypatch):
    from pathlib import Path

    received = []

    def factory(client):
        fake = _TerminalFake(client)
        received.append(fake)
        return fake

    cli, calls = _cli(monkeypatch, factory)
    line = "git status --cached"
    monkeypatch.setattr(cli.sys, "stdin", _BinaryStdin(line.encode("utf-8")))
    monkeypatch.setattr(cli.sys, "stdout", io.StringIO())

    result = cli.main(["assist", "readline", "--cursor-bytes", str(len(line.encode("utf-8")))])

    assert result == 0
    # The suggestion request carries the exact current line and cursor and
    # nothing else: no shell history, no extra arguments, no environment.
    assert received[0].calls == [(line, len(line))]
    # The only transport is the signed-in user's local per-session socket.
    kind, path, kwargs = calls[0]
    assert kind == "client"
    assert path == Path("/run/user/1000") / "herizon"


# --- Task Q4 (A7) additions: `herizon ask` / `herizon intent` assistance paths. A
#     retrieved file may only ever produce a *suggested*, unexecuted inspection; the
#     CLI has no path that turns retrieval into an executed action. ---


class _CliPrepared:
    def __init__(self, text):
        self.text = text

    def public(self):
        return {
            "state": "PREPARED",
            "request": self.text,
            "reason": "Prepared from current local evidence; execution requires --execute.",
            "plan": None,
            "fault": None,
            "citations": [],
        }


class _CliAssistant:
    def __init__(self, registry, citations):
        self.registry = registry
        self._citations = citations

    def retrieve(self, query, answer=False):
        return {
            "state": "AVAILABLE", "message": "retrieved", "answer": None, "answer_state": "ABSTAINED",
            "model_state": "DEGRADED", "citations": list(self._citations),
        }

    def intent(self, query):
        return _CliPrepared("read " + query), {"state": "DEGRADED", "reason": "no model", "predictions": {}}


class _CliRuntime:
    """Records preparation and execution so a test can prove the CLI never executes."""

    def __init__(self, roots, state, registry, citations):
        from pathlib import Path as _Path

        self.roots = tuple(dict.fromkeys(_Path(p).resolve() for p in roots))
        self.state = _Path(state).expanduser().resolve()
        self.assistant = _CliAssistant(_Path(registry), citations)
        self.prepared = []
        self.executed = []

    def prepare(self, text):
        self.prepared.append(text)
        return _CliPrepared(text)

    def execute(self, prepared):
        self.executed.append(prepared)
        raise AssertionError("assistance retrieval must never execute an inspection")


def _ask_runtime(monkeypatch, tmp_path, citations):
    from pathlib import Path as _Path

    cli, _calls = _cli(monkeypatch)
    root = tmp_path / "docs"
    root.mkdir(exist_ok=True)
    state = tmp_path / "state"
    registry = tmp_path / "registry.json"
    runtime = _CliRuntime([root], state, registry, citations)
    argv = ["--json", "--root", str(root), "--state", str(state), "--model-registry", str(registry)]
    return cli, runtime, argv, _Path(root)


def test_ask_suggests_an_inspection_from_a_citation_without_executing_it(monkeypatch, tmp_path):
    citations = [{"path": "docs/notes.md", "start": 1, "end": 2, "sha256": "a" * 64, "text": "A note."}]
    cli, runtime, argv, _root = _ask_runtime(monkeypatch, tmp_path, citations)
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdout", output)

    code = cli.main(argv + ["ask", "notes"], _runtime=runtime)

    import json

    result = json.loads(output.getvalue())
    assert code == 0
    # The only inspection the CLI produces is the read it *suggests* from the first
    # citation; it is prepared, never executed, and no other route is expanded.
    assert runtime.executed == []
    assert runtime.prepared == ["read docs/notes.md"]
    assert result["suggested_inspection"]["state"] == "PREPARED"


def test_rag_never_produces_a_suggested_inspection(monkeypatch, tmp_path):
    citations = [{"path": "docs/notes.md", "start": 1, "end": 2, "sha256": "a" * 64, "text": "A note."}]
    cli, runtime, argv, _root = _ask_runtime(monkeypatch, tmp_path, citations)
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdout", output)

    code = cli.main(argv + ["rag", "notes"], _runtime=runtime)

    import json

    assert code == 0
    assert "suggested_inspection" not in json.loads(output.getvalue())
    assert runtime.prepared == [] and runtime.executed == []


def test_ask_without_citations_never_prepares_or_executes(monkeypatch, tmp_path):
    cli, runtime, argv, _root = _ask_runtime(monkeypatch, tmp_path, [])
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdout", output)

    code = cli.main(argv + ["ask", "nothing"], _runtime=runtime)

    import json

    assert code == 2
    assert "suggested_inspection" not in json.loads(output.getvalue())
    assert runtime.prepared == [] and runtime.executed == []


def test_intent_without_execute_flag_never_runs_the_inspection(monkeypatch, tmp_path):
    cli, runtime, argv, _root = _ask_runtime(monkeypatch, tmp_path, [])
    output = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdout", output)

    code = cli.main(argv + ["intent", "read", "notes.md"], _runtime=runtime)

    import json

    result = json.loads(output.getvalue())
    assert code == 0
    assert result["state"] == "PREPARED"
    assert runtime.executed == []
    # Advisory head output is reported as advice, never as an approved action.
    assert result["head_advice"]["state"] == "DEGRADED"
