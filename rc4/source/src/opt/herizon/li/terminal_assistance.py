"""Insertion-only terminal client for the local OS-assistance protocol."""
from __future__ import annotations

import os
import re
import shutil
from typing import Any

from li.os_assistance_protocol import InsertText, ProtocolError, Suggestion, SuggestionSet


_RESULT_KEYS = frozenset({"state", "suggestions", "inventory_generation", "uncertainty"})
_SUGGESTION_KEYS = frozenset({
    "suggestion_id", "text", "executable", "arguments", "installed_version",
    "documentation", "effects", "privilege", "risk", "uncertainty",
})
_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_RISK_VALUES = {"ordinary", "caution", "destructive", "unknown"}


def chooser_display_available() -> bool:
    """Whether a confirmation chooser could actually be shown to the signed-in user.

    Qt aborts the process (SIGABRT, shell status 134) when it cannot initialize a
    platform plugin, so a headless shell must decline the chooser instead of opening it.
    """
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        value = os.environ.get(name)
        if type(value) is str and value.strip():
            return True
    return False


def _has_control_character(value: str) -> bool:
    """C0 controls, DEL, and C1 controls (U+0080-U+009F) must never reach display or insertion."""
    return any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in value)


def local_readline_suggestions(line: str) -> SuggestionSet:
    """Installed, read-only starters; no invented filenames or engine trust claims."""
    commands = {
        "cat": "read/display file", "ls": "show files in the current directory",
        "pwd": "show where I am (current directory)", "find": "find files (add a directory or name)",
        "head": "display the start of a file", "tail": "display the end of a file",
        "grep": "find text in a file", "wc": "count lines, words or bytes in a file",
        "cksum": "calculate a file checksum", "cmp": "compare two files",
        "comm": "compare sorted text files", "cut": "display selected columns of text",
    }
    intents = {"show files": "ls", "showfiles": "ls", "list files": "ls",
               "read file": "cat", "readfile": "cat", "display file": "cat",
               "where am i": "pwd", "whereami": "pwd", "find file": "find", "findfile": "find"}
    query = " ".join(line.lower().strip().split())
    names = [intents[query]] if query in intents else [name for name in commands if query and name.startswith(query)]
    suggestions = []
    for name in names:
        installed = shutil.which(name)
        if installed is None:
            continue
        suggestions.append(Suggestion("local:" + name, name, installed, (), None, (),
                                      (commands[name],), "user", "ordinary",
                                      ("Local fallback: installed executable; static explanation, no verified documentation",)))
    return SuggestionSet("available" if suggestions else "unavailable", tuple(suggestions[:8]),
                         "local-installed", ("Local read-only fallback; no AI or documentation claim",))


def _text(value: object, label: str, maximum: int = 4096) -> str:
    if type(value) is not str or len(value) > maximum or "\0" in value:
        raise ProtocolError("invalid_suggestion", f"Local suggestion {label} is invalid")
    return value


def _string_tuple(value: object, label: str, *, maximum: int = 128) -> tuple[str, ...]:
    if type(value) is not list or len(value) > maximum:
        raise ProtocolError("invalid_suggestion", f"Local suggestion {label} is invalid")
    return tuple(_text(item, label, 4096) for item in value)


