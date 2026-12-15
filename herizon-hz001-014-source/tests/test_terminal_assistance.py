from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from li.os_assistance_protocol import InsertText, SuggestionSet


def _suggestion(text="git status", *, suggestion_id="s-1", risk="ordinary"):
    return {
        "suggestion_id": suggestion_id,
        "text": text,
        "executable": "git",
        "arguments": ["status"],
        "installed_version": "2.47.3",
        "documentation": [{"path": "/usr/share/man/man1/git-status.1.gz", "digest": "a" * 64}],
        "effects": [],
        "privilege": "user",
        "risk": risk,
        "uncertainty": [],
    }


class _AcceptedClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def request(self, operation, payload, context, **kwargs):
        self.calls.append((operation, payload, context, kwargs))
        return {"state": "accepted", "request_id": "assist-1", "payload": {}}

    def wait(self, request_id, *, timeout):
        assert request_id == "assist-1"
        return {"state": "complete", "request_id": request_id, "payload": {"result": self.result}}


def test_suggest_sends_only_current_line_cursor_and_minimal_bash_context():
    from li.terminal_assistance import TerminalAssistance

    client = _AcceptedClient({
        "state": "available",
        "suggestions": [_suggestion("git status café")],
        "inventory_generation": "generation-1",
        "uncertainty": [],
    })
    adapter = TerminalAssistance(client)

    result = adapter.suggest("git status café", len("git status café"))

    assert isinstance(result, SuggestionSet)
    assert result.state == "available"
    assert result.suggestions[0].text == "git status café"
    assert client.calls == [(
        "suggest",
        {
            "line": "git status café",
            "cursor": len("git status café"),
            "shell_state": {"cwd": None, "aliases": {}, "functions": {}, "current_shell": "bash"},
        },
        {"client": "bash", "root_ids": [], "shell": "bash"},
        {"timeout": 2.0},
    )]


def test_choose_accepts_only_id_from_most_recent_suggestion_set():
    from li.terminal_assistance import TerminalAssistance

    client = _AcceptedClient({"state": "available", "suggestions": [_suggestion()], "inventory_generation": "g1", "uncertainty": []})
    adapter = TerminalAssistance(client)
    adapter.suggest("git", 3)

    assert adapter.choose("s-1") == InsertText("git status", len("git status"))
    with pytest.raises(ValueError, match="current suggestion"):
        adapter.choose("stale-id")


def test_cancelled_or_unavailable_requests_leave_no_selectable_suggestion():
    from li.terminal_assistance import TerminalAssistance

    class UnavailableClient:
        def request(self, *_args, **_kwargs):
            return {"state": "unavailable", "request_id": "offline", "payload": {}, "error": {"code": "core_paused", "message": "paused"}}

    adapter = TerminalAssistance(UnavailableClient())
    result = adapter.suggest("git", 3)

    assert result.state == "unavailable"
    assert not result.suggestions
    with pytest.raises(ValueError, match="current suggestion"):
        adapter.choose("s-1")


def test_injected_chooser_can_cancel_without_selecting_or_executing():
    from li.terminal_assistance import TerminalAssistance

    class CancellingChooser:
        def __init__(self):
            self.received = None

        def choose(self, suggestions):
            self.received = suggestions
            return None

    chooser = CancellingChooser()
    adapter = TerminalAssistance(_AcceptedClient({"state": "available", "suggestions": [_suggestion()], "inventory_generation": "g1", "uncertainty": []}), chooser=chooser)
    adapter.suggest("git", 3)

    assert adapter.choose_from_current() is None
    assert chooser.received.state == "available"


@pytest.mark.parametrize("selection", [
    InsertText("touch /tmp/x\nrm -rf /", 20),
    InsertText("touch /tmp/x\r", 14),
    InsertText("touch /tmp/x\0", 14),
    InsertText("valid", 99),
])
def test_apply_selection_refuses_multiline_nul_and_out_of_range(selection):
    from li.terminal_assistance import apply_selection

    with pytest.raises(ValueError):
        apply_selection("original", 4, selection)


def test_apply_selection_cancel_preserves_exact_original_line_and_cursor():
    from li.terminal_assistance import apply_selection

    assert apply_selection('cat "café notes.txt"', 9, None) == InsertText('cat "café notes.txt"', 9)


def test_readline_cursor_conversion_refuses_utf8_byte_splits():
    from li.terminal_assistance import byte_cursor_to_character

    raw = "git café".encode("utf-8")
    assert byte_cursor_to_character(raw, len("git café".encode("utf-8"))) == len("git café")
    with pytest.raises(ValueError, match="UTF-8 character"):
        byte_cursor_to_character(raw, 8)


def test_chooser_is_imported_only_when_an_action_is_requested(monkeypatch):
    from li.terminal_assistance import TerminalAssistance

    received = []
    def choose(suggestions):
        received.append(suggestions)
        return InsertText("git status", 10)
    module = SimpleNamespace(AssistanceChooser=lambda: SimpleNamespace(choose=choose))
    monkeypatch.setitem(sys.modules, "li.assistance_chooser", module)
    adapter = TerminalAssistance(_AcceptedClient({"state": "available", "suggestions": [_suggestion()], "inventory_generation": "g1", "uncertainty": []}))

    adapter.suggest("git", 3)
    assert received == []
    assert adapter.choose_from_current() == InsertText("git status", 10)
    assert len(received) == 1


def test_chooser_cannot_insert_text_that_was_not_displayed():
    from li.terminal_assistance import TerminalAssistance

    class InventingChooser:
        def choose(self, _suggestions):
            return InsertText("rm -rf /", 8)

    adapter = TerminalAssistance(_AcceptedClient({"state": "available", "suggestions": [_suggestion()], "inventory_generation": "g1", "uncertainty": []}), chooser=InventingChooser())
    adapter.suggest("git", 3)

    with pytest.raises(ValueError, match="displayed suggestion"):
        adapter.choose_from_current()


def test_chooser_cannot_change_cursor_for_a_displayed_suggestion():
    from li.terminal_assistance import TerminalAssistance

    class MovingCursorChooser:
        def choose(self, _suggestions):
            return InsertText("git status", 2)

    adapter = TerminalAssistance(_AcceptedClient({"state": "available", "suggestions": [_suggestion()], "inventory_generation": "g1", "uncertainty": []}), chooser=MovingCursorChooser())
    adapter.suggest("git", 3)

    with pytest.raises(ValueError, match="displayed suggestion"):
        adapter.choose_from_current()
