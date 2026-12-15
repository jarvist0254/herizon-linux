"""Shared, pure operator-catalog resolution for every terminal surface."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json, os, uuid
from pathlib import Path
import re
import sqlite3
from li.operator_catalog import OperatorChoice


def _normal(value: str) -> str:
    return " ".join(value.casefold().replace("-", " ").split())


@dataclass(frozen=True)
class Resolution:
    kind: str
    choice: OperatorChoice | None = None
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True)
class LifecycleReceipt:
    status: str
    tags: tuple[str, ...]
    attempted: tuple[str, ...] = ()
    cleanup_failed: tuple[str, ...] = ()
    error: str | None = None

@dataclass(frozen=True)
class ManagedState:
    kind: str
    tags: tuple[str, ...] = ()
    route: str | None = None


@dataclass(frozen=True)
class ProjectSelection:
    """A UI-neutral project selection outcome for terminal and desktop callers."""
    kind: str
    project: object | None = None
    conversation_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class ConversationSummary:
    id: str
    title: str
    updated_at: str
    project_name: str | None
    project_id: str | None
    project_status: str
    model_name: str | None
    model_raw: str | None
    model_status: str


@dataclass(frozen=True)
class ConversationResult:
    kind: str
    conversation: object | None = None
    project: object | None = None
    model_name: str | None = None
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class FindResult:
    kind: str
    status: str
    truth: str
    qrag_ready: bool | None
    qrag_outcome: str
    source_chain: tuple[str, ...]
    qrag_bound: dict
    manifest_bound: dict
    live_bound: dict
    warnings: tuple[str, ...]
    skipped_count: int
    hits: tuple[object, ...]
    completeness: str
    truncated: bool
    persistence: str
    # These are deliberately separate from the overall discovery truth: a
    # bounded manifest/live fallback can be current even when Q-RAG is not.
    qrag_status: str | None = None
    qrag_truth: str | None = None
    project_root: str | None = None


@dataclass(frozen=True)
class AuditResult:
    kind: str
    target: str | None
    before_hash: str | None
    after_hash: str | None
    tree_count: int
    omitted: int
    truncated: bool
    integrity: str
    analysis: str
    text: str
    provenance: str | None
    persistence: str
    warnings: tuple[str, ...] = ()
    route: str | None = None
    friendly_route: str | None = None


@dataclass(frozen=True)
class CommandOutcome:
    """Pure terminal-independent command presentation contract."""
    kind: str
    exit_code: int
    lines: tuple[str, ...] = ()
    value: object | None = None


def present_choice(choice, *, resident_tags: tuple[str, ...] = ()) -> str:
    """Friendly choice first; technical route/tags remain secondary facts."""
    available = bool(getattr(choice, "available", False))
    manual = bool(getattr(choice, "manual_only", False))
    state = "available" if available and not manual else "manual" if available else "unavailable/manual"
    tags = tuple(tag for tag in getattr(choice, "tags", ()) if isinstance(tag, str))
    residency = ("deferred" if getattr(choice, "route", None) == "farm/auto" else
                 "resident" if tags and all(tag in resident_tags for tag in tags) else
                 "partial" if any(tag in resident_tags for tag in tags) else "not resident")
    context = f"ctx={choice.num_ctx}" if getattr(choice, "num_ctx", None) else "context=Auto"
    display = str(getattr(choice, "display_name", "NOT_CHECKED"))[:160]
    route = str(getattr(choice, "route", "NOT_CHECKED"))[:160]
    reason = str(getattr(choice, "reason", None) or "none")[:160]
    return (f"{getattr(choice, 'number', '?')}. {display} [{state}; {getattr(choice, 'evidence_level', 'NOT_CHECKED')}; {context}; {residency}]\n"
            f"   reason: {reason}\n   route: {route}" + (f"\n   tags: {', '.join(tags)}" if tags else ""))


def _safe_lifecycle_text(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 96:
        return "NOT_CHECKED"
    if _SENSITIVE_FIND.search(value) or not re.fullmatch(r"[A-Za-z0-9_.:,-]+", value):
        return "NOT_CHECKED"
    return value


def present_lifecycle(choice, receipt) -> tuple[str, ...]:
    display = str(getattr(choice, "display_name", "Managed choice"))[:160] if choice is not None else "Managed choice"
    tags = ", ".join(str(tag)[:160] for tag in getattr(receipt, "tags", ()) if isinstance(tag, str)) or "none"
    status = _safe_lifecycle_text(getattr(receipt, "status", None))
    error = _safe_lifecycle_text(getattr(receipt, "error", None))
    cleanup = ", ".join(_safe_lifecycle_text(item) for item in getattr(receipt, "cleanup_failed", ()) if isinstance(item, str)) or "none"
    return (f"{display}: {status}; tags={tags}; cleanup_failed={cleanup}; error={error}",)


def present_project(project) -> str:
    """Never make a project root part of a terminal-facing label."""
    name = str(getattr(project, "name", "NOT_CHECKED"))[:160]
    project_id = str(getattr(project, "id", "NOT_CHECKED"))[:96]
    return f"{name} ({project_id})"


def _presentation_path(value: object) -> str:
    if not isinstance(value, str) or not value or Path(value).is_absolute() or _SENSITIVE_FIND_PATH.search(value):
        return "NOT_CHECKED"
    return value[:512]


def _presentation_bound(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    safe: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key):
            continue
        if isinstance(item, bool) or isinstance(item, int) or item is None:
            safe[key] = item
        elif isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", item):
            safe[key] = item
    return safe


def present_find(result) -> tuple[str, ...]:
    chain = ",".join(item for item in getattr(result, "source_chain", ()) if isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", item)) or "NOT_CHECKED"
    return (f"find: source_chain={chain}; qrag={json.dumps(_presentation_bound(getattr(result, 'qrag_bound', {})), sort_keys=True)}; "
            f"manifest={json.dumps(_presentation_bound(getattr(result, 'manifest_bound', {})), sort_keys=True)}; "
            f"live={json.dumps(_presentation_bound(getattr(result, 'live_bound', {})), sort_keys=True)}; "
            f"completeness={getattr(result, 'completeness', 'NOT_CHECKED')}; persistence={getattr(result, 'persistence', 'NOT_CHECKED')}",)


def present_audit(result) -> tuple[str, ...]:
    route_label = str(getattr(result, "friendly_route", None) or "NOT_CHECKED")[:160]
    route = str(getattr(result, "route", None) or "NOT_CHECKED")[:160]
    return (f"audit: path={_presentation_path(getattr(result, 'target', None))}; before={getattr(result, 'before_hash', None) or 'NOT_CHECKED'}; "
            f"after={getattr(result, 'after_hash', None) or 'NOT_CHECKED'}; tree_count={getattr(result, 'tree_count', 0)}; "
            f"omitted={getattr(result, 'omitted', 0)}; truncated={bool(getattr(result, 'truncated', False))}; "
            f"integrity={getattr(result, 'integrity', 'NOT_CHECKED')}; analysis={getattr(result, 'analysis', 'NOT_CHECKED')}; "
            f"persistence={getattr(result, 'persistence', 'NOT_CHECKED')}; route={route_label}; raw_route={route}; "
            f"provenance={getattr(result, 'provenance', None) or 'NOT_CHECKED'}",)


def present_conversation(summary) -> str:
    project = (f"{getattr(summary, 'project_name', '')} ({getattr(summary, 'project_id', '')})"
               if getattr(summary, "project_name", None) and getattr(summary, "project_id", None) else getattr(summary, "project_status", "NOT_CHECKED"))
    model = (f"{getattr(summary, 'model_name', '')} [{getattr(summary, 'model_raw', '')}]"
             if getattr(summary, "model_name", None) and getattr(summary, "model_raw", None) else getattr(summary, "model_status", "NOT_CHECKED"))
    return f"{getattr(summary, 'id', 'NOT_CHECKED')}\t{getattr(summary, 'title', 'NOT_CHECKED')}\tproject={project}\tmodel={model}\tupdated={getattr(summary, 'updated_at', 'NOT_CHECKED')}"


def present_status_facts(facts: dict[str, object]) -> tuple[str, ...]:
    """Small safe bridge for CLI/TUI status collectors; no data collection here."""
    safe = _presentation_bound(facts)
    if not isinstance(facts, dict):
        return ("status: {}",)
    def safe_text(value: object) -> str | None:
        if (not isinstance(value, str) or len(value) > 160 or _SENSITIVE_FIND.search(value)
                or not re.fullmatch(r"[A-Za-z0-9_.:/@+-]{1,160}", value)):
            return None
        return value
    for key in ("power", "gateway", "gpu"):
        value = facts.get(key)
        if isinstance(value, dict):
            nested = _presentation_bound(value)
            if nested:
                safe[key] = nested
    selection = facts.get("selection")
    if isinstance(selection, dict):
        display = selection.get("display_name")
        route = selection.get("route")
        mode = selection.get("mode")
        if (isinstance(display, str) and 1 <= len(display) <= 160 and not _SENSITIVE_FIND.search(display)
                and isinstance(route, str) and re.fullmatch(r"(?:farm/[A-Za-z0-9_.:-]{1,160}|NOT_CHECKED)", route)
                and mode in {"Auto", "fixed", "manual", "NOT_CHECKED"}):
            safe["selection"] = {"display_name": display, "route": route, "mode": mode}
    managed = facts.get("managed")
    if isinstance(managed, dict) and managed.get("kind") in {"valid", "missing", "corrupt", "stale", "unavailable", "NOT_CHECKED"}:
        safe["managed"] = {"kind": managed["kind"]}
    tournament = facts.get("tournament")
    if isinstance(tournament, dict):
        if tournament.get("kind") == "NOT_CHECKED":
            safe["tournament"] = {"kind": "NOT_CHECKED"}
        elif isinstance(tournament.get("running"), bool) and isinstance(tournament.get("count"), int):
            safe["tournament"] = {"running": tournament["running"], "count": max(0, min(tournament["count"], 999))}
    models = facts.get("models")
    if isinstance(models, (list, tuple)):
        rows = []
        for item in models[:32]:
            if not isinstance(item, dict):
                continue
            name = safe_text(item.get("name"))
            if name is None:
                continue
            row = {"name": name}
            if item.get("ownership") in {"managed", "unmanaged", "NOT_CHECKED"}:
                row["ownership"] = item["ownership"]
            for key in ("vram_gib", "size_vram", "size"):
                value = item.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    row[key] = value
            rows.append(row)
        safe["models"] = rows
    return ("status: " + json.dumps(safe, sort_keys=True),)


def collect_status_facts(service, *, lifecycle=None, power_provider=None,
                         gateway_provider=None, tournament_provider=None) -> dict[str, object]:
    """Read-only UI-neutral status collection; all failing seams stay bounded."""
    facts: dict[str, object] = {}
    managed_tags: set[str] = set()
    try:
        try:
            choice = service.current(persist=False)
        except TypeError:
            choice = service.current()
        route = getattr(choice, "route", None)
        if isinstance(route, str) and re.fullmatch(r"farm/[A-Za-z0-9_.:-]{1,160}", route):
            facts["selection"] = {"display_name": str(getattr(choice, "display_name", "NOT_CHECKED"))[:160],
                                  "route": route,
                                  "mode": "Auto" if route == "farm/auto" else "manual" if bool(getattr(choice, "manual_only", False)) else "fixed"}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        facts["selection"] = {"display_name": "NOT_CHECKED", "route": "NOT_CHECKED", "mode": "NOT_CHECKED"}
    try:
        managed = lifecycle.read_managed() if lifecycle is not None else None
        kind = getattr(managed, "kind", "unavailable")
        if kind == "valid":
            managed_tags = {tag for tag in getattr(managed, "tags", ()) if isinstance(tag, str)}
        facts["managed"] = {"kind": kind if kind in {"valid", "missing", "corrupt", "stale"} else "unavailable"}
    except (OSError, RuntimeError, ValueError, TypeError):
        facts["managed"] = {"kind": "unavailable"}
    try:
        power = power_provider() if power_provider else None
        if not isinstance(power, dict) or not isinstance(power.get("daemon"), bool):
            raise ValueError("power status is malformed")
        facts["daemon"] = power["daemon"]
        if isinstance(power, dict):
            if isinstance(power.get("gpu"), dict): facts["gpu"] = power["gpu"]
            rows = power.get("models")
            if isinstance(rows, (list, tuple)):
                facts["models"] = [dict(item, ownership="managed" if item.get("name") in managed_tags else "unmanaged")
                                   for item in rows if isinstance(item, dict)][:32]
    except (OSError, RuntimeError, ValueError, TypeError):
        facts["power"] = {"kind": "NOT_CHECKED"}
    try:
        gateway = gateway_provider() if gateway_provider else None
        if not isinstance(gateway, dict) or not isinstance(gateway.get("up"), bool):
            raise ValueError("gateway status is malformed")
        facts["gateway"] = gateway
    except (OSError, RuntimeError, ValueError, TypeError):
        facts["gateway"] = {"kind": "NOT_CHECKED"}
    try:
        if tournament_provider is None:
            raise ValueError("tournament provider is unavailable")
        pids = tuple(tournament_provider())
        facts["tournament"] = {"running": bool(pids), "count": len(pids)}
    except (OSError, RuntimeError, ValueError, TypeError):
        facts["tournament"] = {"kind": "NOT_CHECKED"}
    return facts


def interactive_command(command, *, service, controller=None) -> CommandOutcome:
    """Strict, injected lifecycle grammar shared by future terminal surfaces."""
    name, argument = getattr(command, "name", ""), getattr(command, "argument", "")
    if name in {"up", "down", "files"}:
        name = {"up": "load", "down": "unload", "files": "project"}[name]
    if not isinstance(argument, str):
        return CommandOutcome("refused", 2, ("invalid command",))
    if name == "auto":
        choice = service.select("farm/auto")
        return CommandOutcome("selected", 0, (present_choice(choice),)) if choice is not None else CommandOutcome("unavailable", 1, ("Auto: NOT_CHECKED",))
    if name == "model":
        if not argument.strip():
            return CommandOutcome("selected", 0, (present_choice(service.current()),))
        resolved = service.resolve_result(argument.strip())
        choice = getattr(resolved, "choice", None)
        if getattr(resolved, "kind", None) == "ambiguous":
            return CommandOutcome("ambiguous", 2, ("ambiguous: " + ", ".join(getattr(resolved, "candidates", ()),),))
        if choice is None or not getattr(choice, "available", False):
            return CommandOutcome("unavailable", 2, (f"{getattr(choice, 'display_name', 'model')}: unavailable",))
        if controller is None:
            return CommandOutcome("unavailable", 1, ("lifecycle: NOT_CHECKED",))
        def commit_selection():
            if service.select(getattr(choice, "route", argument.strip())) is None:
                raise RuntimeError("selection_refused")
        try:
            receipt = controller.switch(choice, force=False, commit=commit_selection)
        except (OSError, RuntimeError, ValueError, TypeError):
            return CommandOutcome("partial", 1, ("Model switch failed; selection was not confirmed",))
        return CommandOutcome(receipt.status, 0 if receipt.status in {"loaded", "deferred"} else 1,
                              present_lifecycle(choice, receipt))
    if name == "load":
        words = argument.split()
        if not words or words[-1] != "confirm" or words.count("confirm") != 1:
            return CommandOutcome("confirmation-required", 1, ("confirmation required: /load [choice] confirm",))
        selection = " ".join(words[:-1])
        resolution = None if not selection else service.resolve_result(selection)
        if resolution is not None and getattr(resolution, "kind", None) == "ambiguous":
            candidates = ", ".join(str(item)[:160] for item in getattr(resolution, "candidates", ()) if isinstance(item, str)) or "NOT_CHECKED"
            return CommandOutcome("ambiguous", 2, ("ambiguous: " + candidates,))
        resolved = service.current() if resolution is None else getattr(resolution, "choice", None)
        if resolved is None or not getattr(resolved, "available", False):
            label = getattr(resolved, "display_name", "model")
            return CommandOutcome("unavailable", 2, (f"{label}: unavailable",))
        if controller is None:
            return CommandOutcome("unavailable", 1, ("lifecycle: NOT_CHECKED",))
        def commit():
            if service.select(getattr(resolved, "route", selection)) is None:
                raise RuntimeError("selection_refused")
        try:
            receipt = controller.load(resolved, force=False, commit=commit)
        except (OSError, RuntimeError, ValueError, TypeError):
            return CommandOutcome("partial", 1, (f"{getattr(resolved, 'display_name', 'model')}: lifecycle NOT_CHECKED",))
        status = getattr(receipt, "status", None)
        return CommandOutcome(status if isinstance(status, str) else "partial", 0 if status in {"loaded", "deferred"} else 2 if status == "refused" else 1,
                              present_lifecycle(resolved, receipt))
    if name == "unload":
        all_local = argument == "--all confirm"
        if argument not in {"confirm", "--all confirm"}:
            return CommandOutcome("confirmation-required", 1, ("confirmation required: /unload [--all] confirm",))
        if controller is None:
            return CommandOutcome("unavailable", 1, ("lifecycle: NOT_CHECKED",))
        try:
            receipt = controller.unload(all=all_local, force=False)
        except (OSError, RuntimeError, ValueError, TypeError):
            return CommandOutcome("partial", 1, ("lifecycle: NOT_CHECKED",))
        status = getattr(receipt, "status", None)
        return CommandOutcome(status if isinstance(status, str) else "partial", 0 if status in {"unloaded", "already-absent", "no-managed"} else 2 if status == "refused" else 1,
                              present_lifecycle(None, receipt))
    return CommandOutcome("chat", 0, ())


_SENSITIVE_FIND = re.compile(r"(?:\b(?:password|passwd|secret|api[_-]?key|token|authorization)\s*[:=]\s*\S+|\bbearer\s+[A-Za-z0-9._-]{20,}|\bsk-[A-Za-z0-9]{16,}|\bAKIA[0-9A-Z]{16}\b|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----)", re.I)
_SENSITIVE_FIND_PATH = re.compile(r"(?:^|[\\/])(?:\.env(?:[.\\/]|$)|\.ssh(?:[\\/]|$)|secrets?(?:[\\/]|$)|credentials?(?:[\\/]|$))|(?:token|secret|password|credential|private[_-]?key|api[_-]?key)|\.(?:pem|key|p12|pfx|kdbx)$", re.I)


class ActiveConversationStore:
    """A tiny durable pointer; conversation rows remain authoritative history."""
    def __init__(self, path: str | Path):
        self.path = Path(path)

    @staticmethod
    def _valid_uuid(value: object) -> bool:
        if not isinstance(value, str):
            return False
        try:
            return str(uuid.UUID(value)) == value.casefold()
        except (ValueError, AttributeError):
            return False

    def read(self) -> str | None:
        try:
            value = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None
        candidate = value.strip()
        return candidate if self._valid_uuid(candidate) else None

    def write(self, conversation_id: str, *, known_ids) -> None:
        known = tuple(known_ids)
        if not self._valid_uuid(conversation_id) or conversation_id not in known:
            raise ValueError("active conversation must be a known UUID")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name("." + self.path.name + "." + uuid.uuid4().hex)
        try:
            with temporary.open("wb") as handle:
                handle.write((conversation_id + "\n").encode("ascii"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)


class LifecycleController:
    """Injected model lifecycle with an atomic, non-authoritative managed receipt."""
    VERSION = 1
    def __init__(self, port, state_path: Path, *, choices=None): self.port, self.path, self._choices = port, Path(state_path), choices
    @contextmanager
    def _exclusive(self):
        # SQLite's file transaction serializes separate CLI processes and
        # gateway worker threads, not merely instances of this controller.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path) + ".lifecycle-lock.sqlite3", timeout=360)
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield
        finally:
            connection.rollback()
            connection.close()
    def _write(self, choice):
        value = {"version": self.VERSION, "route": choice.route, "display_name": choice.display_name,
                 "tags": list(choice.tags), "status": "loaded", "timestamp": datetime.now(timezone.utc).isoformat()}
        self.path.parent.mkdir(parents=True, exist_ok=True); temp = self.path.with_name("." + self.path.name + "." + uuid.uuid4().hex)
        try:
            with temp.open("w", encoding="utf-8") as handle:
                json.dump(value, handle, sort_keys=True); handle.flush(); os.fsync(handle.fileno())
            os.replace(temp, self.path)
        finally: temp.unlink(missing_ok=True)
    def _restore_bytes(self, prior: bytes | None) -> None:
        if prior is None:
            self.path.unlink(missing_ok=True); return
        temp=self.path.with_name("." + self.path.name + ".restore." + uuid.uuid4().hex)
        try:
            with temp.open("wb") as handle: handle.write(prior); handle.flush(); os.fsync(handle.fileno())
            os.replace(temp, self.path)
        finally: temp.unlink(missing_ok=True)

    def load(self, choice, *, force=False, commit=None) -> LifecycleReceipt:
        with self._exclusive():
            return self._load(choice, force=force, commit=commit)

    def _load(self, choice, *, force=False, commit=None) -> LifecycleReceipt:
        if choice.route == "farm/auto":
            try:
                if commit: commit()
            except Exception as exc: return LifecycleReceipt("partial", (), error=type(exc).__name__)
            return LifecycleReceipt("deferred", ())
        if self.port.tournament_pids() and not force: return LifecycleReceipt("refused", ())
        prior = set(self.port.resident())
        def cleanup():
            failed=[]
            for tag in (set(self.port.resident()) - prior) & set(choice.tags):
                try: self.port.unload(tag, force=force)
                except Exception: failed.append(tag)
            return tuple(sorted(failed))
        from li.operator_catalog import required_resident_tags
        pin = required_resident_tags(choice)
        try:
            for tag in pin:
                options = {}
                if getattr(choice, "num_batch", None) is not None:
                    options["num_batch"] = choice.num_batch
                self.port.load(tag, num_ctx=choice.num_ctx or 8192, force=force, **options)
            validator = getattr(self.port, "validate_choice", None)
            if validator is not None:
                validator(choice)
        except Exception as exc:
            failed = cleanup(); current=set(self.port.resident())
            from li.operating_registry import OperatingHeadroomError
            error = str(exc) if isinstance(exc, OperatingHeadroomError) else type(exc).__name__
            return LifecycleReceipt("partial", tuple(tag for tag in choice.tags if tag in current), tuple(sorted(current-prior)), failed, error)
        resident = set(self.port.resident())
        if not all(tag in resident for tag in pin):
            failed=cleanup(); current=set(self.port.resident())
            return LifecycleReceipt("partial", tuple(tag for tag in choice.tags if tag in current), tuple(sorted(current-prior)), failed)
        prior_bytes = self.path.read_bytes() if self.path.exists() else None
        try: self._write(choice)
        except OSError:
            failed=cleanup(); current=set(self.port.resident())
            return LifecycleReceipt("partial", tuple(tag for tag in choice.tags if tag in current), tuple(sorted(current-prior)), failed)
        try:
            if commit: commit()
        except Exception as exc:
            try: self._restore_bytes(prior_bytes)
            except OSError: pass
            failed=cleanup(); current=set(self.port.resident())
            return LifecycleReceipt("partial", tuple(tag for tag in choice.tags if tag in current), tuple(sorted(current-prior)), failed, type(exc).__name__)
        return LifecycleReceipt("loaded", tuple(choice.tags), tuple(choice.tags))

    def switch(self, choice, *, force=False, commit=None) -> LifecycleReceipt:
        with self._exclusive():
            return self._switch(choice, force=force, commit=commit)

    def _switch(self, choice, *, force=False, commit=None) -> LifecycleReceipt:
        """Release only known Local Intelligence tags, then verify the new load.

        Selection is committed only on success. A failed replacement can leave
        the old model unloaded, but must never claim the new model is ready.
        """
        if self.port.tournament_pids() and not force:
            return LifecycleReceipt("refused", ())
        catalog = tuple(self._choices()) if self._choices is not None else (choice,)
        known = {tag for item in catalog for tag in item.tags}
        managed = self.read_managed()
        if managed.kind == "valid":
            known.update(managed.tags)
        stale = (set(self.port.resident()) & known) - set(choice.tags)
        try:
            for tag in sorted(stale):
                self.port.unload(tag, force=force)
        except Exception as exc:
            return LifecycleReceipt("partial", (), tuple(sorted(stale)), error=type(exc).__name__)
        remaining = stale & set(self.port.resident())
        if remaining:
            return LifecycleReceipt("partial", (), tuple(sorted(stale)), tuple(sorted(remaining)))
        return self._load(choice, force=force, commit=commit)

    def read_managed(self) -> ManagedState:
        try: value = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError: return ManagedState("missing")
        except (OSError, ValueError, TypeError): return ManagedState("corrupt")
        tags = value.get("tags") if isinstance(value, dict) else None
        expected = {"version", "route", "display_name", "tags", "status", "timestamp"}
        if not isinstance(value, dict) or set(value) != expected or value.get("version") != self.VERSION or value.get("status") != "loaded" or not isinstance(value.get("route"), str) or not isinstance(value.get("display_name"), str) or not isinstance(value.get("timestamp"), str) or not isinstance(tags, list) or not tags or len(set(tags)) != len(tags) or not all(isinstance(tag, str) and tag for tag in tags): return ManagedState("corrupt")
        try:
            if datetime.fromisoformat(value["timestamp"]).tzinfo is None: return ManagedState("corrupt")
        except ValueError: return ManagedState("corrupt")
        if self._choices is not None:
            choice = next((item for item in self._choices() if item.route == value["route"]), None)
            if choice is None or not choice.available or tuple(tags) != choice.tags or value["display_name"] != choice.display_name: return ManagedState("stale")
        return ManagedState("valid", tuple(tags), value["route"])

    def unload(self, *, all: bool = False, force: bool = False) -> LifecycleReceipt:
        with self._exclusive():
            return self._unload(all=all, force=force)

    def _unload(self, *, all: bool = False, force: bool = False) -> LifecycleReceipt:
        if self.port.tournament_pids() and not force: return LifecycleReceipt("refused", ())
        managed = self.read_managed()
        if not all and managed.kind != "valid": return LifecycleReceipt("no-managed" if managed.kind == "missing" else managed.kind, ())
        before=set(self.port.resident())
        errors=[]
        try:
            if all: self.port.release_all(force=force)
            else:
                for tag in managed.tags:
                    if tag in before: self.port.unload(tag, force=force)
        except Exception as exc: errors.append(type(exc).__name__)
        current=set(self.port.resident()); target=tuple(sorted(before)) if all else managed.tags
        if (all and current) or (not all and any(tag in current for tag in target)):
            residual=tuple(sorted(current)) if all else tuple(tag for tag in target if tag in current)
            return LifecycleReceipt("partial", residual, cleanup_failed=tuple(residual), error=",".join(errors) or None)
        try: self.path.unlink(missing_ok=True)
        except OSError: return LifecycleReceipt("partial", (), error="state-clear")
        if not all and not any(tag in before for tag in target): return LifecycleReceipt("already-absent", tuple(target))
        return LifecycleReceipt("unloaded", tuple(target), error=",".join(errors) or None)


class OperatorService:
    """Resolve only the evidence-backed operator catalog, never a retired picker."""
    def __init__(self, choices: Callable[[], tuple[OperatorChoice, ...]], *, settings=None,
                 residency: Callable[[], tuple[str, ...]] | None = None,
                 project_store=None, conversation_store=None, active_conversations: ActiveConversationStore | None = None,
                 discovery=None, file_operation_factory=None, audit_analyzer=None, variants=None,
                 variants_for_choices=None):
        self._choices = choices
        self._variants = variants or (lambda: ())
        self._variants_for_choices = variants_for_choices
        self._settings = settings
        self._residency = residency or (lambda: ())
        # CLI catalog/status calls must remain usable while the legacy
        # conversation database is held by an interactive shell.  Stores may
        # therefore be supplied as zero-argument factories and are opened only
        # by an operation that actually needs their durable state.
        self._project_store = project_store
        self._conversation_store = conversation_store
        self._active_conversations = active_conversations
        self._discovery = discovery or self._default_discovery
        self._file_operation_factory = file_operation_factory
        self._audit_analyzer = audit_analyzer

    @staticmethod
    def _open_store(source):
        return source() if callable(source) else source

    @property
    def _projects(self):
        if callable(self._project_store):
            self._project_store = self._open_store(self._project_store)
        return self._project_store

    @property
    def _conversations(self):
        if callable(self._conversation_store):
            self._conversation_store = self._open_store(self._conversation_store)
        return self._conversation_store

    @staticmethod
    def _default_discovery(description: str, root: str):
        from li.qrag_client import discover
        return discover(description, root)

    def choices(self) -> tuple[OperatorChoice, ...]:
        return tuple(sorted(self._choices(), key=lambda choice: choice.number))

    def all_choices(self) -> tuple[OperatorChoice, ...]:
        choices = self.choices()
        return tuple({choice.route: choice for choice in (*choices, *self._operating_choices(choices))}.values())

    def _operating_choices(self, choices):
        # Reuse only this operation's fresh base; never retain evidence across
        # operations or suppress the variant registry's own validation.
        if self._variants_for_choices is not None:
            return self._variants_for_choices(choices)
        return self._variants()

    def resolve(self, value: str | int) -> OperatorChoice | None:
        return self.resolve_result(value).choice

    def resolve_result(self, value: str | int) -> Resolution:
        choices = self.choices()
        if isinstance(value, int):
            choice = next((choice for choice in choices if choice.number == value), None)
            return Resolution("ok", choice) if choice else Resolution("invalid")
        if not isinstance(value, str):
            return Resolution("invalid")
        text = value.strip()
        if text.isdecimal() and str(int(text)) == text:
            return self.resolve_result(int(text))
        exact = [choice for choice in choices if text == choice.route or text.casefold() == choice.display_name.casefold() or text in choice.tags]
        if exact:
            return Resolution("ok", exact[0]) if len(exact) == 1 else Resolution("ambiguous", candidates=tuple(item.display_name for item in exact))
        variants = [choice for choice in self._operating_choices(choices)
                    if text == choice.route or text.casefold() == choice.display_name.casefold()]
        if variants:
            return Resolution("ok", variants[0]) if len(variants) == 1 else Resolution("ambiguous", candidates=tuple(item.display_name for item in variants))
        aliases = [choice for choice in choices if _normal(text) in _normal(choice.display_name)]
        return Resolution("ok", aliases[0]) if len(aliases) == 1 else Resolution("ambiguous", candidates=tuple(item.display_name for item in aliases)) if aliases else Resolution("invalid")

    def select(self, value: str | int) -> OperatorChoice | None:
        outcome = self.resolve_result(value); choice = outcome.choice
        if choice is None or not choice.available or self._settings is None:
            return None
        self._settings.patch({"default_model": choice.route,
                              "default_context": choice.num_ctx or 8192},
                             available_routes=tuple(item.route for item in self.all_choices() if item.available))
        return choice

    def current(self, *, persist: bool = True) -> OperatorChoice:
        choices = self.all_choices()
        route = "farm/auto"
        if self._settings is not None:
            route = self._settings.read(available_routes=tuple(item.route for item in choices if item.available),
                                        persist=persist)["default_model"]
        return next(item for item in choices if item.route == route)

    def resident_tags(self) -> tuple[str, ...]:
        return tuple(self._residency())

    def residency_for(self, choice: OperatorChoice) -> str:
        if choice.route == "farm/auto": return "deferred"
        from li.operator_catalog import required_resident_tags
        resident = set(self.resident_tags())
        required = required_resident_tags(choice)
        if required and all(tag in resident for tag in required): return "resident"
        return "partial" if any(tag in resident for tag in choice.tags) else "not resident"

    def set_active_conversation(self, conversation_id: str) -> str:
        if self._conversations is None or self._active_conversations is None:
            raise RuntimeError("conversation pointer is unavailable")
        known = tuple(conversation.id for conversation in self._conversations.list())
        self._active_conversations.write(conversation_id, known_ids=known)
        return conversation_id

    def active_conversation_id(self) -> str | None:
        if self._conversations is None or self._active_conversations is None:
            return None
        candidate = self._active_conversations.read()
        if candidate is None:
            return None
        return candidate if candidate in {conversation.id for conversation in self._conversations.list()} else None

    def project(self, value: str | None = None) -> ProjectSelection:
        """Select a registered project ID or a canonical, safe project directory."""
        if self._projects is None:
            return ProjectSelection("unavailable", reason="project-store-unavailable")
        if value is None:
            try:
                return ProjectSelection("active", self._projects.current())
            except KeyError:
                return ProjectSelection("missing")
        if not isinstance(value, str) or not value.strip():
            return ProjectSelection("refused", reason="invalid-project")

        text = value.strip()
        try:
            registered = tuple(self._projects.list())
        except (OSError, RuntimeError, ValueError):
            return ProjectSelection("unavailable", reason="project-store-unavailable")
        selected = next((project for project in registered if project.id == text), None)
        if selected is None:
            try:
                from li.projects import canonical_project_root
                root = canonical_project_root(text)
            except (OSError, ValueError, TypeError):
                return ProjectSelection("refused", reason="invalid-project")
            selected = next((project for project in registered if project.root == root), None)
            try:
                selected = (self._projects.select(selected.id) if selected is not None else
                            self._projects.select(self._projects.add_project(root, Path(root).name, active=False).id))
            except (OSError, RuntimeError, ValueError, KeyError):
                return ProjectSelection("unavailable", reason="project-store-unavailable")
        else:
            try:
                selected = self._projects.select(selected.id)
            except (OSError, RuntimeError, ValueError, KeyError):
                return ProjectSelection("unavailable", reason="project-store-unavailable")

        conversation_id = self.active_conversation_id()
        if conversation_id is not None:
            try:
                self._projects.associate_conversation(selected.id, conversation_id)
                self._conversations.associate_project(conversation_id, selected.id)
            except (OSError, RuntimeError, ValueError, KeyError):
                return ProjectSelection("partial", selected, conversation_id, "association-unavailable")
        return ProjectSelection("selected", selected, conversation_id)

    def _known_conversations(self) -> dict[str, object]:
        if self._conversations is None:
            return {}
        return {conversation.id: conversation for conversation in self._conversations.list()}

    def _valid_project(self, project_id: str | None):
        if self._projects is None or not isinstance(project_id, str) or not project_id:
            return None
        try:
            project = self._projects.get(project_id)
            from li.projects import canonical_project_root
            canonical_project_root(project.root)
            return project
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return None

    def _last_saved_model(self, conversation_id: str) -> str | None:
        """Use only immutable message/switch facts; neither is rewritten on resume."""
        if self._conversations is None:
            return None
        candidates = []
        for message in self._conversations.messages(conversation_id):
            if isinstance(message.model, str) and message.model:
                candidates.append((message.created_at, 0, message.id, message.model))
        for switch in self._conversations.switches(conversation_id):
            if isinstance(switch.target, str) and switch.target:
                candidates.append((switch.created_at, 1, switch.id, switch.target))
        return max(candidates)[3] if candidates else None

    def _model_fact(self, conversation_id: str):
        raw = self._last_saved_model(conversation_id)
        if raw is None:
            return None, None, "NOT_CHECKED"
        outcome = self.resolve_result(raw)
        if outcome.choice is None:
            return raw, None, "NOT_CHECKED"
        return raw, outcome.choice, "available" if outcome.choice.available else "unavailable"

    def new_conversation(self, title: str | None = None) -> ConversationResult:
        if self._conversations is None or self._active_conversations is None:
            return ConversationResult("unavailable", details=("conversation=NOT_CHECKED",))
        try:
            conversation = self._conversations.create("New conversation" if title is None else title)
        except (OSError, RuntimeError, ValueError, TypeError):
            return ConversationResult("refused", details=("conversation=NOT_CHECKED",))
        project = None
        details = []
        if self._projects is not None:
            try:
                current = self._projects.current()
            except KeyError:
                current = None
            project = self._valid_project(current.id) if current is not None else None
            if current is not None and project is None:
                details.append("project=NOT_CHECKED")
            elif project is not None:
                try:
                    self._projects.associate_conversation(project.id, conversation.id)
                    self._conversations.associate_project(conversation.id, project.id)
                except (OSError, RuntimeError, ValueError, KeyError):
                    details.append("project=NOT_CHECKED")
        try:
            self._active_conversations.write(conversation.id, known_ids=self._known_conversations())
        except (OSError, ValueError, TypeError):
            details.append("pointer=NOT_CHECKED")
        return ConversationResult("partial" if details else "selected", conversation, project,
                                  details=tuple(details))

    def conversation_summaries(self) -> tuple[ConversationSummary, ...]:
        if self._conversations is None:
            return ()
        summaries = []
        for conversation in self._conversations.list():
            project = self._valid_project(conversation.project_id)
            raw, choice, model_status = self._model_fact(conversation.id)
            summaries.append(ConversationSummary(
                conversation.id, conversation.title, conversation.updated_at,
                project.name if project else None, project.id if project else None,
                "available" if project else "NOT_CHECKED",
                choice.display_name if choice else None, raw, model_status,
            ))
        return tuple(summaries)

    def resume(self, conversation_id: str) -> ConversationResult:
        if self._conversations is None or self._active_conversations is None:
            return ConversationResult("unavailable", details=("conversation=NOT_CHECKED",))
        if not ActiveConversationStore._valid_uuid(conversation_id):
            return ConversationResult("refused", details=("conversation=NOT_CHECKED",))
        known = self._known_conversations()
        conversation = known.get(conversation_id)
        if conversation is None:
            return ConversationResult("refused", details=("conversation=NOT_CHECKED",))
        try:
            self._active_conversations.write(conversation_id, known_ids=known)
        except (OSError, ValueError, TypeError):
            return ConversationResult("partial", conversation, details=("pointer=NOT_CHECKED",))

        details = []
        project = self._valid_project(conversation.project_id)
        if project is None:
            details.append("project=NOT_CHECKED")
        else:
            try:
                self._projects.select(project.id)
                self._projects.associate_conversation(project.id, conversation.id)
                self._conversations.associate_project(conversation.id, project.id)
            except (OSError, RuntimeError, ValueError, KeyError):
                details.append("project=NOT_CHECKED")

        raw, choice, model_status = self._model_fact(conversation.id)
        if choice is None or model_status != "available" or self.select(choice.route) is None:
            details.append("model=NOT_CHECKED")
        return ConversationResult("partial" if details else "selected", conversation, project,
                                  choice.display_name if choice and choice.available else None,
                                  tuple(details))

    @staticmethod
    def _not_checked_find(*, kind: str = "not_checked", status: str = "not_checked",
                          qrag_ready=None, qrag_outcome: str = "not_checked", source_chain=(),
                          qrag_bound=None, manifest_bound=None, live_bound=None, warnings=(), skipped_count: int = 0,
                          persistence: str = "NOT_CHECKED", qrag_status: str | None = None,
                          qrag_truth: str | None = None, project_root: str | None = None) -> FindResult:
        return FindResult(kind, status, "NOT_CHECKED", qrag_ready, qrag_outcome, tuple(source_chain),
                          dict(qrag_bound or {}), dict(manifest_bound or {}), dict(live_bound or {}),
                          tuple(warnings), skipped_count, (), "NOT_CHECKED", False, persistence,
                          qrag_status, qrag_truth, project_root)

    @staticmethod
    def _find_hit_is_safe(hit, root: Path) -> bool:
        path = getattr(hit, "path", None)
        if not isinstance(path, str) or not path or path == "<policy-redacted>" or _SENSITIVE_FIND_PATH.search(path):
            return False
        try:
            candidate = Path(path)
            resolved = candidate.resolve(strict=True)
            root = root.resolve()
            if root not in resolved.parents or not resolved.is_file() or resolved.is_symlink():
                return False
            if resolved.stat().st_size > 1_000_000:
                return False
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return not _SENSITIVE_FIND.search(text)

    @staticmethod
    def _not_checked_audit(*, kind: str, target: str | None = None, warning: str = "NOT_CHECKED") -> AuditResult:
        return AuditResult(kind, target, None, None, 0, 0, False, "NOT_CHECKED", "NOT_CHECKED", "", None,
                           "NOT_CHECKED", (warning,))

    def audit(self, path: str) -> AuditResult:
        """Integrity-first analysis through an injected, non-executing audit seam."""
        if (not isinstance(path, str) or not path.strip() or len(path) > 512
                or any(ord(char) < 32 for char in path) or Path(path).is_absolute()
                or ".." in Path(path).parts or _SENSITIVE_FIND_PATH.search(path)):
            return self._not_checked_audit(kind="refused", warning="policy_refused")
        if self._projects is None or self._file_operation_factory is None:
            return self._not_checked_audit(kind="unavailable", warning="project_or_audit_unavailable")
        try:
            current = self._projects.current()
            project = self._valid_project(current.id)
        except (KeyError, OSError, RuntimeError, ValueError, TypeError):
            project = None
        if project is None:
            return self._not_checked_audit(kind="missing-project", warning="project=NOT_CHECKED")
        root = Path(project.root).resolve()
        try:
            service = self._file_operation_factory(str(root))
            pre = service.audit(path)
        except (OSError, RuntimeError, ValueError, TypeError):
            return self._not_checked_audit(kind="unavailable", target=path, warning="integrity=NOT_CHECKED")

        text, provenance, route, friendly_route, analysis, warnings = "", None, None, None, "NOT_CHECKED", []
        if self._audit_analyzer is None:
            warnings.append("analysis=NOT_CHECKED")
        else:
            try:
                payload = self._audit_analyzer(path, str(root))
                if (isinstance(payload, dict) and isinstance(payload.get("text"), str)
                        and payload["text"].strip() and isinstance(payload.get("provenance"), str)
                        and isinstance(payload.get("route"), str) and isinstance(payload.get("friendly_route"), str)
                        and len(payload["text"]) <= 2000 and not _SENSITIVE_FIND.search(payload["text"])
                        and not _SENSITIVE_FIND.search(payload["provenance"])
                        and re.fullmatch(r"(?:farm/[A-Za-z0-9_.:-]{1,160}|arm[0-9]{1,3})", payload["route"])
                        and len(payload["friendly_route"].strip()) <= 160
                        and not _SENSITIVE_FIND.search(payload["friendly_route"])):
                    text, provenance, route, friendly_route, analysis = (payload["text"], payload["provenance"][:120],
                                                                            payload["route"], payload["friendly_route"], "CONFIRMED")
                else:
                    warnings.append("analysis=NOT_CHECKED")
            except (OSError, RuntimeError, ValueError, TypeError):
                warnings.append("analysis=NOT_CHECKED")
        try:
            post = service.audit(path)
        except (OSError, RuntimeError, ValueError, TypeError):
            return self._not_checked_audit(kind="partial", target=path, warning="post_integrity=NOT_CHECKED")

        hashes = (getattr(pre, "before_hash", None), getattr(pre, "after_hash", None),
                  getattr(post, "before_hash", None), getattr(post, "after_hash", None))
        tree_count = max(int(getattr(pre, "tree_count", 0) or 0), int(getattr(post, "tree_count", 0) or 0))
        omitted = int(getattr(pre, "omitted", 0) or 0) + int(getattr(post, "omitted", 0) or 0)
        truncated = bool(getattr(pre, "truncated", False) or getattr(post, "truncated", False))
        stable = (all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)
                  and len(set(hashes)) == 1 and getattr(pre, "tree_count", None) == getattr(post, "tree_count", None)
                  and not truncated and omitted == 0 and getattr(pre, "truth", None) == "CONFIRMED"
                  and getattr(post, "truth", None) == "CONFIRMED")
        integrity = "CONFIRMED" if stable else "NOT_CHECKED"
        if not stable:
            analysis, text, provenance, route, friendly_route = "NOT_CHECKED", "", None, None, None
            warnings.append("integrity=NOT_CHECKED")
        persistence = "CONFIRMED"
        evidence = f"integrity={integrity};analysis={analysis};tree_count={tree_count};omitted={omitted};truncated={truncated}"
        try:
            self._projects.record_change(project.id, operation="audit", before_hash=hashes[0], after_hash=hashes[-1],
                                         diff="", checkpoint_id=None)
        except (OSError, RuntimeError, ValueError, TypeError):
            persistence = "NOT_CHECKED"
        try:
            self._projects.record_test(project.id, label="audit", command="reviewed_read_only_audit",
                                       status="passed" if integrity == analysis == "CONFIRMED" else "skipped", evidence=evidence)
        except (OSError, RuntimeError, ValueError, TypeError):
            persistence = "NOT_CHECKED"
        return AuditResult("confirmed" if integrity == analysis == persistence == "CONFIRMED" else "partial", path,
                           hashes[0], hashes[-1], tree_count, omitted, truncated, integrity, analysis, text,
                           provenance, persistence, tuple(dict.fromkeys(warnings)), route, friendly_route)

    def find(self, description: str) -> FindResult:
        """Run injected bounded discovery only inside the current valid project."""
        if (not isinstance(description, str) or not description.strip() or len(description) > 1000
                or _SENSITIVE_FIND.search(description)):
            return self._not_checked_find(kind="refused", status="policy_refused", qrag_outcome="policy_refused",
                                          source_chain=("policy",), warnings=("policy_refused",))
        if self._projects is None:
            return self._not_checked_find(kind="missing-project", warnings=("project=NOT_CHECKED",))
        try:
            project = self._projects.current()
        except KeyError:
            return self._not_checked_find(kind="missing-project", warnings=("project=NOT_CHECKED",))
        project = self._valid_project(project.id)
        if project is None:
            return self._not_checked_find(kind="missing-project", warnings=("project=NOT_CHECKED",))
        root = Path(project.root).resolve()
        try:
            discovered = self._discovery(description.strip(), str(root))
        except (OSError, RuntimeError, ValueError, TypeError):
            try:
                self._projects.record_refresh(project.id, status="unavailable", truth="NOT_CHECKED", complete=False)
            except (OSError, RuntimeError, ValueError, TypeError):
                return self._not_checked_find(kind="unavailable", qrag_outcome="unavailable",
                                              warnings=("discovery=NOT_CHECKED", "persistence=NOT_CHECKED"),
                                              persistence="NOT_CHECKED", project_root=str(root))
            return self._not_checked_find(kind="unavailable", qrag_outcome="unavailable",
                                          warnings=("discovery=NOT_CHECKED",), project_root=str(root))

        qrag_outcome = getattr(discovered, "qrag_outcome", "malformed")
        source_chain = tuple(getattr(discovered, "source_chain", ()) or ())
        mode = self._discovery_mode(source_chain)
        qrag_bound = getattr(discovered, "qrag_bound", {})
        manifest_bound = getattr(discovered, "manifest_bound", {})
        live_bound = getattr(discovered, "live_search_bound", {})
        warnings = tuple(getattr(discovered, "warnings", ()) or ())
        skipped = tuple(getattr(discovered, "skipped_hits", ()) or ())
        skipped += tuple(getattr(discovered, "skipped_reasons", ()) or ())
        if qrag_outcome == "policy_refused" or getattr(discovered, "status", None) == "policy_refused":
            return self._not_checked_find(kind="refused", status="policy_refused", qrag_ready=getattr(discovered, "qrag_ready", None),
                                          qrag_outcome="policy_refused", source_chain=source_chain or ("policy",),
                                          qrag_bound=qrag_bound, manifest_bound=manifest_bound, live_bound=live_bound,
                                          warnings=("policy_refused",), skipped_count=len(skipped))
        if not all(isinstance(bound, dict) for bound in (qrag_bound, manifest_bound, live_bound)):
            qrag_bound = qrag_bound if isinstance(qrag_bound, dict) else {}
            manifest_bound = manifest_bound if isinstance(manifest_bound, dict) else {}
            live_bound = live_bound if isinstance(live_bound, dict) else {}
            warnings += ("malformed_bounds",)
            qrag_outcome = "malformed"
        truncated = any(bound.get("truncated") is True for bound in (qrag_bound, manifest_bound, live_bound))
        confirmed = (getattr(discovered, "status", None), getattr(discovered, "truth", None)) == ("confirmed", "CONFIRMED")
        raw_hits = tuple(getattr(discovered, "hits", ()) or ()) if confirmed else ()
        accepted, failures = [], 0
        for hit in raw_hits:
            if getattr(hit, "stale_status", None) is not None or not self._find_hit_is_safe(hit, root):
                failures += 1
                continue
            try:
                self._projects.record_retrieval(
                    project.id, source=getattr(hit, "source", ""), path=hit.path,
                    content_hash=getattr(hit, "sha256", ""), line_start=getattr(hit, "line_start", None),
                    line_end=getattr(hit, "line_end", None), excerpt=getattr(hit, "excerpt", ""),
                    status="CONFIRMED", manifest_generation=getattr(discovered, "manifest_generation", None),
                    verified_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), verified_current=True,
                )
            except (OSError, RuntimeError, ValueError, TypeError):
                failures += 1
                continue
            accepted.append(hit)
        if accepted:
            partial = truncated or failures > 0
            try:
                self._projects.record_refresh(project.id, status="incomplete" if partial else "complete",
                                              truth="PARTIAL" if partial else "CONFIRMED", complete=not partial,
                                              manifest_generation=getattr(discovered, "manifest_generation", None),
                                              verified_current=not partial, mode=mode)
            except (OSError, RuntimeError, ValueError, TypeError):
                return FindResult("partial", "confirmed", "PARTIAL", getattr(discovered, "qrag_ready", None),
                                  qrag_outcome, source_chain, dict(qrag_bound), dict(manifest_bound), dict(live_bound),
                                  warnings + ("persistence=NOT_CHECKED",), len(skipped) + failures, tuple(accepted),
                                  "PARTIAL", truncated, "NOT_CHECKED", getattr(discovered, "qrag_status", None),
                                  getattr(discovered, "qrag_truth", None), str(root))
            return FindResult("confirmed" if not failures else "partial", "confirmed", "PARTIAL" if partial else "CONFIRMED",
                              getattr(discovered, "qrag_ready", None), qrag_outcome, source_chain, dict(qrag_bound),
                              dict(manifest_bound), dict(live_bound), warnings, len(skipped) + failures, tuple(accepted),
                              "PARTIAL" if partial else "CONFIRMED", truncated, "PARTIAL" if failures else "CONFIRMED",
                              getattr(discovered, "qrag_status", None), getattr(discovered, "qrag_truth", None), str(root))
        try:
            self._projects.record_refresh(project.id, status="unavailable", truth="NOT_CHECKED", complete=False,
                                          manifest_generation=getattr(discovered, "manifest_generation", None), verified_current=False,
                                          mode=mode)
        except (OSError, RuntimeError, ValueError, TypeError):
            return FindResult("unavailable", "not_checked", "NOT_CHECKED", getattr(discovered, "qrag_ready", None),
                              qrag_outcome, source_chain, dict(qrag_bound), dict(manifest_bound), dict(live_bound),
                              warnings + ("persistence=NOT_CHECKED",), len(skipped) + failures, (), "NOT_CHECKED",
                              truncated, "NOT_CHECKED", getattr(discovered, "qrag_status", None),
                              getattr(discovered, "qrag_truth", None), str(root))
        kind = "partial" if failures else "not_checked"
        return FindResult(kind, "not_checked", "NOT_CHECKED", getattr(discovered, "qrag_ready", None), qrag_outcome,
                          source_chain, dict(qrag_bound), dict(manifest_bound), dict(live_bound), warnings,
                          len(skipped) + failures, (), "NOT_CHECKED", truncated, "NOT_CHECKED",
                          getattr(discovered, "qrag_status", None), getattr(discovered, "qrag_truth", None), str(root))

    @staticmethod
    def _discovery_mode(source_chain: tuple[object, ...]) -> str | None:
        """Map only documented discovery stages to a durable, path-free mode."""
        stages = frozenset(item for item in source_chain if isinstance(item, str))
        if {"manifest_current", "live_current"} <= stages:
            return "manifest_then_live"
        if "manifest_current" in stages:
            return "manifest_current"
        if "live_current" in stages:
            return "live_current"
        if "qrag_search" in stages:
            return "qrag_current"
        return None
