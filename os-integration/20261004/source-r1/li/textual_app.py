"""Full-screen, prompt-first terminal for Local Intelligence."""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from pathlib import Path
from typing import Callable

from rich.markdown import Markdown as RichMarkdown
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Collapsible, Footer, Input, Label, ListItem, ListView, Static

from li.chat_service import ChatTurnService
from li.conversations import ConversationStore
from li.tui_commands import ChatInput, CommandRegistry, SlashCommand, parse_input


def friendly_model(route: str) -> str:
    names = {
        "farm/auto": "Auto (Fastest: Qwen 3.6 27B / Qwen 3.5 4B)",
        "farm/current:qwen36-q3-16k": "Qwen 3.6 27B Coder (16K)",
        "farm/arm:arm25": "Test & fix (Qwen 3.5 4B)",
        "farm/arm:arm12": "Code & testing team (Polaris 4B + Qwen 3.5 4B + Coder 3B)",
        "farm/arm:arm06": "Builder & reviewer (Polaris 4B + Qwen 3.5 4B)",
        "farm/current:qwen38-q2-16k": "Qwen 3.8 27B (16K)",
        "farm/experimental:qwen35_2x9b": "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (sequential, 32K)",
        "farm/experimental:business_crew": "Work crew (7B Coder + 4B/3B pairs)",
        "farm/experimental:qwen35_9b_q5": "Qwen 3.5 9B Q5 + Qwen 3.5 4B (concurrent, 8K)",
        "farm/experimental:coder14_4b": "Qwen 2.5 Coder 14B Q4 + Qwen 3.5 4B (sequential)",
        "farm/experimental:qwen3_14b_q5": "Qwen 3 14B Q5 + Qwen 3.5 4B (sequential, 8K)",
        "farm/experimental:qwen35_dual9b": "Dual 9B: Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (concurrent, 8K)",
    }
    if route in names: return names[route]
    if route == "farm/operating:qwen38-q2-32k-reasoning-v1": return "Qwen 3.8 · 32K reasoning"
    if route == "farm/operating:qwen38-q2-24k-b128-reasoning-v1": return "Qwen 3.8 · 24K reasoning"
    if route == "farm/operating:qwen36-q3-32k-reasoning-v1": return "Qwen 3.6 · 32K reasoning"
    return route.removeprefix("ollama:").rsplit("/", 1)[-1]


def _terminal_operator_service(store: ConversationStore):
    """Durable terminal service bound to this app's injected conversation DB."""
    from server.settings import SettingsStore
    from li import power
    from li.operator_catalog import operator_choices, operating_choices
    from li.operator_service import ActiveConversationStore, OperatorService
    from li.projects import ProjectStore
    root = Path(__file__).resolve().parents[1]
    state = store.path.parent
    return OperatorService(lambda: operator_choices(root / "results"),
                           variants=lambda: operating_choices(root / "results"),
                           settings=SettingsStore(state / "client_settings.json", retrieval_root=root),
                           residency=lambda: tuple(str(item.get("name", "")) for item in power.loaded()),
                           project_store=lambda: ProjectStore(state / "projects.sqlite3"),
                           conversation_store=store,
                           active_conversations=ActiveConversationStore(state / "active_conversation.txt"))


HELP = """### Commands

`/new [title]`  new durable chat · `/conversations`  list chats · `/resume ID`  reopen

`/model [tag]`  show or select model · `/models`  installed models · `/status`  local status

`/ask QUESTION`  retrieve from the project · `/files [path]`  set project · `/gpu`  GPU state

`/goal OBJECTIVE`  authorized selected-project task (`--new` starts a distinct task) · `/scan [absolute root]`  read-only scan · `/goals [ID]`

`/pause ID` · `/resume-goal ID` · `/cancel-goal ID` · `/inspect`  generation details

`/up confirm` and `/down confirm`  deliberate residency actions · `/clear` · `/quit`

Clear scan and set-goal requests open durable work; other text chats. Press **Enter** to send and **Escape** to cancel a response.
"""