def _suggestion(value: object) -> Suggestion:
    if type(value) is not dict or set(value) != _SUGGESTION_KEYS:
        raise ProtocolError("invalid_suggestion", "Local suggestion fields are invalid")
    sid = _text(value["suggestion_id"], "ID", 128)
    if not _ID_RE.fullmatch(sid):
        raise ProtocolError("invalid_suggestion", "Local suggestion ID is invalid")
    text = _text(value["text"], "text")
    if any(char in text for char in ("\n", "\r")):
        raise ProtocolError("invalid_suggestion", "Local suggestion is not a single command line")
    if _has_control_character(text):
        raise ProtocolError("invalid_suggestion", "Local suggestion text contains a control character")
    executable = value["executable"]
    if executable is not None:
        executable = _text(executable, "executable", 512)
    arguments = value["arguments"]
    if arguments is not None:
        arguments = _string_tuple(arguments, "arguments")
    version = value["installed_version"]
    if version is not None:
        version = _text(version, "installed version", 256)
    documentation = value["documentation"]
    if type(documentation) is not list or len(documentation) > 32:
        raise ProtocolError("invalid_suggestion", "Local suggestion documentation is invalid")
    docs: list[dict[str, str]] = []
    for item in documentation:
        if type(item) is not dict or len(item) > 16 or any(type(k) is not str or type(v) is not str for k, v in item.items()):
            raise ProtocolError("invalid_suggestion", "Local suggestion documentation source is invalid")
        docs.append({k: _text(v, "documentation source", 4096) for k, v in item.items()})
    effects = _string_tuple(value["effects"], "effects")
    uncertainty = _string_tuple(value["uncertainty"], "uncertainty")
    privilege = _text(value["privilege"], "privilege", 32)
    risk = value["risk"]
    if privilege not in {"user", "elevated", "unknown"} or risk not in _RISK_VALUES:
        raise ProtocolError("invalid_suggestion", "Local suggestion risk metadata is invalid")
    return Suggestion(sid, text, executable, arguments, version, tuple(docs), effects, privilege, risk, uncertainty)


def _suggestion_set(value: object) -> SuggestionSet:
    if type(value) is not dict or set(value) != _RESULT_KEYS:
        raise ProtocolError("invalid_suggestion", "Local suggestion result fields are invalid")
    state = value["state"]
    if state not in {"available", "unknown", "unavailable", "cancelled"}:
        raise ProtocolError("invalid_suggestion", "Local suggestion state is invalid")
    raw_suggestions = value["suggestions"]
    if type(raw_suggestions) is not list or len(raw_suggestions) > 32:
        raise ProtocolError("invalid_suggestion", "Local suggestion list is invalid")
    suggestions = tuple(_suggestion(item) for item in raw_suggestions)
    if len({item.suggestion_id for item in suggestions}) != len(suggestions):
        raise ProtocolError("invalid_suggestion", "Local suggestion IDs are ambiguous")
    generation = _text(value["inventory_generation"], "inventory generation", 128)
    uncertainty = _string_tuple(value["uncertainty"], "uncertainty")
    return SuggestionSet(state, suggestions, generation, uncertainty)


def byte_cursor_to_character(line: bytes, cursor_bytes: int) -> int:
    """Convert a Bash/Readline UTF-8 byte offset to protocol character offset."""
    if type(line) is not bytes or type(cursor_bytes) is not int or isinstance(cursor_bytes, bool):
        raise ValueError("Readline cursor is invalid")
    if not 0 <= cursor_bytes <= len(line):
        raise ValueError("Readline cursor is outside the current line")
    try:
        line.decode("utf-8", errors="strict")
        return len(line[:cursor_bytes].decode("utf-8", errors="strict"))
    except UnicodeDecodeError:
        raise ValueError("Readline cursor splits a UTF-8 character") from None


def character_cursor_to_byte(line: str, cursor: int) -> int:
    if type(line) is not str or type(cursor) is not int or isinstance(cursor, bool) or not 0 <= cursor <= len(line):
        raise ValueError("Character cursor is outside the current line")
    return len(line[:cursor].encode("utf-8", errors="strict"))


