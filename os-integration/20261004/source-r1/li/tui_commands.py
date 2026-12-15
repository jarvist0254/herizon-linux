"""Pure prompt-first parsing for the Local Intelligence terminal."""
from __future__ import annotations

from dataclasses import dataclass, field
from difflib import get_close_matches
import re


@dataclass(frozen=True)
class ChatInput:
    text: str


@dataclass(frozen=True)
class SlashCommand:
    name: str
    argument: str
    # Parsing origin guides UI dispatch only; existing command comparisons keep
    # their name/argument semantics.
    origin: str = field(default="slash", compare=False)


@dataclass(frozen=True)
class CommandSpec:
    name: str
    summary: str
    requires_confirmation: bool = False


class CommandRegistry:
    def __init__(self, commands: tuple[CommandSpec, ...]):
        self._commands = {command.name: command for command in commands}
        self._aliases = {"up": "load", "down": "unload", "files": "project"}

    @classmethod
    def default(cls) -> "CommandRegistry":
        return cls(tuple(CommandSpec(name, summary, confirm) for name, summary, confirm in (
            ("auto", "Select Auto without loading", False),
            ("models", "List evidence-backed operator choices", False),
            ("model", "Show selection or switch and load a model", False),
            ("load", "Load a choice after confirmation", True),
            ("unload", "Release residency after confirmation", True),
            ("project", "Set or show the retrieval project", False),
            ("find", "Bounded current project discovery", False),
            ("audit", "Reviewed read-only audit", False),
            ("new", "Start a durable conversation", False),
            ("conversations", "List durable conversations", False),
            ("resume", "Resume a conversation by ID", False),
            ("status", "Show gateway, model, and GPU state", False),
            ("help", "Open command help", False),
            ("clear", "Clear the visible transcript", False),
            ("quit", "Close the terminal", False),
            ("ask", "Ask with verified Q-RAG project retrieval", False),
            ("goal", "Create an authorized read-only task in the selected project", False),
            ("goals", "List persistent goals or show a goal ID", False),
            ("scan", "Scan selected project or explicit absolute directory", False),
            ("scan-scope", "Choose an explicit filesystem scan scope", False),
            ("pause", "Pause a goal by ID", False),
            ("resume-goal", "Resume saved goal work by ID", False),
            ("cancel-goal", "Cancel a goal and retain partial results", False),
            ("inspect", "Show last generation details", False),
            # Kept after the canonical surface for compatibility only.
            ("gpu", "Refresh GPU telemetry", False),
            ("run", "Show tournament ownership", False),
        )))

    def get(self, name: str) -> CommandSpec | None:
        normalized = name.lower()
        return self._commands.get(self._aliases.get(normalized, normalized))

    def suggestion(self, name: str) -> str | None:
        matches = get_close_matches(name.lower(), self._commands, n=1, cutoff=0.55)
        return matches[0] if matches else None

    def all(self) -> tuple[CommandSpec, ...]:
        return tuple(self._commands.values())


def plain_model_command(argument: str, model_resolver) -> bool:
    """Return true only when the shared catalog recognizes a plain model request."""
    if model_resolver is None or not isinstance(argument, str) or not argument.strip():
        return False
    try:
        outcome = model_resolver(argument.strip())
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return False
    # Known available and unavailable choices are commands so the common
    # presenter can explain availability. Ambiguity is likewise command input.
    return getattr(outcome, "kind", None) == "ambiguous" or getattr(outcome, "choice", None) is not None


def parse_input(text: str, *, model_resolver=None) -> ChatInput | SlashCommand:
    """Keep chat prompt-first; only a resolver-recognized plain model line is a command."""
    if not isinstance(text, str):
        raise TypeError("terminal input must be text")
    if not text.startswith("/"):
        model_command = re.fullmatch(r"\s*(?:li\s+)?models?\s+(.+?)\s*", text, re.IGNORECASE)
        if model_command and plain_model_command(model_command.group(1), model_resolver):
            return SlashCommand("model", model_command.group(1), origin="plain")
        return ChatInput(text)
    command, separator, argument = text[1:].partition(" ")
    command = command.strip().lower()
    argument = argument if separator else ""
    if command == "li":
        command, _, argument = argument.strip().partition(" ")
        command = command.lower()
    if command == "models" and argument.strip():
        command = "model"
    return SlashCommand(command, argument)


def parse_authorized_goal_argument(argument: str) -> dict:
    """Turn `/goal` arguments into an authorized-task request body fragment."""
    if not isinstance(argument, str) or not argument.strip():
        raise ValueError("Usage: `/goal [--new] objective` in the selected project")
    text = argument.strip()
    new_task = text.startswith("--new ")
    rest = text[6:].strip() if new_task else text
    edit = rest.startswith("--edit ")
    rest = rest[7:].strip() if edit else rest
    artifacts, checks, capabilities = [], [], ["discover", "read"]
    if edit:
        capabilities = ["discover", "read", "write", "test"]
        tokens = rest.split()
        words = []
        index = 0
        while index < len(tokens):
            if tokens[index] == "--artifact" and index + 1 < len(tokens):
                artifacts.append(tokens[index + 1])
                index += 2
            elif tokens[index] == "--test" and index + 1 < len(tokens):
                checks.append({"kind": "pytest", "target": tokens[index + 1]})
                index += 2
            else:
                words.append(tokens[index])
                index += 1
        rest = " ".join(words)
        if not rest or not artifacts or not checks:
            raise ValueError(
                "Usage: `/goal --edit objective --artifact file.py --test test_file.py`"
            )
    if not rest:
        raise ValueError("Usage: `/goal [--new] objective` in the selected project")
    return {
        "objective": rest,
        "new_task": new_task,
        "capabilities": capabilities,
        "expected_artifacts": artifacts,
        "checks": checks,
    }
