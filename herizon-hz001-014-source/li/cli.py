"""`li` — the local intelligence command.

    li                 interactive terminal (warms by default; use shell --cold to skip)
    li up              load the model into VRAM and keep it warm
    li down | off      evict every model and hand the VRAM back
    li status          daemon, GPU, resident models
    li ask "question"  one-shot RAG answer with citations, then exit

`down` refuses while a tournament is running unless forced. The farm and this
UI share one 16 GiB card, and evicting a model out from under a benchmark cell
does not just slow it -- it changes what that cell measured, silently, after the
fact. A convenience command must not be able to corrupt a measurement.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from li import power                                        # noqa: E402
from li.rag.index import MAX_FILES                          # noqa: E402

# Exact tag of the manifest-matched strict winner.  Experimental/manual sets
# remain selectable through `li sets`/`li load`, but a bare terminal must not
# silently start a retired generic 4B model.
DEFAULT_MODEL = "hf.co/mradermacher/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K"
DEFAULT_NUM_CTX = 32768
CONVERSATIONS_PATH = Path(__file__).resolve().parents[1] / "state" / "conversations.sqlite3"
RESULTS_PATH = Path(__file__).resolve().parents[1] / "results"
MODEL_SET_STATE_PATH = CONVERSATIONS_PATH.with_name("active_model_set.json")


def _operator_service():
    """Task-5 operator selection is settings-only; it never loads weights."""
    from server.settings import SettingsStore
    from li.operator_catalog import operator_choices, operating_choices
    from li.conversations import ConversationStore
    from li.operator_service import ActiveConversationStore, OperatorService
    from li.projects import ProjectStore
    root = Path(__file__).resolve().parents[1]
    return OperatorService(lambda: operator_choices(RESULTS_PATH),
                           variants_for_choices=lambda base: operating_choices(RESULTS_PATH, base_choices=base),
                           settings=SettingsStore(CONVERSATIONS_PATH.with_name("client_settings.json"), retrieval_root=root),
                           residency=lambda: tuple(str(item.get("name", "")) for item in power.loaded()),
                           project_store=lambda: ProjectStore(CONVERSATIONS_PATH.with_name("projects.sqlite3")),
                           conversation_store=lambda: ConversationStore(CONVERSATIONS_PATH),
                           active_conversations=ActiveConversationStore(_active_conversation_path()),
                           file_operation_factory=_audit_file_operation_factory,
                           audit_analyzer=_gateway_audit_analyzer)


def _audit_file_operation_factory(project_root: str):
    """Create audit-only state lazily, outside the selected project."""
    from li.file_operations import FileOperationService
    if "XDG_STATE_HOME" in os.environ:
        base = Path(os.environ["XDG_STATE_HOME"])
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    state_root = base / "local_ai_farm" / "audit_state"
    return FileOperationService([project_root], state_root=state_root)


def _gateway_audit_analyzer(relative_path: str, project_root: str):
    """Fail closed unless the local gateway advertises reviewed-read-only v1."""
    try:
        if (not isinstance(relative_path, str) or not relative_path.strip() or len(relative_path) > 512
                or any(ord(char) < 32 for char in relative_path)):
            return None
        headers = power.gateway_authorization_header()
        if not isinstance(headers, dict) or not isinstance(headers.get("Authorization"), str) or not headers["Authorization"].startswith("Bearer "):
            return None
        with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8077/v1/capabilities", headers=headers), timeout=2) as response:
            capabilities = json.loads(response.read(131_072).decode("utf-8"))
        reviewed = capabilities.get("reviewed_read_only") if isinstance(capabilities, dict) else None
        if not isinstance(reviewed, dict) or reviewed.get("version") != 1:
            return None
        prompt = ("Perform a static read-only audit. Do not execute files, write files, run tests, or use a shell. "
                  "Target project-relative path: " + json.dumps(relative_path, ensure_ascii=True))
        body = {"model": "farm/auto", "stream": False, "reviewed_read_only": True,
                "workspace": project_root, "messages": [{"role": "user", "content": prompt}],
                "routing_metadata": {"task_type": "read_only_audit", "needs_tools": True, "needs_write": False,
                                     "needs_test": False, "needs_review": True}}
        request = urllib.request.Request("http://127.0.0.1:8077/v1/chat/completions", data=json.dumps(body).encode("utf-8"),
                                         headers={**headers, "Content-Type": "application/json"}, method="POST")
        # Match the gateway's bounded recipe deadline rather than abandoning a
        # safely admitted audit thirty seconds into a normal long review.
        with urllib.request.urlopen(request, timeout=900) as response:
            payload = json.loads(response.read(262_144).decode("utf-8"))
        farm = payload.get("farm") if isinstance(payload, dict) else None
        choices = payload.get("choices") if isinstance(payload, dict) else None
        text = choices[0].get("message", {}).get("content") if isinstance(choices, list) and choices else None
        route_info = farm.get("route") if isinstance(farm, dict) else None
        route = route_info.get("selected_route") if isinstance(route_info, dict) else None
        if route is None and isinstance(farm, dict):
            route = farm.get("arm")
        if not (isinstance(farm, dict) and farm.get("reviewed_read_only") is True and farm.get("checkpoint") is None
                and farm.get("touched") == [] and isinstance(text, str) and text.strip()
                and isinstance(route, str) and re.fullmatch(r"(?:farm/[A-Za-z0-9_.:-]{1,160}|arm[0-9]{1,3})", route)):
            return None
        from li.operator_catalog import operator_choices
        matched = next((choice for choice in operator_choices(RESULTS_PATH) if choice.route == route), None)
        friendly = matched.display_name if matched is not None else (f"Farm recipe {route}" if route.startswith("arm") else None)
        if not isinstance(friendly, str) or not friendly.strip() or _FIND_SECRET.search(friendly):
            return None
        model = payload.get("model")
        if not isinstance(model, str) or not model.strip() or len(model) > 160 or _FIND_SECRET.search(model):
            return None
        return {"text": text[:2000], "provenance": f"gateway:{model}", "route": route, "friendly_route": friendly}
    except (OSError, ValueError, TypeError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        return None


class _PowerLifecyclePort:
    def tournament_pids(self): return _runner_pids()
    def resident(self): return tuple(str(item.get("name", "")) for item in power.loaded())
    def validate_choice(self, choice):
        if choice.route.startswith("farm/operating:"):
            from li.operating_registry import load_operating_profile, validate_operating_residency
            profile = load_operating_profile(choice.route.removeprefix("farm/operating:"))
            if (choice.tags != (profile.model,) or choice.num_ctx != profile.context_tokens
                    or getattr(choice, "num_batch", None) != profile.num_batch):
                raise ValueError("operating selection differs from measured profile")
            return validate_operating_residency(profile, power._api("/api/ps", timeout=5)["models"], power._gpu_once())
    def load(self, tag, *, num_ctx, force=False, num_batch=None):
        if self.tournament_pids() and not force: raise RuntimeError("tournament ownership")
        residents = power.loaded()
        # /api/ps exposes context but not the active batch. An explicit measured
        # batch must reach the runtime even when the tag/context already match.
        if num_batch is None and any(item.get("name") == tag and item.get("context_length") == num_ctx for item in residents):
            return {"ok": True, "loaded": [item.get("name") for item in residents], "already_resident": True}
        # Batch-bound operating profiles have separate fresh actual-free
        # admission in validate_choice. Utilization windows are reporting,
        # not admission, and need not delay every warm interactive request.
        options = {"num_batch": num_batch, "telemetry": False} if num_batch is not None else {}
        result = power.up(tag, num_ctx=num_ctx, **options)
        if isinstance(result, dict) and result.get("ok") is False:
            raise RuntimeError("power load was not accepted")
        return result
    def unload(self, tag, *, force=False):
        if self.tournament_pids() and not force: raise RuntimeError("tournament ownership")
        result = power.down(models=(tag,))
        if isinstance(result, dict) and result.get("still_requested"):
            raise RuntimeError("power unload retained requested tags")
        return result
    def release_all(self, *, force=False):
        if self.tournament_pids() and not force: raise RuntimeError("tournament ownership")
        result = power.down(models=None)
        if isinstance(result, dict) and result.get("still_requested"):
            raise RuntimeError("power release retained requested tags")
        return result


def _lifecycle_controller():
    from li.operator_service import LifecycleController
    return LifecycleController(_PowerLifecyclePort(), MODEL_SET_STATE_PATH,
                               choices=lambda: _operator_service().all_choices())


def _choice_line(choice, *, resident_tags=()) -> str:
    from li.operator_service import present_choice
    return present_choice(choice, resident_tags=tuple(resident_tags))


def cmd_auto(_a) -> int:
    choice = _operator_service().select("farm/auto")
    if choice is None:
        print("li: Auto selection unavailable", file=sys.stderr); return 1
    print(choice.display_name)
    return 0


def cmd_models(_a) -> int:
    if getattr(_a, "selection", None) is not None:
        return cmd_model(_a)
    service = _operator_service(); choices = service.choices()
    resident_tags = tuple(getattr(service, "resident_tags", lambda: ())())
    print("Primary")
    for choice in choices:
        if choice.group == "primary": print(_choice_line(choice, resident_tags=resident_tags))
    print("Advanced (manual/experimental)")
    for choice in choices:
        if choice.group != "primary": print(_choice_line(choice, resident_tags=resident_tags))
    variants = [choice for choice in getattr(service, "all_choices", service.choices)()
                if choice.route.startswith("farm/operating:")]
    if variants:
        print("Larger-context reasoning modes (manual; slower first answer)")
        for choice in variants:
            print(f"{choice.display_name}: li model {choice.route}")
    return 0


def cmd_model(a) -> int:
    from li.operator_service import interactive_command
    from li.tui_commands import SlashCommand
    service = _operator_service()
    if a.selection is None:
        print(_choice_line(service.current())); return 0
    print("Switching model (unloading previous Local Intelligence models, then loading selected choice)…", flush=True)
    outcome = interactive_command(SlashCommand("model", str(a.selection)), service=service,
                                  controller=_lifecycle_controller())
    print("\n".join(outcome.lines))
    return outcome.exit_code


def cmd_load(a) -> int:
    service = _operator_service()
    outcome = None if a.selection is None else service.resolve_result(a.selection)
    choice = service.current() if outcome is None else outcome.choice
    if choice is None or not choice.available:
        if outcome and outcome.kind == "ambiguous": print("li: ambiguous model choice; candidates: " + ", ".join(outcome.candidates), file=sys.stderr)
        elif outcome and outcome.choice: print(f"li: {outcome.choice.display_name} unavailable: {outcome.choice.reason}", file=sys.stderr)
        else: print("li: invalid model choice", file=sys.stderr)
        return 2
    def commit():
        if service.select(choice.route) is None: raise RuntimeError("settings selection refused")
    receipt = _lifecycle_controller().load(choice, force=a.force,
        commit=commit)
    if receipt.status in {"loaded", "deferred"}:
        print(f"{choice.display_name}: {receipt.status}"); return 0
    if receipt.status == "refused":
        print("li: tournament ownership refused load", file=sys.stderr); return 2
    cleanup_failed = ", ".join(getattr(receipt, "cleanup_failed", ()) or ()) or "none"
    print(f"li: {choice.display_name}: {receipt.status}; tags={', '.join(receipt.tags)}; "
          f"cleanup_failed={cleanup_failed}; error={receipt.error or 'none'}", file=sys.stderr)
    return 1


def _safe_lifecycle_error(value) -> str:
    """Render controller-owned error codes without accidentally publishing text."""
    if not isinstance(value, str) or not value or len(value) > 96:
        return "redacted"
    folded = value.casefold()
    if any(marker in folded for marker in ("secret", "token", "password", "bearer", "authorization")):
        return "redacted"
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-,")
    return value if all(character in allowed for character in value) else "redacted"


def cmd_unload(a) -> int:
    """Release validated managed tags, or guarded all-local residency."""
    all_local = bool(a.all)
    scope = "all local models" if all_local else "managed choice"
    try:
        receipt = _lifecycle_controller().unload(all=all_local, force=bool(a.force))
    except (OSError, RuntimeError) as exc:
        print(f"li: {scope}: operation failure; residual=unknown; error={type(exc).__name__}", file=sys.stderr)
        return 1
    if receipt.status == "refused":
        print("li: tournament ownership refused unload", file=sys.stderr)
        return 2
    tags = ", ".join(receipt.tags) or "none"
    error = _safe_lifecycle_error(getattr(receipt, "error", None)) if getattr(receipt, "error", None) else "none"
    if receipt.status in {"unloaded", "already-absent", "no-managed"}:
        print(f"{scope}: {receipt.status}; unloaded={tags}; residual=none; error={error}")
        return 0
    print(f"li: {scope}: {receipt.status}; unloaded=none; residual={tags}; error={error}", file=sys.stderr)
    return 1


def _conversation_store():
    from li.conversations import ConversationStore
    return ConversationStore(CONVERSATIONS_PATH)


def _active_conversation_path() -> Path:
    return CONVERSATIONS_PATH.with_name("active_conversation.txt")


def _active_conversation_store():
    from li.operator_service import ActiveConversationStore
    return ActiveConversationStore(_active_conversation_path())


def active_conversation_id() -> str | None:
    candidate = _active_conversation_store().read()
    if candidate is None:
        return None
    try:
        known = {conversation.id for conversation in _conversation_store().list()}
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate if candidate in known else None


def _set_active_conversation(conversation_id: str) -> None:
    known = tuple(conversation.id for conversation in _conversation_store().list())
    _active_conversation_store().write(conversation_id, known_ids=known)


def record_turn(store, conversation_id: str, user_content: str, assistant_content: str,
                model: str):
    """Append immutable raw turns and preserve provenance when the model changes."""
    return store.record_turn(conversation_id, user_content, assistant_content, model)


def record_active_turn(user_content: str, assistant_content: str, model: str) -> bool:
    """Persist a completed turn when the operator has selected a conversation."""
    conversation_id = active_conversation_id()
    if not conversation_id:
        return False
    record_turn(_conversation_store(), conversation_id, user_content, assistant_content, model)
    return True


def _active_model_set() -> dict:
    try:
        value = json.loads(MODEL_SET_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def default_model_context() -> tuple[str, int]:
    """Use an active explicit set first, then the operator-selected Qwen 3.8.

    A legacy fallback keeps the terminal usable before a selection artifact
    exists; it must never overrule an explicit `li load <set>` choice.
    """
    from li.model_sets import default_set, load_catalog
    catalog = load_catalog(RESULTS_PATH)
    active = _active_model_set()
    # New numbered switches write a route receipt, not the retired set_id.
    if isinstance(active.get("route"), str) and active.get("status") == "loaded":
        from li.operator_catalog import all_operator_choices
        choice = next((item for item in all_operator_choices(RESULTS_PATH) if item.route == active["route"]), None)
        if choice is not None and choice.available and tuple(active.get("tags", ())) == choice.tags:
            return choice.route, choice.num_ctx or 16384
    active_id = active.get("set_id")
    active_tags = tuple(str(tag) for tag in active.get("tags", []) if isinstance(tag, str))
    active_set = catalog.get(active_id) if isinstance(active_id, str) else None
    if active_set and active_set.tags == active_tags and len(active_set.tags) == 1:
        return active_set.tags[0], active_set.num_ctx
    preferred = catalog.get("qwen38-q2-16k")
    if preferred and len(preferred.tags) == 1:
        return preferred.tags[0], preferred.num_ctx
    winner = default_set(RESULTS_PATH)
    if winner:
        return winner.tags[0], winner.num_ctx
    return DEFAULT_MODEL, DEFAULT_NUM_CTX


def _model_set_controller():
    from li.model_sets import load_catalog
    from li.set_controller import SetController
    active = _active_model_set()
    tags = tuple(str(tag) for tag in active.get("tags", []) if isinstance(tag, str))
    return SetController(load_catalog(RESULTS_PATH), power=power,
                         runner_pids=_runner_pids, active_tags=tags)


def _write_active_model_set(set_id: str, tags: tuple[str, ...]) -> None:
    MODEL_SET_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = MODEL_SET_STATE_PATH.with_suffix(".partial")
    temporary.write_text(json.dumps({"set_id": set_id, "tags": list(tags)}, sort_keys=True),
                         encoding="utf-8")
    temporary.replace(MODEL_SET_STATE_PATH)


def cmd_sets(_a) -> int:
    from li.model_sets import load_catalog
    catalog = load_catalog(RESULTS_PATH)
    for item in catalog.values():
        print(f"{item.id}\t{item.status}\tctx={item.num_ctx}\t" + ", ".join(item.tags))
    return 0


def cmd_load_set(a) -> int:
    try:
        receipt = _model_set_controller().load(a.set_id, force=a.force)
        _write_active_model_set(receipt.set_id, receipt.loaded)
    except (KeyError, RuntimeError) as exc:
        print(f"li: {exc}", file=sys.stderr)
        return 2
    print(f"loaded set {receipt.set_id}: " + ", ".join(receipt.loaded))
    return 0


def cmd_unload_set(a) -> int:
    try:
        receipt = _model_set_controller().unload(force=a.force)
    except RuntimeError as exc:
        print(f"li: {exc}", file=sys.stderr)
        return 2
    try:
        MODEL_SET_STATE_PATH.unlink(missing_ok=True)
    except OSError as exc:
        print(f"li: model-set state could not be cleared ({type(exc).__name__})", file=sys.stderr)
        return 1
    print("unloaded set: " + ", ".join(receipt.unloaded))
    return 0


def cmd_kill(a) -> int:
    """Compatibility alias for the same guarded all-local controller action."""
    return cmd_unload(argparse.Namespace(all=True, force=bool(a.force)))


_SAFE_CONVERSATION_DETAILS = frozenset({"project=NOT_CHECKED", "model=NOT_CHECKED",
                                        "pointer=NOT_CHECKED", "conversation=NOT_CHECKED"})


def _conversation_details(result) -> str:
    details = tuple(detail for detail in getattr(result, "details", ()) if detail in _SAFE_CONVERSATION_DETAILS)
    return ", ".join(details) if details else "NOT_CHECKED"


def _project_label(project) -> str:
    if project is None:
        return "NOT_CHECKED"
    from li.operator_service import present_project
    return present_project(project)


def cmd_project(a) -> int:
    result = _operator_service().project(a.selection)
    if result.kind in {"active", "selected"}:
        print(_project_label(result.project))
        return 0
    if result.kind == "refused":
        print("li: invalid or unsafe project", file=sys.stderr)
        return 2
    if result.kind == "partial":
        print(f"li: {_project_label(result.project)}; {_conversation_details(result)}", file=sys.stderr)
        return 1
    print("li: project unavailable" if result.kind == "unavailable" else "li: no active project", file=sys.stderr)
    return 1


def cmd_new(a) -> int:
    result = _operator_service().new_conversation(a.title)
    if result.conversation is not None:
        print(result.conversation.id)
    if result.kind == "selected":
        return 0
    if result.kind == "refused":
        print("li: invalid conversation title", file=sys.stderr)
        return 2
    print(f"li: conversation incomplete; {_conversation_details(result)}", file=sys.stderr)
    return 1


def cmd_conversations(_a) -> int:
    from li.operator_service import present_conversation
    for conversation in _operator_service().conversation_summaries():
        print(present_conversation(conversation))
    return 0


def cmd_resume(a) -> int:
    result = _operator_service().resume(a.conversation_id)
    if result.kind == "selected":
        print(result.conversation.id)
        return 0
    if result.kind == "refused":
        print("li: unknown or invalid conversation", file=sys.stderr)
        return 2
    if result.conversation is not None:
        print(result.conversation.id)
    print(f"li: conversation resume incomplete; {_conversation_details(result)}", file=sys.stderr)
    return 1


_FIND_SAFE_SOURCE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_FIND_SECRET = re.compile(r"(?:password|passwd|secret|api[_-]?key|token|authorization)\s*[:=]|\bbearer\s+|-----BEGIN", re.I)


def _find_bound(value) -> dict:
    """Render only scalar, bounded discovery facts; never an implementation path."""
    if not isinstance(value, dict):
        return {}
    safe = {}
    for key, item in value.items():
        if not isinstance(key, str) or not _FIND_SAFE_SOURCE.fullmatch(key):
            continue
        if isinstance(item, bool) or isinstance(item, int) or item is None:
            safe[key] = item
        elif isinstance(item, str) and _FIND_SAFE_SOURCE.fullmatch(item):
            safe[key] = item
    return safe


def _find_relative_path(value, root) -> str | None:
    if not isinstance(value, str) or not isinstance(root, str):
        return None
    path = value.replace("\\", "/").rstrip("/")
    base = root.replace("\\", "/").rstrip("/")
    if not path or not base or not path.casefold().startswith(base.casefold() + "/"):
        return None
    relative = path[len(base):].lstrip("/")
    if (not relative or ".." in relative.split("/") or _FIND_SECRET.search(relative)
            or relative.casefold().startswith((".env", ".ssh/", ".git/"))):
        return None
    return relative


def cmd_find(a) -> int:
    """Render the shared bounded discovery receipt without exposing raw paths."""
    description = " ".join(a.description)
    try:
        result = _operator_service().find(description)
    except (OSError, RuntimeError, ValueError, TypeError):
        print("li: discovery unavailable", file=sys.stderr)
        return 1

    qrag_ready = getattr(result, "qrag_ready", None)
    qrag_outcome = getattr(result, "qrag_outcome", "NOT_CHECKED")
    qrag_status = getattr(result, "qrag_status", None) or "NOT_CHECKED"
    qrag_truth = getattr(result, "qrag_truth", None) or "NOT_CHECKED"
    print(f"Q-RAG: ready={qrag_ready}; outcome={qrag_outcome}; status={qrag_status}; truth={qrag_truth}")
    chain = tuple(part for part in getattr(result, "source_chain", ())
                  if isinstance(part, str) and _FIND_SAFE_SOURCE.fullmatch(part))
    print("source_chain: " + (" -> ".join(chain) if chain else "NOT_CHECKED"))
    print("qrag_bound: " + json.dumps(_find_bound(getattr(result, "qrag_bound", {})), sort_keys=True, separators=(",", ":")))
    print("manifest_bound: " + json.dumps(_find_bound(getattr(result, "manifest_bound", {})), sort_keys=True, separators=(",", ":")))
    print("live_bound: " + json.dumps(_find_bound(getattr(result, "live_bound", {})), sort_keys=True, separators=(",", ":")))
    warnings = tuple(item for item in getattr(result, "warnings", ())
                     if isinstance(item, str) and _FIND_SAFE_SOURCE.fullmatch(item))
    print(f"overall: completeness={getattr(result, 'completeness', 'NOT_CHECKED')}; "
          f"persistence={getattr(result, 'persistence', 'NOT_CHECKED')}; "
          f"skipped={getattr(result, 'skipped_count', 0) if isinstance(getattr(result, 'skipped_count', 0), int) else 0}; "
          f"warnings={','.join(warnings) if warnings else 'none'}")
    for hit in getattr(result, "hits", ()):
        relative = _find_relative_path(getattr(hit, "path", None), getattr(result, "project_root", None))
        digest = getattr(hit, "sha256", None)
        source = getattr(hit, "source", None)
        if relative is None or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or not _FIND_SAFE_SOURCE.fullmatch(str(source or "")):
            continue
        start, end = getattr(hit, "line_start", None), getattr(hit, "line_end", None)
        lines = "none" if not isinstance(start, int) or not isinstance(end, int) else (str(start) if start == end else f"{start}-{end}")
        excerpt = getattr(hit, "excerpt", "")
        excerpt = excerpt.replace("\r", " ").replace("\n", " ")[:500] if isinstance(excerpt, str) else ""
        if _FIND_SECRET.search(excerpt):
            continue
        print(f"hit: source={source}; path={relative}; sha256={digest}; lines={lines}; excerpt={excerpt}")
    if getattr(result, "kind", "") == "refused":
        print("li: find refused by policy", file=sys.stderr)
        return 2
    if (getattr(result, "truth", None) == "CONFIRMED" and getattr(result, "completeness", None) == "CONFIRMED"
            and getattr(result, "persistence", None) == "CONFIRMED" and not getattr(result, "truncated", True)):
        return 0
    return 1


def cmd_audit(a) -> int:
    try:
        result = _operator_service().audit(a.path)
    except (OSError, RuntimeError, ValueError, TypeError):
        print("li: audit unavailable", file=sys.stderr); return 1
    if result.kind == "refused":
        print("li: audit path refused", file=sys.stderr); return 2
    from li.operator_service import present_audit
    print(*present_audit(result), sep="\n")
    if result.text and not _FIND_SECRET.search(result.text): print(result.text[:2000])
    safe_warnings = tuple(str(item)[:160] for item in getattr(result, "warnings", ())
                          if isinstance(item, str) and item and not _FIND_SECRET.search(item))
    if safe_warnings:
        print("warnings=" + ", ".join(safe_warnings))
    return 0 if result.integrity == result.analysis == result.persistence == "CONFIRMED" and not result.truncated else 1



def _harness_line() -> str:
    """Working tree vs the harness the live run is stamping on its rows.

    Reads the live hash from the newest row rather than recomputing it: what the
    run records is the only thing a later analysis can group by, and a process
    that started hours ago is not affected by an edit made since (§243).
    """
    try:
        import json
        from farm.bench.runner import harness_hash
        from farm import config as _cfg

        tree = harness_hash()
        live = None
        p = _cfg.ROOT / "results/tournament.jsonl"
        # The window GROWS until it holds a whole row. A fixed 8,192 bytes was a
        # guess at "enough to contain a line" and never was: rows here run
        # 11-18 KB, so every read landed mid-record and the comparison silently
        # reported "no live row" -- a constant standing in for a measurement,
        # which is the defect this log keeps finding elsewhere.
        back = 32_768
        while back <= 1_048_576 and live is None:
            with p.open("rb") as fh:
                fh.seek(0, 2)
                end = fh.tell()
                fh.seek(max(0, end - back))
                tail = fh.read().decode(errors="ignore").strip().splitlines()
            for line in reversed(tail):
                try:
                    live = json.loads(line).get("harness_git_sha_or_hash")
                except Exception:                              # noqa: BLE001, PERF203
                    continue
                if live:
                    break
            if live is None and back >= end:
                break
            back *= 2
        if not live:
            return "harness: working tree " + tree + " (no live row to compare)"
        if live == tree:
            return f"harness: {tree} — working tree matches the running experiment"
        return (f"harness: working tree {tree} != running {live}\n"
                f"         EDITED MID-RUN. Rows stay clean (the hash is fixed at "
                f"launch), but a restart now SPLITS THE BUILD (SPEC 243).")
    except Exception as e:                                     # noqa: BLE001
        return f"harness: unavailable ({type(e).__name__})"


def _runner_pids() -> list[str]:
    """Delegates to `power.runner_pids` -- one definition, not two (§235)."""
    return power.runner_pids()


def _would_evict(model: str) -> str | None:
    """Reason a warm-up would disturb someone else's work, or None.

    The dangerous action here is the ORDINARY one. `down` was guarded from the
    start because evicting is obviously destructive; `up` was not, and `up` is
    what bare `li` does on every launch. Measured on this box: the tournament
    held `coder-14b` at 12,709 MiB with **3,287 MiB free**, and warming a 3.5 GB
    model does not fit -- so Ollama would evict the 14B mid-cell and the cell
    would record an ordinary-looking failure.

    Deliberately NOT an estimate of how much the model needs: SPEC 93 is a whole
    section about getting exactly that arithmetic wrong. The test is factual --
    is a tournament running, and is the model already resident? If it is already
    resident, warming it costs nothing and disturbs nobody.
    """
    pids = _runner_pids()
    if not pids:
        return None
    live = {m.get("name", "") for m in power.loaded()}
    stem = model.split(":")[0]
    if any(stem in name for name in live):
        return None                     # already resident: free, and safe
    return (f"a tournament is running (pid {pids[0]}) and {model} is not resident; "
            f"loading it could evict {', '.join(sorted(live)) or 'its models'} mid-cell")


def _cooperative_model(model: str) -> tuple[str, str | None]:
    """Pick a model that answers the question without evicting anyone's work.

    `_would_evict` guards `up` and the warm-up. It did NOT guard `ask` or `chat`,
    which is backwards twice over: those are the commands people actually run,
    and they load models by talking to Ollama directly, bypassing the farm's
    admission gate exactly as the warm-up did.

    Refusing is the wrong remedy here. The tournament runs for a day; a tool that
    declines to answer for a day is not a tool. So instead of refusing or
    evicting, **use what is already loaded**: if a tournament is running and the
    requested model is not resident, answer with the largest model that IS. That
    costs no VRAM, evicts nothing, and still answers.

    Returns (model_to_use, note_if_substituted).
    """
    why = _would_evict(model)
    if why is None:
        return model, None
    # NO `settle_s=0` HERE. An empty reading while a runner is live means the
    # tournament just evicted, and §305 measured what a cold load into that window
    # costs: a >=4B model dies 43.8% of the time against 6.8% warm (z=+6.05,
    # p=1.4e-09). The window was added for a different reason -- an empty reading
    # is ambiguous mid-cycle (§143/§202/§220/§234) -- and it turns out to guard
    # two failures. Pinned by a test on this CALL SITE, because every existing
    # test covers `loaded()` itself and would pass with the window switched off.
    live = sorted(power.loaded(), key=lambda m: -(m.get("size_vram") or m.get("size") or 0))
    if not live:
        return model, None          # nothing resident: loading evicts nobody
    pick = live[0].get("name")
    if not pick:
        return model, None
    return pick, (f"using the resident {pick} instead of {model}: a tournament is "
                  f"running and loading {model} could evict its model mid-cell")


def _need_daemon() -> bool:
    if power.daemon_up():
        return True
    print("local_intelligence: Ollama is not answering on "
          f"{power.host()}:11434\n  start it on Windows, then try again.",
          file=sys.stderr)
    return False


def _status_power_snapshot() -> dict:
    """Read daemon/GPU/residency once; this seam never mutates lifecycle state."""
    try:
        value = power.status()
    except (OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
        return {"kind": "unavailable", "error": type(exc).__name__}
    if not isinstance(value, dict):
        return {"kind": "unavailable", "error": "malformed"}
    models, daemon = value.get("models"), value.get("daemon")
    if not isinstance(models, (list, tuple)) or not isinstance(daemon, bool):
        return {"kind": "unavailable", "error": "models-malformed"}
    return {"kind": "ok", "daemon": daemon, "gpu": value.get("gpu"), "models": list(models)}


def _status_gateway_snapshot() -> dict:
    try:
        value = power.gateway()
    except (OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
        return {"kind": "unavailable", "error": type(exc).__name__}
    models = value.get("models") if isinstance(value, dict) else None
    if (not isinstance(value, dict) or not isinstance(value.get("up"), bool)
            or not isinstance(value.get("detail"), str)
            or (models is not None and (not isinstance(models, int) or isinstance(models, bool) or models < 0))):
        return {"kind": "unavailable", "error": "malformed"}
    return {"kind": "ok", "value": value}


def _status_selection_snapshot() -> dict:
    """Read the selected catalog route and validated receipt without repairing state."""
    try:
        service = _operator_service()
        try:
            choice = service.current(persist=False)
        except TypeError:  # Small fakes and pre-Task-5 service adapters.
            choice = service.current()
        managed = _lifecycle_controller().read_managed()
        if not isinstance(getattr(managed, "kind", None), str):
            return {"kind": "unavailable", "error": "managed-malformed"}
        return {"kind": "ok", "choice": choice, "managed": managed}
    except (OSError, RuntimeError, KeyError, StopIteration, TypeError, ValueError) as exc:
        return {"kind": "unavailable", "error": type(exc).__name__}


def _status_vram_gib(model: dict) -> str:
    value = model.get("vram_gib")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.2f} GiB"
    value = model.get("size_vram", model.get("size"))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value / (1024 ** 3):.2f} GiB"
    return "VRAM unknown"


def cmd_status(_a) -> int:
    """Render a strictly read-only, evidence-honest operator status snapshot."""
    degraded = False
    selection = _status_selection_snapshot()
    managed_tags = set()
    managed_kind = "unavailable"
    if selection.get("kind") == "ok":
        choice = selection["choice"]
        mode = "Auto" if choice.route == "farm/auto" else "manual" if getattr(choice, "manual_only", False) else "fixed"
        print(f"selection: {choice.display_name}")
        print(f"selection detail: mode={mode}; route={choice.route}")
        managed = selection["managed"]
        managed_kind = managed.kind
        if managed_kind == "valid":
            managed_tags = set(getattr(managed, "tags", ()))
            print("managed: valid" + ("; tags=" + ", ".join(sorted(managed_tags)) if managed_tags else ""))
        else:
            print(f"managed: {managed_kind}")
            degraded = managed_kind not in {"missing"}
    else:
        print("selection: unavailable")
        print(f"managed: unavailable ({selection.get('error', 'unknown')})")
        degraded = True

    try:
        pids = tuple(str(pid) for pid in _runner_pids())
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"farm:    tournament state unavailable ({type(exc).__name__})")
        degraded = True
        pids = ()

    power_snapshot = _status_power_snapshot()
    actual_names = set()
    residency_checked = False
    if power_snapshot.get("kind") != "ok":
        print("daemon:  DOWN")
        print("gpu:     telemetry unavailable")
        print("resident: unavailable")
        degraded = True
    elif not power_snapshot["daemon"]:
        print("daemon:  DOWN")
        print("gpu:     telemetry unavailable")
        print("resident: unavailable")
        degraded = True
    else:
        gpu = power_snapshot.get("gpu")
        if isinstance(gpu, dict):
            try:
                util, used, total, watts = (float(gpu["util_pct"]), int(gpu["used_mib"]),
                                            int(gpu["total_mib"]), float(gpu["power_w"]))
                low, high = gpu.get("util_min"), gpu.get("util_max")
                span = (f" (range {float(low):.0f}-{float(high):.0f}% over {gpu.get('samples', 1)})"
                        if low is not None and high is not None and low != high else "")
                print(f"gpu:     {util:.0f}%{span}  {used:,}/{total:,} MiB  {watts:.0f} W")
                if (high or 0) == 0 and pids:
                    print("         all samples read 0% while a runner is live — sampled "
                          "between cells, not idle")
            except (KeyError, TypeError, ValueError):
                print("gpu:     telemetry unavailable")
                degraded = True
        else:
            print("gpu:     telemetry unavailable")
            degraded = True
        print(f"daemon:  up ({power.host()}:11434)")
        rows = power_snapshot["models"]
        names = [model.get("name") for model in rows if isinstance(model, dict)]
        if (len(names) != len(rows) or any(not isinstance(name, str) or not name for name in names)
                or len(set(names)) != len(names)):
            print("resident: unavailable (malformed runtime rows)")
            degraded = True
        else:
            residency_checked = True
            actual_names = set(names)
            for model in rows:
                name = model["name"]
                ownership = "managed" if name in managed_tags else "unmanaged"
                print(f"resident: {name} ({_status_vram_gib(model)}; {ownership})")
        if residency_checked and not actual_names:
            print("resident: nothing")

    if managed_kind == "valid":
        if not residency_checked:
            print("managed residency: NOT_CHECKED")
            degraded = True
        else:
            missing = tuple(sorted(managed_tags - actual_names))
            if not missing:
                print("managed residency: complete")
            else:
                state = "partial" if actual_names & managed_tags else "absent"
                print(f"managed residency: {state}; missing={', '.join(missing)}")
                degraded = True

    gateway = _status_gateway_snapshot()
    if gateway.get("kind") != "ok":
        print(f"gateway: unavailable ({gateway.get('error', 'unknown')})")
        degraded = True
    else:
        value = gateway["value"]
        detail = value.get("detail") if isinstance(value.get("detail"), str) else "detail unavailable"
        if value["up"]:
            print(f"gateway: serving ({value.get('models', 'unknown')} recipes, {detail})")
        else:
            print(f"gateway: **DOWN** — {detail}; PyCharm's farm/* models will fail")
            degraded = True

    print(f"farm:    {'tournament RUNNING (pid ' + pids[0] + ')' if pids else 'no tournament running'}")
    return 1 if degraded else 0


def cmd_up(a) -> int:
    if not _need_daemon():
        return 1
    if a.model.startswith("farm/"):
        choice = _operator_service().resolve_result(a.model).choice
        if choice is None or not choice.available:
            print("selected route is unavailable", file=sys.stderr)
            return 1
        receipt = _lifecycle_controller().switch(choice, force=a.force)
        from li.operator_service import present_lifecycle
        print("\n".join(present_lifecycle(choice, receipt)))
        return 0 if receipt.status in {"loaded", "deferred"} else 1
    why = _would_evict(a.model)
    if why and not a.force:
        print(f"refusing: {why}.\n"
              "  Re-run with --force if you really mean it.", file=sys.stderr)
        return 2
    print(f"powering up {a.model} ...")
    r = power.up(a.model, num_ctx=a.num_ctx)
    b, af = r["before"], r["after"]
    if b and af:
        d = af["used_mib"] - b["used_mib"]
        print(f"loaded in {r['load_s']}s — VRAM {b['used_mib']:,} -> {af['used_mib']:,} MiB "
              f"({d:+,})")
    else:
        print(f"loaded in {r['load_s']}s")
    print("resident:", ", ".join(r["loaded"]) or "nothing")
    if not r.get("ok"):
        # The whole point of this command is that the model is now resident.
        # Saying "loaded" while /api/ps is empty is the failure it exists to avoid.
        print("power-up did NOT leave the model resident", file=sys.stderr)
        return 1
    return 0


def cmd_down(a) -> int:
    if not _need_daemon():
        return 1
    pids = _runner_pids()
    if pids and not a.force:
        print(f"refusing: a tournament runner is live (pid {pids[0]}).\n"
              "  Evicting its model mid-cell would change what that cell measured.",
              file=sys.stderr)
        # An ICON has no command line. The desktop shortcut runs `li down` with
        # no way to pass --force, so telling the user to "re-run with --force"
        # names a remedy they cannot reach from the path that hit the refusal.
        # When a human is present, ask them instead.
        if sys.stdin.isatty():
            try:
                ans = input("  Force anyway, evicting the tournament's model? [y/N] ")
            except (EOFError, KeyboardInterrupt):
                ans = ""
            if ans.strip().lower() in ("y", "yes"):
                print("  forcing — the running cell's measurement is now suspect.")
                a.force = True
            else:
                print("  left alone.")
                return 2
        else:
            print("  Re-run with --force if you really mean it.", file=sys.stderr)
            return 2
    try:
        with _lifecycle_controller()._exclusive():
            # Explicit stop must invalidate warm-residency intent before eviction,
            # under the same lease used by generation and model selection.
            MODEL_SET_STATE_PATH.unlink(missing_ok=True)
            r = power.down()
    except OSError as exc:
        print(f"power-down failed: could not record stop or release models: {exc}",
              file=sys.stderr)
        return 1
    if r["unloaded"]:
        print("unloaded:", ", ".join(r["unloaded"]))
    if r["still_loaded"]:
        print("STILL RESIDENT:", ", ".join(r["still_loaded"]), file=sys.stderr)
    freed = r.get("freed_mib")
    if freed is not None:
        print(f"freed {freed:,} MiB — now {r['after'].get('used_mib', 0):,} MiB in use")
    return 0 if not r["still_loaded"] else 1


def cmd_ask(a) -> int:
    root = Path(a.root).expanduser()
    # A path that does not exist, or is a file, is a MISTAKE -- almost always a
    # typo. Retrieving nothing from it and answering "the retrieved excerpts do
    # not answer this" is a lie with a confident shape: it is indistinguishable
    # from "your codebase genuinely does not cover this", which is the one thing
    # the user might actually act on.
    if not root.exists():
        print(f"li: no such directory: {root}", file=sys.stderr)
        return 2
    if not root.is_dir():
        print(f"li: not a directory: {root}\n"
              f"  --root takes the tree to search, not a file.", file=sys.stderr)
        return 2
    if not _need_daemon():
        return 1
    from li.rag.index import Index
    from li.rag.answer import answer
    root = root.resolve()
    from li.rag.index import TreeTooLarge
    try:
        ix, cached = Index.cached(root, refresh=a.refresh,
                                  max_files=a.max_files or MAX_FILES)
    except TreeTooLarge as e:
        print(f"li: {e}", file=sys.stderr)
        return 2
    model, note = _cooperative_model(a.model)
    if note:
        print(f"li: {note}", file=sys.stderr)
    if a.verbose:
        print(f"[{ix.n} chunks from {root}"
              f"{' (cached)' if cached else ''}]", file=sys.stderr)
    if ix.n == 0:
        # "Nothing was indexed" and "nothing was relevant" need different fixes.
        print(f"li: indexed 0 files under {root} — nothing to search.\n"
              f"  Is this the right tree? Indexable suffixes are code and docs.",
              file=sys.stderr)
        return 2
    res = answer(ix, a.question, model=model, k=8, keep=4)
    try:
        record_active_turn(a.question, res.text, model)
    except Exception as exc:  # a completed local answer must not be discarded on a journal fault
        print(f"li: conversation journal unavailable ({type(exc).__name__})", file=sys.stderr)
    print(res.text)
    if res.refused and note:
        # A refusal from a SUBSTITUTED model is ambiguous in the worst way: it
        # is indistinguishable from "your codebase does not cover this", which
        # is the one answer a user acts on (SPEC 112). The substitution was made
        # to avoid evicting a tournament's model, so the cost of that choice
        # must be stated where the refusal appears -- not only where the
        # substitution happened.
        print(f"\nli: that refusal came from {model}, substituted for "
              f"{a.model} because a tournament is running. It may be the "
              f"substitute's limit rather than the codebase's — re-ask when the "
              f"GPU frees up, or force the model with `li up --force`.",
              file=sys.stderr)
    if not res.citations and not res.refused and note:
        # THE SAME AMBIGUITY AS A REFUSAL, one step earlier. An answer with no
        # citations reads as "the retrieved excerpts did not support this", when
        # the substitute may simply not follow the citation format -- measured:
        # `qwen3:4b`, standing in for `qwen3.5:4b`, narrated its reasoning over
        # the right four files and emitted no `[file:line-line]` refs at all
        # (SPEC 345). The refusal case already says this; the UNCITED case is the
        # commoner one and said nothing.
        print(f"\nli: {model} answered without citations. It was substituted for "
              f"{a.model} because a tournament is running, and the substitute may "
              f"not follow the citation format — this is not evidence that the "
              f"excerpts lacked the answer. Re-ask when the GPU frees up.",
              file=sys.stderr)
    if res.citations:
        print("\nsources: " + "  ".join(res.citations))
        if res.widened:
            # Say which line numbers were REPAIRED rather than verified. A reader
            # who sees `FINDINGS.md:541-600` in the source list and
            # `[FINDINGS.md:592-594]` in the body deserves to know why they
            # differ, and that the narrower one was the model's invention.
            print("  (line numbers repaired to the excerpt actually retrieved: "
                  + ", ".join(f"{a} -> {b}" for a, b in res.widened[:4])
                  + ("…" if len(res.widened) > 4 else "") + ")")
    elif not res.refused:
        if res.rejected:
            # Name them. "No citations" beside a body full of `[file:line]` refs
            # reads as a display bug and gets ignored; naming the rejects tells
            # the reader which strings in the answer are not checkable.
            print(f"\n[{len(res.rejected)} citation(s) in this answer match no retrieved "
                  f"excerpt and could not be verified: "
                  + ", ".join(res.rejected[:6])
                  + ("…" if len(res.rejected) > 6 else "")
                  + "]\n[the wording may still be right — the line numbers are not]",
                  file=sys.stderr)
        else:
            print("\n[no citations — treat this answer as unsourced]", file=sys.stderr)
    return 0


def cmd_shell(a) -> int:
    if not _need_daemon():
        return 1
    why = _would_evict(a.model)
    if why and not a.cold:
        # Start cold rather than evict someone else's work. Said out loud: a
        # silent skip would leave the first question looking inexplicably slow.
        #
        # SPEC 368: AND THE SECOND LINE PREDICTED A COST THAT IS NEVER PAID.
        # It read "the first question will pay the load" -- which is what would
        # happen if `ask` loaded the requested model. It does not:
        # `_cooperative_model` answers with whatever is ALREADY resident, so no
        # load occurs, the answer is fast, and it comes from a DIFFERENT model
        # than the banner names. This is the first sentence a user of the desktop
        # icon reads, and it described behaviour the code deliberately avoids.
        # Say what actually happens, and name the stand-in when there is one.
        _res = sorted(power.loaded(),
                      key=lambda m: -(m.get("size_vram") or m.get("size") or 0))
        _pick = (_res[0].get("name") if _res else None)
        _next = (f"  Questions will be answered by the resident {_pick} instead — "
                 f"no load, and no eviction."
                 if _pick else
                 "  Nothing is resident, so the first question will pay the load.")
        print(f"not warming up — {why}.\n{_next}", flush=True)
    elif not a.cold:
        # Warm before handing over the prompt: a lazy first load makes the first
        # question look like a hang.
        print(f"powering up {a.model} ...", flush=True)
        try:
            if a.model.startswith("farm/"):
                choice = _operator_service().resolve_result(a.model).choice
                if choice is None or not choice.available:
                    raise RuntimeError("selected route is unavailable")
                receipt = _lifecycle_controller().switch(choice)
                if receipt.status not in {"loaded", "deferred"}:
                    raise RuntimeError("selected route could not be loaded")
            else:
                power.up(a.model.removeprefix("ollama:"), num_ctx=a.num_ctx)
        except Exception as e:
            print(f"  warm-up failed ({type(e).__name__}) — continuing cold",
                  file=sys.stderr)
    from li.tui import main as tui_main
    return tui_main(a.model, a.num_ctx, getattr(a, "root", "."))


def build() -> argparse.ArgumentParser:
    # `--model` on the PARENT only meant `li --model X ask "..."`, while the
    # natural form is `li ask "..." --model X`. argparse rejected that outright
    # ("unrecognized arguments"), which is a usability trap of exactly the kind
    # that makes a tool feel broken. A shared parent parser puts the options on
    # every subcommand as well.
    default_model, default_num_ctx = default_model_context()
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--model", default=default_model)
    common.add_argument("--num-ctx", type=int, default=default_num_ctx)

    p = argparse.ArgumentParser(prog="li", parents=[common],
                                description="local intelligence — "
                                "runs entirely on this machine's GPU")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("up", aliases=["on"], parents=[common], help="load the model, warm the GPU")
    s.add_argument("--force", action="store_true",
                   help="warm even if it could evict a running tournament's model")
    s.set_defaults(fn=cmd_up)
    s = sub.add_parser("down", aliases=["off"], parents=[common], help="evict models, free VRAM")
    s.add_argument("--force", action="store_true",
                   help="evict even while a tournament is running")
    s.set_defaults(fn=cmd_down)
    s = sub.add_parser("status", aliases=["st"], parents=[common], help="daemon, GPU, resident models")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("auto", help="select Auto - fastest qualified option without loading")
    s.set_defaults(fn=cmd_auto)
    s = sub.add_parser("models", help="show choices, or select one by number or name")
    s.add_argument("selection", nargs="?")
    s.set_defaults(fn=cmd_models)
    s = sub.add_parser("model", help="show selection or unload/load an evidence-backed model")
    s.add_argument("selection", nargs="?")
    s.set_defaults(fn=cmd_model)
    s = sub.add_parser("project", help="show or select a registered safe project")
    s.add_argument("selection", nargs="?")
    s.set_defaults(fn=cmd_project)
    s = sub.add_parser("new", help="create and select a persistent conversation")
    s.add_argument("title", nargs="?")
    s.set_defaults(fn=cmd_new)
    s = sub.add_parser("conversations", help="list persistent conversations")
    s.set_defaults(fn=cmd_conversations)
    s = sub.add_parser("resume", help="select an existing persistent conversation")
    s.add_argument("conversation_id")
    s.set_defaults(fn=cmd_resume)
    s = sub.add_parser("find", help="bounded current discovery inside the selected project")
    s.add_argument("description", nargs="+")
    s.set_defaults(fn=cmd_find)
    s = sub.add_parser("audit", help="integrity-first, reviewed read-only audit in the selected project")
    s.add_argument("path")
    s.set_defaults(fn=cmd_audit)
    s = sub.add_parser("sets", help="list measured model sets and final admission state")
    s.set_defaults(fn=cmd_sets)
    s = sub.add_parser("load", help="load selected evidence-backed operator choice")
    s.add_argument("selection", nargs="?")
    s.add_argument("--force", action="store_true", help="load even while a tournament is live")
    s.set_defaults(fn=cmd_load)
    s = sub.add_parser("unload", help="unload validated managed tags, or guarded all local models")
    s.add_argument("--all", action="store_true", help="release every local resident model after the tournament guard")
    s.add_argument("--force", action="store_true", help="unload even while a tournament is live")
    s.set_defaults(fn=cmd_unload)
    s = sub.add_parser("kill", help="compatibility alias for guarded unload --all")
    s.add_argument("--force", action="store_true", help="unload even while a tournament is live")
    s.set_defaults(fn=cmd_kill)
    s = sub.add_parser("ask", parents=[common], help="one-shot RAG answer with citations")
    s.add_argument("question")
    # Default to the CURRENT DIRECTORY, not the farm: `li` is a system-wide
    # command, and a question asked inside a project should be answered from
    # that project. --root overrides.
    s.add_argument("--root", default=".")
    s.add_argument("--refresh", action="store_true", help="rebuild the index")
    s.add_argument("-v", "--verbose", action="store_true")
    s.add_argument("--max-files", type=int, default=None,
                   help="raise the indexable-file cap for this run")
    s.set_defaults(fn=cmd_ask)
    s = sub.add_parser("shell", parents=[common], help="interactive terminal (the default)")
    s.add_argument("--cold", action="store_true", help="skip the warm-up")
    s.add_argument("--root", default=".",
                   help="initial project tree for interactive retrieval (PyCharm passes $ProjectFileDir$)")
    s.set_defaults(fn=cmd_shell)
    return p


def main(argv: list[str] | None = None) -> int:
    p = build()
    a = p.parse_args(argv)
    if not getattr(a, "cmd", None):
        a = p.parse_args(["shell"] + (["--model", a.model] if a.model != DEFAULT_MODEL else []))
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