def apply_selection(original_line: str, original_cursor: int, selection: InsertText | None) -> InsertText:
    """Return a selected single-line insertion or preserve the exact prior edit."""
    if type(original_line) is not str or type(original_cursor) is not int or isinstance(original_cursor, bool):
        raise ValueError("Original Readline state is invalid")
    if not 0 <= original_cursor <= len(original_line):
        raise ValueError("Original cursor is outside the line")
    if selection is None:
        return InsertText(original_line, original_cursor)
    if not isinstance(selection, InsertText):
        raise ValueError("Selection must be plain insertion text")
    if any(char in selection.text for char in ("\0", "\n", "\r")):
        raise ValueError("Selection must be a single command line")
    if _has_control_character(selection.text):
        raise ValueError("Selection contains a control character")
    if type(selection.cursor) is not int or isinstance(selection.cursor, bool) or not 0 <= selection.cursor <= len(selection.text):
        raise ValueError("Selection cursor is outside the line")
    return selection


class TerminalAssistance:
    """Ask the signed-in user service for suggestions and retain only current ones."""

    def __init__(self, client: Any, chooser: Any = None):
        self.client = client
        self.chooser = chooser
        self.current = SuggestionSet("unavailable", (), "", ("No current suggestions",))

    def suggest_readline(self, line: str, cursor: int) -> SuggestionSet:
        return self.suggest(line, cursor, wait_timeout=2.0)

    def suggest(self, line: str, cursor: int, *, wait_timeout: float = 60.0) -> SuggestionSet:
        if type(line) is not str or len(line) > 4096 or any(char in line for char in ("\0", "\n", "\r")):
            raise ValueError("Only a bounded single command line can be suggested")
        if type(cursor) is not int or isinstance(cursor, bool) or not 0 <= cursor <= len(line):
            raise ValueError("Suggestion cursor is outside the current line")
        self.current = SuggestionSet("unavailable", (), "", ("Suggestion request is pending",))
        payload = {
            "line": line,
            "cursor": cursor,
            "shell_state": {"cwd": None, "aliases": {}, "functions": {}, "current_shell": "bash"},
        }
        context = {"client": "bash", "root_ids": [], "shell": "bash"}
        try:
            response = self.client.request("suggest", payload, context, timeout=2.0)
            state = response.get("state") if isinstance(response, dict) else None
            request_id = response.get("request_id") if isinstance(response, dict) else None
            if state == "accepted":
                if not isinstance(request_id, str):
                    raise ProtocolError("invalid_response", "Suggestion request was not correlated")
                response = self.client.wait(request_id, timeout=wait_timeout)
                state = response.get("state") if isinstance(response, dict) else None
            if state != "complete" or not isinstance(response, dict):
                self.current = SuggestionSet("unavailable", (), "", ("Local assistance is unavailable or paused",))
                return self.current
            payload_out = response.get("payload")
            result = payload_out.get("result") if isinstance(payload_out, dict) else None
            self.current = _suggestion_set(result)
            return self.current
        except (OSError, TimeoutError):
            self.current = SuggestionSet("unavailable", (), "", ("Local assistance could not be reached",))
            return self.current
        except ProtocolError:
            self.current = SuggestionSet("unknown", (), "", ("Local assistance returned an invalid suggestion",))
            return self.current

    def choose(self, suggestion_id: str) -> InsertText:
        if self.current.state != "available":
            raise ValueError("No current suggestion is available")
        for suggestion in self.current.suggestions:
            if suggestion.suggestion_id == suggestion_id:
                return apply_selection("", 0, InsertText(suggestion.text, len(suggestion.text)))
        raise ValueError("ID does not name a current suggestion")

    def choose_from_current(self) -> InsertText | None:
        if self.current.state != "available" or not self.current.suggestions:
            return None
        chooser = self.chooser
        if chooser is None:
            from li.assistance_chooser import AssistanceChooser

            chooser = AssistanceChooser()
        selected = chooser.choose(self.current)
        if selected is None:
            return None
        if not isinstance(selected, InsertText):
            raise ValueError("Chooser returned an invalid insertion")
        insertion = apply_selection("", 0, selected)
        if not any(item.text == insertion.text and insertion.cursor == len(item.text) for item in self.current.suggestions):
            raise ValueError("Chooser insertion does not match a displayed suggestion")
        return insertion