class LocalIntelligenceApp(App):
    TITLE = "Herizon Linux — JARVIS" if os.environ.get("HERIZON_LINUX") == "1" else "Local Intelligence"
    SUB_TITLE = "Ubuntu WSL operator · not an ISO" if os.environ.get("HERIZON_LINUX") == "1" else "Private local workspace"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("escape", "cancel_generation", "Cancel response", show=True),
        Binding("ctrl+b", "toggle_sidebar", "Chats", show=True),
        Binding("ctrl+k", "model_command", "Model", show=True),
        Binding("ctrl+l", "clear_visible", "Clear view", show=False),
    ]
    CSS = """
    Screen { background: #071018; color: #dcecf4; }
    #brand { height: 2; padding: 0 2; text-style: bold; color: #f4fbff; background: #0b1620; border-bottom: solid #26394a; }
    #shell { height: 1fr; }
    #sidebar { width: 31; min-width: 22; background: #0c1721; border-right: solid #26394a; padding: 1; }
    #sidebar-title { height: 2; color: #67e8f9; text-style: bold; }
    #conversation-list { height: 1fr; background: #0c1721; }
    ListItem { padding: 0 1; }
    ListItem.--highlight { background: #173144; color: #ffffff; }
    #main-pane { width: 1fr; }
    #locality { height: 2; padding: 0 2; background: #09141d; border-bottom: solid #26394a; color: #67e8f9; }
    #transcript-scroll { height: 1fr; padding: 1 3; scrollbar-color: #2dd4bf; scrollbar-background: #0b1620; }
    #transcript { width: 1fr; height: auto; color: #dcecf4; }
    .message-block { height: auto; margin-bottom: 2; padding: 0 1; }
    #generation-status { height: 2; padding: 0 3; color: #8ca7b8; }
    #work-progress { height: auto; max-height: 3; padding: 0 3; color: #a5d8ce; }
    #composer { height: 3; margin: 0 2 1 2; padding: 0 1; border: round #315268; background: #101e29; color: #ffffff; }
    #composer:focus { border: round #67e8f9; }
    Footer { background: #08121a; color: #8ca7b8; }
    .hidden { display: none; }
    """

    def __init__(self, model: str, num_ctx: int, root: str | Path, *,
                 store: ConversationStore | None = None,
                 service_factory: Callable[[ConversationStore], ChatTurnService] | None = None,
                 operator_service=None, lifecycle_controller=None, status_provider=None,
                 gateway_provider=None, tournament_provider=None):
        super().__init__()
        from li.cli import CONVERSATIONS_PATH
        self.model = model
        self.num_ctx = num_ctx
        self.root = Path(root).expanduser().resolve()
        self.store = store or ConversationStore(CONVERSATIONS_PATH)
        self.service_factory = service_factory or (lambda current: ChatTurnService(current))
        self.operator_service = operator_service
        self.lifecycle_controller = lifecycle_controller
        self.status_provider = status_provider
        self.gateway_provider = gateway_provider
        self.tournament_provider = tournament_provider
        self.registry = CommandRegistry.default()
        self.active_id: str | None = None
        self._conversation_items: dict[str, str] = {}
        self._service: ChatTurnService | None = None
        self._generating = False
        self.transcript_text = ""
        self._message_nodes = []
        self._painted_blocks = []
        self._last_paint = 0.0
        self._paint_timer = None
        self._watched_goal = None
        self._task_request_keys: dict[tuple[str, str], str] = {}
        self._goal_polling = False
        self._stream_timing = {}
        self._last_diagnostics = []
        self.status_text = "Ready"

    def _operator(self):
        if self.operator_service is None:
            self.operator_service = _terminal_operator_service(self.store)
        return self.operator_service

    def _lifecycle(self):
        if self.lifecycle_controller is None:
            from li.tui import _lifecycle_controller
            self.lifecycle_controller = _lifecycle_controller()
        return self.lifecycle_controller

    def compose(self) -> ComposeResult:
        yield Static("◈  LOCAL INTELLIGENCE   [private · loopback only]", id="brand", markup=True)
        with Horizontal(id="shell"):
            with Vertical(id="sidebar"):
                yield Static("CONVERSATIONS", id="sidebar-title")
                yield ListView(id="conversation-list")
            with Vertical(id="main-pane"):
                yield Static(self._locality_text(), id="locality")
                with VerticalScroll(id="transcript-scroll"):
                    yield Vertical(id="transcript")
                yield Static("Ready", id="generation-status")
                yield Static("", id="work-progress", markup=False)
                yield Collapsible(Static("No generation details yet", id="diagnostics"), title="Details", collapsed=True, id="inspector")
                yield Input(placeholder="Message Local Intelligence  ·  /help for commands", id="composer")
        yield Footer()

    def _locality_text(self) -> str:
        return f"● LOCAL ONLY    {friendly_model(self.model)}    context: {self.num_ctx:,}    project: {self.root.name or self.root}"

    async def on_mount(self) -> None:
        await self._refresh_conversations()
        conversations = self.store.list()
        if conversations:
            self.active_id = conversations[0].id
            self._restore_transcript()
        self.query_one("#composer", Input).focus()
        self._paint_transcript()
        self.set_interval(1, self._poll_goal_background)

    @work(exclusive=False, group="goal-progress")
    async def _poll_goal_background(self):
        await self._poll_goal()

    async def _poll_goal(self):
        if not self._watched_goal or self._goal_polling:
            return
        from li import work_client
        self._goal_polling = True
        watched = self._watched_goal
        try:
            record = await work_client.request("GET", "/v1/goals/" + watched)
            if watched == self._watched_goal:
                self._show_goal_progress(record)
        except Exception as exc:
            for node in self.query("#work-progress"):
                node.update(f"Work status unavailable: {type(exc).__name__} · saved work is retained")
        finally:
            self._goal_polling = False

    def _show_goal_progress(self, record):
        if record.get("kind") == "authorized_task":
            phase = record.get("phase", record.get("state", "NOT_CHECKED"))
            self._watched_goal = record["id"] if phase not in {"completed", "cancelled", "failed", "partial", "operator_required"} else None
            friendly = {"preparing": "preparing", "routed": "routed", "executing": "working", "verifying": "checking results", "paused": "paused", "cancel_requested": "cancellation in progress"}
            for node in self.query("#work-progress"): node.update(f"Task {friendly.get(phase, phase)} · /goals {record['id']}")
            return
        self._watched_goal = record["id"] if record["state"] in {"running", "queued"} else None
        counts = record.get("progress", {})
        line = (f"Work {record['state']} · {counts.get('files_seen', 0)} found · "
                f"{counts.get('files_read', 0)} read · {counts.get('skipped', 0)} skipped · "
                f"{counts.get('unreadable', 0)} unreadable · /goals {record['id']}")
        for node in self.query("#work-progress"):
            node.update(line)

    async def _refresh_conversations(self) -> None:
        view = self.query_one("#conversation-list", ListView)
        await view.clear()
        self._conversation_items.clear()
        items = []
        for index, conversation in enumerate(self.store.list()[:100]):
            item_id = f"chat-{index}"
            self._conversation_items[item_id] = conversation.id
            prefix = "◆ " if conversation.pinned else "  "
            items.append(ListItem(Label(prefix + conversation.title), id=item_id))
        if items:
            await view.extend(items)

    def _restore_transcript(self) -> None:
        if not self.active_id:
            self.transcript_text = ""
        else:
            blocks = []
            for message in self.store.recent(self.active_id, 100):
                label = friendly_model(message.model or self.model)
                blocks.append(message.content if message.role == "user" else f"**{label}**\n\n{message.content}")
            self.transcript_text = "\n\n---\n\n".join(blocks)
        self._paint_transcript()

    def _paint_transcript(self) -> None:
        if self._paint_timer is not None:
            self._paint_timer.stop()
            self._paint_timer = None
        if not self.query("#transcript"):
            return  # Shutdown may close a cancelled generation after unmount.
        visible = self.transcript_text or "Type a message below. Plain text chats immediately; `/help` shows controls."
        scroller = self.query_one("#transcript-scroll", VerticalScroll)
        follow = scroller.scroll_y >= scroller.max_scroll_y - 2
        container = self.query_one("#transcript", Vertical)
        blocks = visible.split("\n\n---\n\n")
        for index, block in enumerate(blocks):
            if index >= len(self._message_nodes):
                node = Static(RichMarkdown(block), classes="message-block")
                self._message_nodes.append(node)
                container.mount(node)
            elif index >= len(self._painted_blocks) or block != self._painted_blocks[index]:
                self._message_nodes[index].update(RichMarkdown(block))
        for node in self._message_nodes[len(blocks):]: node.remove()
        self._message_nodes = self._message_nodes[:len(blocks)]
        self._painted_blocks = blocks
        self._last_paint = time.monotonic()
        if follow:
            self.call_after_refresh(scroller.scroll_end, animate=False)

    def _append(self, markdown: str) -> None:
        self.transcript_text += ("\n\n---\n\n" if self.transcript_text else "") + markdown
        self._paint_transcript()

    def _set_status(self, value: str) -> None:
        self.status_text = value
        for status in self.query("#generation-status"):
            status.update(value)

    def _set_diagnostics(self, lines):
        self._last_diagnostics = list(lines)
        for diagnostics in self.query("#diagnostics"):
            diagnostics.update(RichMarkdown("\n\n".join(self._last_diagnostics)))

    def _update_locality(self) -> None:
        """Mounted UI refresh; state itself stays valid in injected unit tests."""
        try:
            self.query_one("#locality", Static).update(self._locality_text())
        except Exception:
            pass

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        raw = event.value
        event.input.value = ""
        if not raw.strip() or self._generating:
            return
        parsed = self._parse_terminal_input(raw)
        if isinstance(parsed, ChatInput):
            self._generate(parsed.text)
        else:
            await self._command(parsed)

    def _parse_terminal_input(self, raw: str) -> ChatInput | SlashCommand:
        """Use the shared catalog resolver only for an unprefixed model line."""
        from li.work_intent import parse_work_intent
        intent = parse_work_intent(raw)
        if intent:
            if intent["needs_root"]:
                return SlashCommand("scan-scope", "")
            return SlashCommand(intent["kind"], intent["objective"] if intent["kind"] == "goal" else intent["root"] or "")
        def resolve(value: str):
            try:
                return self._operator().resolve_result(value)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                return None
        return parse_input(raw, model_resolver=resolve)

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        if self._generating:
            self._set_status("Cancel or finish this response before switching chats")
            return
        if event.item.id in self._conversation_items:
            self.active_id = self._conversation_items[event.item.id]
            self._restore_transcript()
            self.query_one("#composer", Input).focus()

    def _ensure_conversation(self, title: str) -> str:
        if not self.active_id:
            try:
                result = self._operator().new_conversation(title.strip()[:72] or "New conversation")
                conversation = getattr(result, "conversation", None)
                if conversation is None:
                    raise RuntimeError("operator conversation unavailable")
                self.active_id = conversation.id
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                # The terminal remains usable, but makes the lack of shared
                # project association explicit rather than silently claiming it.
                conversation = self.store.create(title.strip()[:72] or "New conversation")
                self.active_id = conversation.id
                self.status_text = "Conversation association NOT_CHECKED"
        return self.active_id

    @work(exclusive=True, group="generation")
    async def _generate(self, text: str, retrieval=False) -> None:
        conversation_id = self._ensure_conversation(text)
        base = self.transcript_text + ("\n\n---\n\n" if self.transcript_text else "") + text
        self.transcript_text = base
        self._paint_transcript()
        self._generating = True
        composer = self.query_one("#composer", Input)
        composer.disabled = True
        self.query_one("#conversation-list", ListView).disabled = True
        self._service = self.service_factory(self.store)
        partial = ""
        actual = self.model
        friendly = friendly_model(actual)
        self._stream_timing = {}
        receipts: list[str] = []
        shown_sources: set[tuple[str, str, str]] = set()
        try:
            async for event in self._service.start(conversation_id, text, self.model,
                                                   self.num_ctx, self.root, retrieval):
                actual = event.actual_model
                if event.kind == "status":
                    state = str(event.data.get("state", "working")).capitalize()
                    note = event.data.get("note")
                    self._set_status(state + (f" · {note}" if note else ""))
                elif event.kind in {"delta", "snapshot"}:
                    partial = (partial if event.kind == "delta" else "") + str(event.data.get("content", ""))
                    provenance = f"**{friendly}**"
                    receipt_text = "\n\n".join(receipts)
                    self.transcript_text = base + f"\n\n---\n\n{provenance}\n\n{partial}"
                    if time.monotonic() - self._last_paint >= .05:
                        self._paint_transcript()
                    elif self._paint_timer is None:
                        self._paint_timer = self.set_timer(.05, self._paint_transcript)
                elif event.kind == "timing":
                    self._stream_timing = event.data
                elif event.kind == "provenance":
                    friendly = str(event.data.get("display_name", actual))
                    actual = str(event.data.get("route", actual))
                elif event.kind == "route_change":
                    receipts.append(
                        f"> **Route changed** · `{event.data.get('from')}` → `{event.data.get('to')}` "
                        f"({event.data.get('failure_kind')})"
                    )
                elif event.kind == "sources":
                    sources = event.data.get("sources")
                    valid = [item for item in sources if isinstance(item, dict) and all(isinstance(item.get(key), str) for key in ("label", "kind", "id"))] if isinstance(sources, list) else []
                    fresh = [item for item in valid if (item["label"], item["kind"], item["id"]) not in shown_sources]
                    for item in fresh: shown_sources.add((item["label"], item["kind"], item["id"]))
                    receipts.append("> **Sources** · " + (", ".join(item["label"] for item in fresh) if fresh else "NOT_CHECKED"))
                elif event.kind == "metadata":
                    details: list[str] = []
                    sources = event.data.get("sources")
                    if isinstance(sources, list) and sources:
                        fresh = [item for item in sources if isinstance(item, dict) and (item.get("label"), item.get("kind"), item.get("id")) not in shown_sources]
                        for item in fresh: shown_sources.add((item["label"], item["kind"], item["id"]))
                        if fresh: details.append("sources=" + ", ".join(str(item.get("label")) for item in fresh))
                    touched = event.data.get("touched")
                    if isinstance(touched, list):
                        details.append("touched=" + (", ".join(str(item) for item in touched) if touched else "none"))
                    checkpoint = event.data.get("checkpoint")
                    if isinstance(checkpoint, str):
                        details.append("checkpoint=" + checkpoint)
                    verification = event.data.get("verification")
                    if isinstance(verification, str):
                        details.append("verification=" + verification)
                    project = event.data.get("project")
                    if isinstance(project, dict): details.append("project=" + str(project.get("name")) + " (" + str(project.get("id")) + ")")
                    retrieval = event.data.get("retrieval")
                    if isinstance(retrieval, dict): details.append("retrieval=" + str(retrieval.get("status")) + "/" + str(retrieval.get("source_count")))
                    details.append("conversation=" + str(event.data.get("conversation_id", "NOT_CHECKED")))
                    diff = event.data.get("diff")
                    details.append("diff=" + (str(diff.get("status")) if isinstance(diff, dict) else "NOT_CHECKED"))
                    if details:
                        receipts.append("> **Verified receipt** · " + "; ".join(details))
                elif event.kind == "usage":
                    total = event.data.get("total_tokens")
                    self._set_status(f"Finalizing · {total} tokens" if total is not None else "Finalizing")
                elif event.kind == "done":
                    self._set_status(self.status_text.replace("Finalizing", "Ready"))
                    await self._refresh_conversations()
                elif event.kind == "cancelled":
                    self.transcript_text = base + (f"\n\n---\n\n**Partial response** · {friendly}\n\n{partial}" if partial else "")
                    self._append("> **Cancelled** — partial output was not saved as a completed answer.")
                    self._set_status("Cancelled · ready for the next prompt")
                elif event.kind == "error":
                    self.transcript_text = base + (
                        f"\n\n---\n\n**Partial response** · {friendly}\n\n{partial}"
                        if partial else ""
                    )
                    self._append(
                        f"> **Local generation failed:** {event.data.get('message', 'unknown error')}. "
                        "Partial output was not saved as a completed answer."
                    )
                    self._set_status("Generation failed · ready")
        finally:
            self._set_diagnostics([f"Model route: `{actual}`", *receipts])
            self._paint_transcript()
            if self._stream_timing:
                timing = self._stream_timing
                parts = []
                for key, label in (("loading_ms", "load"), ("first_activity_ms", "first activity"), ("first_token_ms", "first text")):
                    value = timing.get(key)
                    if isinstance(value, (int, float)): parts.append(f"{label} {value / 1000:.1f}s")
                speed = timing.get("tokens_per_second")
                if isinstance(speed, (int, float)):
                    parts.append(f"{speed:.1f} tok/s" + (" (includes reasoning)" if timing.get("generation_includes_reasoning") else ""))
                if parts: self._set_status(self.status_text + " · " + " · ".join(parts))
            self._generating = False
            composer.disabled = False
            for view in self.query("#conversation-list"):
                view.disabled = False
            composer.focus()

    async def _command(self, command: SlashCommand) -> None:
        spec = self.registry.get(command.name)
        if spec is None:
            suggestion = self.registry.suggestion(command.name)
            self._append(f"> Unknown command `/{command.name}`." + (f" Did you mean `/{suggestion}`?" if suggestion else " Try `/help`."))
            return
        argument = command.argument.strip()
        if command.name == "ask":
            if not argument:
                self._append("> Usage: `/ask question` for verified project retrieval")
            else:
                self._generate(argument, retrieval=True)
            return
        if command.name == "help":
            self._append(HELP)
        elif command.name == "scan-scope":
            self._append('> Choose the filesystem scope explicitly, for example `/scan E:\\` or `/scan "E:\\Projects"`. No scan has started.')
        elif command.name == "inspect":
            self.query_one("#inspector", Collapsible).collapsed = False
        elif command.name in {"goal", "goals", "scan", "pause", "resume-goal", "cancel-goal"}:
            from li import work_client
            try:
                if command.name in {"goal", "scan"}:
                    if command.name == "goal" and not argument:
                        self._append("> Usage: `/goal objective` in the selected project")
                        return
                    if command.name == "goal":
                        selected = self._operator().project(); project = getattr(selected, "project", None)
                        if getattr(selected, "kind", None) not in {"active", "selected", "partial"} or project is None:
                            self._append("> Select a registered project first with `/project PATH`; no task started.")
                            return
                        from li.tui_commands import parse_authorized_goal_argument
                        try:
                            parsed = parse_authorized_goal_argument(argument)
                        except ValueError as error:
                            self._append("> " + str(error))
                            return
                        request_identity = (
                            project.id,
                            parsed["objective"],
                            tuple(parsed["expected_artifacts"]),
                            tuple(item.get("target") for item in parsed["checks"]),
                        )
                        request_key = uuid.uuid4().hex if parsed["new_task"] else self._task_request_keys.setdefault(request_identity, uuid.uuid4().hex)
                        if parsed["new_task"]:
                            self._task_request_keys[request_identity] = request_key
                        record = await work_client.request("POST", "/v1/goals", {"objective": parsed["objective"], "kind": "authorized_task", "project_id": project.id, "request_key": request_key, "route_hint": "auto", "capabilities": parsed["capabilities"], "expected_artifacts": parsed["expected_artifacts"], "checks": parsed["checks"]})
                    else:
                        record = await work_client.request("POST", "/v1/goals", {"objective": "Scan selected root", "root": argument.strip('"') if argument else str(self.root), "kind": "scan"})
                    self._append(work_client.describe(record))
                    self._show_goal_progress(record)
                    self._set_status("Work saved · /goals shows durable progress")
                elif command.name == "goals":
                    if argument:
                        record = await work_client.request("GET", "/v1/goals/" + argument)
                        self._append(work_client.describe(record))
                        self._show_goal_progress(record)
                    else:
                        records = (await work_client.request("GET", "/v1/goals"))["goals"]
                        if records:
                            self._show_goal_progress(next((item for item in records if item["state"] in {"running", "queued"}), records[0]))
                        self._append("### Goals\n\n" + ("\n\n---\n\n".join(work_client.describe(record) for record in records) or "No goals yet. Use `/goal objective` or `/scan`."))
                else:
                    if not argument:
                        self._append(f"> Usage: `/{command.name} ID`")
                        return
                    action = {"pause": "pause", "resume-goal": "resume", "cancel-goal": "cancel"}[command.name]
                    record = await work_client.request("POST", f"/v1/goals/{argument}/{action}")
                    self._append(work_client.describe(record))
                    self._show_goal_progress(record)
            except Exception as exc:
                self._append(f"> Work request failed: {type(exc).__name__}: {str(exc)[:300]}")
        elif command.name == "quit":
            self.exit()
        elif command.name == "clear":
            self.action_clear_visible()
        elif command.name == "new":
            result = self._operator().new_conversation(argument or None)
            if result.conversation is not None:
                self.active_id = result.conversation.id
                self.transcript_text = ""
                self._paint_transcript()
                await self._refresh_conversations()
            self._append("\n".join(getattr(result, "details", ()) or ("New conversation ready" if result.kind == "selected" else "conversation=NOT_CHECKED",)))
        elif command.name == "conversations":
            from li.operator_service import present_conversation
            rows = self._operator().conversation_summaries()
            self._append("### Conversations\n\n" + "\n".join(present_conversation(item) for item in rows[:20]))
        elif command.name == "resume":
            result = self._operator().resume(argument)
            if result.conversation is not None and result.kind in {"selected", "partial"}:
                self.active_id = result.conversation.id
                self._restore_transcript()
            if getattr(result, "project", None) is not None:
                self.root = Path(result.project.root)
                self._update_locality()
            from li.tui import resumed_terminal_state
            self.model, self.num_ctx = resumed_terminal_state(self.model, self.num_ctx, result, self._operator())
            self._append("\n".join(getattr(result, "details", ()) or ("Conversation restored" if result.kind == "selected" else "conversation=NOT_CHECKED",)))
        elif command.name in {"project", "files"}:
            result = self._operator().project(argument or None)
            from li.operator_service import present_project
            if getattr(result, "project", None) is not None:
                self.root = Path(result.project.root)
                self._update_locality()
            self._append(present_project(result.project) if getattr(result, "project", None) is not None else "project=NOT_CHECKED")
        elif command.name == "find":
            from li.operator_service import present_find
            self._append("\n".join(present_find(self._operator().find(argument))))
        elif command.name == "audit":
            from li.operator_service import present_audit
            self._append("\n".join(present_audit(self._operator().audit(argument))))
        elif command.name in {"auto", "model", "load", "unload", "up", "down"}:
            from li.operator_service import interactive_command
            if self.is_mounted:
                self._set_status("Switching model…" if command.name == "model" and argument else "Working…")
            outcome = await asyncio.to_thread(interactive_command, command, service=self._operator(), controller=self._lifecycle())
            self._set_diagnostics(outcome.lines)
            if outcome.exit_code == 0 and command.name in {"auto", "model", "load", "up"}:
                choice = self._operator().current()
                from li.tui import model_target
                prior, self.model = self.model, model_target(choice)
                self.num_ctx = choice.num_ctx or self.num_ctx
                if self.active_id and prior != self.model:
                    self.store.record_switch(self.active_id, prior, self.model)
                self._update_locality()
            if outcome.exit_code == 0:
                self._append(f"> {getattr(choice, 'display_name', friendly_model(self.model))} ready. Model details are in `/inspect`." if command.name in {"auto", "model", "load", "up"}
                             else "> Model operation completed. Details are in `/inspect`.")
            else:
                self._append("\n\n".join(outcome.lines) or "> Model operation was not confirmed. See `/inspect`.")
            if self.is_mounted:
                self._set_status("Ready" if outcome.exit_code == 0 else "Model operation failed · see details")
        elif command.name in {"models", "status", "gpu", "run"}:
            await self._informational_command(command.name, argument)

    async def _informational_command(self, name: str, argument: str) -> None:
        if name == "models":
            from li.operator_service import present_choice
            service = self._operator()
            values = service.choices()
            modes = [value for value in getattr(service, "all_choices", service.choices)()
                     if value.route.startswith("farm/operating:")]
            self._set_diagnostics(present_choice(value) for value in values)
            self._append("### Models\n\n" + "\n\n".join(f"{value.number}. {value.display_name}" + (" · unavailable" if not value.available else "") for value in values)
                         + "\n\nUse `models 1` through `models 9` to switch. Technical details: `/inspect`."
                         + ("\n\nLarger-context reasoning modes (slower first answer):\n\n" +
                            "\n\n".join(f"{value.display_name}: `/model {value.route}`" for value in modes) if modes else ""))
        elif name in {"status", "gpu"}:
            from li import power
            if name == "status":
                from li.tui import shared_command
                from li.cli import _runner_pids
                outcome = shared_command("status", "", service=self._operator(), controller=self._lifecycle(),
                                         status_provider=self.status_provider or power.status,
                                         gateway_provider=self.gateway_provider or power.gateway,
                                         tournament_provider=self.tournament_provider or _runner_pids)
                self._append("### Status\n\n" + "\n".join(outcome.lines))
            else:
                from li.operator_service import present_status_facts
                value = (self.status_provider or power.gpu)()
                self._append("### Gpu\n\n" + "\n".join(present_status_facts(value if isinstance(value, dict) else {})))
        elif name == "run":
            from li.tui import tournament_state
            self._append("### Tournament\n\n" + await asyncio.to_thread(tournament_state))
    async def action_cancel_generation(self) -> None:
        if self._service and self._generating:
            self._set_status("Cancelling…")
            await self._service.cancel()

    def action_toggle_sidebar(self) -> None:
        self.query_one("#sidebar", Vertical).toggle_class("hidden")

    def action_model_command(self) -> None:
        composer = self.query_one("#composer", Input)
        composer.value = "/model "
        composer.focus()

    def action_clear_visible(self) -> None:
        self.transcript_text = ""
        self._paint_transcript()
        self._set_status("View cleared · history preserved")


def run(model: str, num_ctx: int, root: str | Path) -> int:
    LocalIntelligenceApp(model, num_ctx, root).run()
    return 0
