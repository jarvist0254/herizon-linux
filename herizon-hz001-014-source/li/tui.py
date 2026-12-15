"""local_intelligence — interactive terminal for the local GPU agent farm.

One place to reach everything that runs on this box's own silicon: ask questions
about a codebase with citations (RAG), talk to any tournament architecture by
name, and see what the GPU is doing. No cloud, no account, no network beyond the
Ollama daemon on this machine.

Rendered with `rich` rather than a full TUI framework on purpose: textual is not
installed, and a scrolling terminal is the right shape for a REPL that prints
citations you want to select and paste.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rich.console import Console                       # noqa: E402
from rich.panel import Panel                           # noqa: E402
from rich.table import Table                           # noqa: E402
from rich.markdown import Markdown                     # noqa: E402

from li import power                                  # noqa: E402
from li.rag.index import Index, TreeTooLarge           # noqa: E402
from li.rag.answer import answer as rag_answer         # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
C = Console()
# Fallbacks for direct ``li.tui`` callers.  ``li`` itself resolves the sealed
# receipt dynamically, but direct chat must not silently fall back to Promex.
DEFAULT_MODEL = "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K"
DEFAULT_NUM_CTX = 16384

BANNER = r"""[bold cyan]
  local_intelligence
[/bold cyan][dim]  RTX 5070 Ti · 16 GiB · everything below runs on this machine[/dim]"""

HELP = """
| command | what it does |
|---|---|
| `ask <question>` | answer from the indexed tree (the banner shows which), **with citations** |
| `index [path]` | rebuild the index (default: the directory you launched in) |
| `chat <message>` | talk to the current model directly |
| `model [name]` | show or switch the model |
| `models` | list what is pulled locally |
| `gpu` | live GPU utilisation, VRAM and power |
| `up` | load the model into VRAM and keep it warm |
| `down` / `off` | evict every model and hand the VRAM back |
| `status` | daemon, GPU, resident models, tournament |
| `run` | what the tournament is doing right now |
| `help` / `quit` | this table / exit |
"""


# Every subprocess here passes stdin=DEVNULL. Without it the child INHERITS the
# terminal's stdin and can drain it: `gpu_line()` shells out to cmd.exe for
# nvidia-smi, and cmd.exe swallowed the whole piped script before the REPL loop
# ever read a line -- the UI printed its banner and exited as though the user
# had pressed Ctrl-D. A helper that reads telemetry must not be able to consume
# the input the program is about to parse.
def host() -> str:
    try:
        out = subprocess.run(["ip", "route", "show", "default"],
                             capture_output=True, text=True,
                             stdin=subprocess.DEVNULL).stdout.split()
        return out[2] if len(out) > 2 else "127.0.0.1"
    except (OSError, IndexError):
        return "127.0.0.1"


def gpu_line() -> str:
    """One line of GPU state, sampled over a WINDOW rather than once.

    This used to be a second, independent nvidia-smi call with its own parsing
    -- a duplicate of `li.power.gpu()` that had to be fixed twice and was fixed
    once. It now delegates, so the sampling policy lives in exactly one place.
    The range is printed whenever the window is not flat: at 94% sustained the
    gap between two tournament cells reads 2%, and a bar drawn from that single
    sample says the farm is idle when it is saturated.
    """
    try:
        g = power.gpu()
        if not g:
            return "[red]GPU telemetry unavailable[/red] (no sample)"
        u, lo, hi = g["util_pct"], g.get("util_min", 0), g.get("util_max", 0)
        bar = max(0, min(20, int(u / 5)))
        span = f" [dim](range {lo:.0f}-{hi:.0f}% over {g.get('samples', 1)})[/dim]" if hi != lo else ""
        return (f"[green]{'█' * bar}{'░' * (20 - bar)}[/green] {u:.0f}%{span}   "
                f"VRAM [bold]{g['used_mib']:,}[/bold]/{g['total_mib']:,} MiB   "
                f"{g['power_w']:.0f} W")
    except Exception as e:
        return f"[red]GPU telemetry unavailable[/red] ({type(e).__name__})"


def _operator_service():
    """Late construction keeps terminal import and injected tests read-only."""
    from li.cli import _operator_service as build_service
    return build_service()


def _lifecycle_controller():
    from li.cli import _lifecycle_controller as build_controller
    return build_controller()


def shared_command(name: str, argument: str, *, service=None, controller=None, status_provider=None,
                   gateway_provider=None, tournament_provider=None):
    """Pure B1/B2 contract for legacy and full-screen front ends."""
    from li.operator_service import (CommandOutcome, collect_status_facts, interactive_command, present_audit,
                                     present_choice, present_conversation, present_find, present_project,
                                     present_status_facts)
    from li.tui_commands import SlashCommand
    actual_service = service or _operator_service()
    aliases = {"up": "load", "down": "unload", "files": "project"}
    canonical = aliases.get(name, name)
    if canonical in {"auto", "model", "load", "unload"}:
        return interactive_command(SlashCommand(name, argument), service=actual_service,
                                   controller=controller or _lifecycle_controller())
    try:
        if canonical == "models":
            return CommandOutcome("selected", 0, tuple(present_choice(choice) for choice in actual_service.choices()))
        if canonical == "project":
            result = actual_service.project(argument or None)
            if getattr(result, "project", None) is None:
                return CommandOutcome(getattr(result, "kind", "unavailable"), 2 if getattr(result, "kind", None) == "refused" else 1, ("project=NOT_CHECKED",), result)
            return CommandOutcome(getattr(result, "kind", "selected"), 0 if getattr(result, "kind", None) in {"selected", "active"} else 1,
                                  (present_project(result.project),), result)
        if canonical == "find":
            result = actual_service.find(argument)
            code = 2 if getattr(result, "kind", None) == "refused" else 0 if getattr(result, "completeness", None) == getattr(result, "persistence", None) == "CONFIRMED" else 1
            return CommandOutcome(getattr(result, "kind", "partial"), code, present_find(result))
        if canonical == "audit":
            result = actual_service.audit(argument)
            code = 2 if getattr(result, "kind", None) == "refused" else 0 if getattr(result, "integrity", None) == getattr(result, "analysis", None) == getattr(result, "persistence", None) == "CONFIRMED" else 1
            return CommandOutcome(getattr(result, "kind", "partial"), code, present_audit(result))
        if canonical == "new":
            result = actual_service.new_conversation(argument or None)
            conversation = getattr(result, "conversation", None)
            lines = (f"{getattr(conversation, 'id', 'NOT_CHECKED')} {getattr(conversation, 'title', 'NOT_CHECKED')}",) if conversation is not None else ("conversation=NOT_CHECKED",)
            return CommandOutcome(getattr(result, "kind", "partial"), 0 if getattr(result, "kind", None) == "selected" else 2 if getattr(result, "kind", None) == "refused" else 1, lines)
        if canonical == "conversations":
            return CommandOutcome("selected", 0, tuple(present_conversation(item) for item in actual_service.conversation_summaries()))
        if canonical == "resume":
            result = actual_service.resume(argument)
            conversation = getattr(result, "conversation", None)
            lines = (f"{getattr(conversation, 'id', 'NOT_CHECKED')} {getattr(conversation, 'title', 'NOT_CHECKED')}",) if conversation is not None else ("conversation=NOT_CHECKED",)
            return CommandOutcome(getattr(result, "kind", "partial"), 0 if getattr(result, "kind", None) == "selected" else 2 if getattr(result, "kind", None) == "refused" else 1, lines, result)
        if canonical == "status":
            facts = collect_status_facts(actual_service, lifecycle=controller,
                                         power_provider=status_provider, gateway_provider=gateway_provider,
                                         tournament_provider=tournament_provider)
            return CommandOutcome("selected", 0, present_status_facts(facts))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return CommandOutcome("unavailable", 1, (f"{canonical}=NOT_CHECKED",))
    return CommandOutcome("chat", 0, ())


def models(service=None):
    """Evidence-backed operator choices, never the retired curated catalog."""
    return (service or _operator_service()).choices()


def model_target(choice) -> str:
    """Operator routes, not component tags, are the chat-dispatch identity."""
    return choice.route


def resumed_terminal_state(model: str, num_ctx: int, result, service) -> tuple[str, int]:
    """Apply only a model restoration that the shared service already validated."""
    if not getattr(result, "model_name", None) or getattr(result, "kind", None) not in {"selected", "partial"}:
        return model, num_ctx
    try:
        choice = service.current()
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return model, num_ctx
    if (getattr(choice, "available", False) and getattr(choice, "display_name", None) == result.model_name
            and isinstance(getattr(choice, "route", None), str)):
        return model_target(choice), choice.num_ctx or num_ctx
    return model, num_ctx


def legacy_project_index_state(index_root: Path, index: Index | None, result) -> tuple[Path, Index | None]:
    """Accept a service-returned project only after the shared root policy revalidates it."""
    if getattr(result, "kind", None) not in {"selected", "active", "partial"}:
        return index_root, index
    project = getattr(result, "project", None)
    root = getattr(project, "root", None)
    if not isinstance(root, str):
        return index_root, index
    try:
        from li.projects import canonical_project_root
        return Path(canonical_project_root(root)).resolve(), None
    except (OSError, RuntimeError, ValueError, TypeError):
        return index_root, index


def model_line(choice) -> str:
    from li.operator_service import present_choice
    return present_choice(choice)


def chat(model: str, message: str, *, num_ctx: int = DEFAULT_NUM_CTX) -> str:
    if model.startswith("farm/"):
        from li.gateway_chat import chat as gateway_chat
        return gateway_chat(model, [{"role": "user", "content": message}], num_ctx=num_ctx)
    model = model.removeprefix("ollama:")
    body = json.dumps({"model": model, "stream": False, "think": False,
                       "messages": [{"role": "user", "content": message}],
                                   "options": {"temperature": 0.2, "num_predict": max(32, min(4096, num_ctx // 4)),
                                   "num_ctx": num_ctx}}).encode()
    req = urllib.request.Request(f"http://{host()}:11434/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.loads(r.read())
    answer = ((d.get("message") or {}).get("content") or "").strip() or \
        "[no content returned — the model spent its budget on reasoning]"
    if d.get("done_reason") == "length":
        answer += "\n\n[Response reached the output limit; this answer is incomplete.]"
    return answer


def tournament_state() -> str:
    log = ROOT / "logs/full_grid.log"
    legacy = ROOT / "logs/legacy_free.log"
    lines = []
    for name, p in (("grid", log), ("legacy control", legacy)):
        if p.exists():
            tail = [l for l in p.read_text(errors="replace").splitlines() if l.strip()]
            lines.append(f"[bold]{name}[/bold]: {tail[-1] if tail else '(empty)'}")
    ps = subprocess.run(["ps", "-o", "pid,cmd", "-e"], capture_output=True,
                        text=True, stdin=subprocess.DEVNULL).stdout
    live = [l.split(None, 1)[0] for l in ps.splitlines()
            if "farm.bench.runner" in l and "awk" not in l]
    lines.append(f"[bold]runner[/bold]: {'running pid ' + live[0] if live else '[dim]not running[/dim]'}")
    # Same parse as `li status`, from the same helper -- two readers of one fact
    # is how a number and its explanation drift apart (§147, §152, §184).
    cell = power.current_cell()
    if live and cell.get("arm"):
        prog = f"[{cell['done']}/{cell['total']}] " if cell.get("total") else ""
        lines.append(f"[bold]cell[/bold]: {prog}{cell['arm']} · {cell['task']}")
    return "\n".join(lines) or "no tournament logs yet"


def legacy_main(model: str | None = None, num_ctx: int | None = None,
                root: str | Path | None = None, *, operator_service=None,
                lifecycle_controller=None) -> int:
    if model is None or num_ctx is None:
        from li.cli import default_model_context
        model, num_ctx = default_model_context()
    C.print(BANNER)
    C.print(gpu_line())
    C.print("[dim]answering from the selected workspace[/dim]"
            "  [dim]· `index <path>` to change · `help` for commands[/dim]\n")

    index: Index | None = None
    # The CALLER's directory, matching `li ask`. These are the same command
    # wearing two faces, and they answered from different trees: `li ask` from
    # where you stood, the interactive `ask` from the farm, whatever project you
    # had opened the terminal in. `index <path>` still moves it.
    index_root = Path(root).expanduser().resolve() if root else Path.cwd()

    while True:
        try:
            # rich's Console.input does not read piped stdin reliably, which made
            # `echo "ask ..." | li` print a prompt and exit. Scripting this is
            # worth keeping working -- it is how you get an answer into a file --
            # so use the plain reader whenever stdin is not a terminal.
            if sys.stdin.isatty():
                raw = C.input(f"[bold cyan]li[/bold cyan] [dim]({model})[/dim] > ").strip()
            else:
                raw = input().strip()
                if raw:
                    # The non-interactive echo is useful for ordinary commands,
                    # but a workspace argument is an absolute local path.
                    # Keep the transcript label without disclosing that path.
                    echoed_command, _, echoed_argument = raw.partition(" ")
                    echoed = (f"{echoed_command} [workspace]"
                              if echoed_command.lower() in {"project", "files"} and echoed_argument.strip()
                              else raw)
                    C.print(f"[dim]li ({model}) >[/dim] {echoed}")
        except (EOFError, KeyboardInterrupt):
            C.print("\n[dim]bye[/dim]")
            return 0
        if not raw:
            continue
        cmd, _, rest = raw.partition(" ")
        cmd, rest = cmd.lower(), rest.strip()

        if cmd in ("quit", "exit", "q"):
            C.print("[dim]bye[/dim]")
            return 0
        if cmd in ("help", "?"):
            C.print(Markdown(HELP))
        elif cmd in {"auto", "load", "unload", "up", "down"}:
            outcome = shared_command(cmd, rest, service=operator_service,
                                     controller=lifecycle_controller)
            C.print("\n".join(outcome.lines) or "NOT_CHECKED")
            if outcome.exit_code == 0 and cmd in {"auto", "load", "up"}:
                choice = (operator_service or _operator_service()).current()
                model, num_ctx = model_target(choice), choice.num_ctx or num_ctx
        elif cmd in {"project", "files", "find", "audit", "new", "conversations", "resume"}:
            outcome = shared_command(cmd, rest, service=operator_service,
                                     controller=lifecycle_controller)
            C.print("\n".join(outcome.lines) or "NOT_CHECKED")
            if cmd in {"project", "files", "resume"}:
                # Do not reuse a retrieval index rooted in the old project.
                # A refused/partial-without-project result leaves both intact.
                index_root, index = legacy_project_index_state(index_root, index, outcome.value)
            if cmd == "resume":
                # `shared_command` has persisted associations; refresh only
                # the model that the service reports as actually restored.
                service = operator_service or _operator_service()
                model, num_ctx = resumed_terminal_state(model, num_ctx, outcome.value, service)
        elif cmd == "gpu":
            C.print(gpu_line())
        elif cmd in ("status", "st"):
            outcome = shared_command("status", "", service=operator_service,
                                     controller=lifecycle_controller, status_provider=power.status,
                                     gateway_provider=power.gateway,
                                     tournament_provider=lambda: __import__("li.cli", fromlist=["_runner_pids"])._runner_pids())
            C.print("\n".join(outcome.lines) or "status=NOT_CHECKED")
        elif cmd == "run":
            C.print(Panel(tournament_state(), title="tournament", border_style="dim"))
        elif cmd == "models":
            t = Table(show_header=False, box=None)
            for choice in models(operator_service):
                target = model_target(choice)
                t.add_row(("[bold green]* [/bold green]" if target == model else "  ")
                          + model_line(choice))
            C.print(t)
        elif cmd == "model":
            outcome = shared_command("model", rest, service=operator_service,
                                     controller=lifecycle_controller)
            C.print("\n".join(outcome.lines) or "NOT_CHECKED")
            if outcome.exit_code == 0:
                choice = (operator_service or _operator_service()).current()
                model, num_ctx = model_target(choice), choice.num_ctx or num_ctx
        elif cmd == "index":
            index_root = Path(rest).expanduser().resolve() if rest else Path.cwd()
            if not index_root.is_dir():
                C.print("[red]not a safe directory[/red]")
                continue
            try:
                with C.status("indexing selected workspace ..."):
                    t0 = time.time()
                    index, from_cache = Index.cached(index_root, refresh=True)
            except TreeTooLarge as e:
                C.print(f"[yellow]{e}[/yellow]")
                continue
            C.print(f"[green]indexed {index.n:,} chunks[/green] from selected workspace "
                    f"in {time.time() - t0:.1f}s")
        elif cmd == "ask":
            if not rest:
                C.print("[yellow]usage: ask <question>[/yellow]")
                continue
            if index is None:
                try:
                    with C.status("first use — indexing selected workspace ..."):
                        index, from_cache = Index.cached(index_root)
                except TreeTooLarge as e:
                    C.print(f"[yellow]{e}[/yellow]")
                    C.print("[dim]use `index <path>` to point at a project[/dim]")
                    continue
                C.print(f"[dim]indexed {index.n:,} chunks"
                        f"{' (cached)' if from_cache else ''}[/dim]")
            from li.cli import _cooperative_model
            use, note = _cooperative_model(model)
            if note:
                C.print(f"[yellow]{note}[/yellow]")
            with C.status("retrieving, judging, answering ..."):
                a = rag_answer(index, rest, model=use, k=8, keep=4)
            C.print(Panel(Markdown(a.text), border_style="cyan",
                          title=f"{a.kept} of {a.considered} excerpts used"))
            if a.citations:
                C.print("[dim]sources:[/dim] " + "  ".join(f"[cyan]{c}[/cyan]"
                                                           for c in a.citations))
            elif a.refused and note:
                C.print(f"[yellow]that refusal came from {use}, substituted for "
                        f"{model} because a tournament is running — it may be the "
                        f"substitute's limit rather than the codebase's[/yellow]")
            elif not a.refused:
                # Say it. An uncited answer from a citation-required prompt is a
                # signal about the answer, not a cosmetic omission.
                C.print("[yellow]no citations — treat this answer as unsourced[/yellow]")
                if note:
                    # SAME AMBIGUITY AS THE REFUSAL BRANCH ABOVE (§345). The CLI
                    # gained this and the TUI did not, which is the wrong way
                    # round: the interactive terminal is the entry point the
                    # brief names, and a stand-in that narrates instead of citing
                    # makes "unsourced" read as "your codebase does not cover
                    # this". Measured on qwen3:4b standing in for qwen3.5:4b.
                    C.print(f"[yellow]{use} was substituted for {model} because a "
                            f"tournament is running; it may not follow the citation "
                            f"format. This is not evidence the excerpts lacked the "
                            f"answer.[/yellow]")
        elif cmd == "chat":
            if not rest:
                C.print("[yellow]usage: chat <message>[/yellow]")
                continue
            from li.cli import _cooperative_model
            use, note = _cooperative_model(model)
            if note:
                C.print(f"[yellow]{note}[/yellow]")
            with C.status(f"{use} ..."):
                out = chat(use, rest, num_ctx=num_ctx)
            try:
                from li.cli import record_active_turn
                record_active_turn(rest, out, use)
            except Exception as exc:
                C.print(f"[yellow]conversation journal unavailable ({type(exc).__name__})[/yellow]")
            C.print(Panel(Markdown(out), border_style="green"))
        else:
            C.print(f"[yellow]unknown command[/yellow] `{cmd}` — try `help`")


def main(model: str | None = None, num_ctx: int | None = None,
         root: str | Path | None = None) -> int:
    """Use the full-screen app for a real terminal and preserve pipe behavior."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            from li.textual_app import run
        except ImportError as exc:
            C.print(f"[yellow]full-screen UI unavailable ({exc}); using compatibility shell[/yellow]")
        else:
            if model is None or num_ctx is None:
                from li.cli import default_model_context
                model, num_ctx = default_model_context()
            return run(model, num_ctx, root or Path.cwd())
    return legacy_main(model, num_ctx, root)


if __name__ == "__main__":
    raise SystemExit(main())
