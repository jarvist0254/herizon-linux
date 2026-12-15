"""Shared main-model capability broker (JARVIS U11 / U23 / U26 foundation).

Typed ``CapabilityRequest`` → ``CapabilityDecision``. Default deny.
Allowlist only:
  - enumerate_displays (read)
  - list_windows (read)
  - list_apps (read inventory)
  - open_registered_project (must exist in project registry; no arbitrary exec)
  - speak_local (routes to li.voice session; no cloud)

Main reasoning models call the broker directly. A tiny router must not be the
only invocation path — ``CapabilityBroker.request`` is the shared gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, MutableMapping, Protocol, Sequence

from li.capabilities.action_contracts import ActionRequest, parse_action_request


class CapabilityId(str, Enum):
    ENUMERATE_DISPLAYS = "enumerate_displays"
    LIST_WINDOWS = "list_windows"
    LIST_APPS = "list_apps"
    OPEN_REGISTERED_PROJECT = "open_registered_project"
    SPEAK_LOCAL = "speak_local"
    FILES_OPEN = "files.open"


ALLOWED_CAPABILITY_IDS: frozenset[str] = frozenset(c.value for c in CapabilityId)


class DeniedCapabilityError(PermissionError):
    """Raised only when callers opt into exception mode on deny."""


class ProjectRegistryView(Protocol):
    """Minimal project-registry surface required by open_registered_project."""

    def get(self, project_id: str) -> Any: ...


class VoiceSessionView(Protocol):
    """Minimal voice session surface for speak_local (no cloud)."""

    def start_speaking(self, utterance_id: str) -> None: ...


DisplayEnumerator = Callable[[], Sequence[Mapping[str, Any]]]
WindowEnumerator = Callable[[], Sequence[Mapping[str, Any]]]
AppInventoryFn = Callable[[], Sequence[Any]]


@dataclass(frozen=True)
class CapabilityRequest:
    """Typed capability invocation from a main model or other authorized caller."""

    capability_id: str
    local_task_id: str
    args: Mapping[str, Any] = field(default_factory=dict)
    conversation_id: str | None = None
    factory_task_id: str | None = None
    requester: str = "main_model"
    requester_id: str | None = None
    request_key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.capability_id, str) or not self.capability_id.strip():
            raise ValueError("capability_id is required")
        if not isinstance(self.local_task_id, str) or not self.local_task_id.strip():
            raise ValueError("local_task_id is required")
        if not isinstance(self.requester, str) or not self.requester.strip():
            raise ValueError("requester is required")
        if self.args is None or not isinstance(self.args, Mapping):
            raise ValueError("args must be a mapping")
        # Freeze args into an ordinary dict copy so callers cannot mutate later.
        object.__setattr__(self, "args", dict(self.args))
        object.__setattr__(self, "capability_id", self.capability_id.strip())
        object.__setattr__(self, "local_task_id", self.local_task_id.strip())
        object.__setattr__(self, "requester", self.requester.strip())
        if self.requester_id is not None:
            if not isinstance(self.requester_id, str) or not self.requester_id.strip():
                raise ValueError("requester_id must be non-empty when provided")
            object.__setattr__(self, "requester_id", self.requester_id.strip())
        if self.conversation_id is not None:
            if not isinstance(self.conversation_id, str) or not self.conversation_id.strip():
                raise ValueError("conversation_id must be non-empty when provided")
            object.__setattr__(self, "conversation_id", self.conversation_id.strip())
        if self.factory_task_id is not None:
            if not isinstance(self.factory_task_id, str) or not self.factory_task_id.strip():
                raise ValueError("factory_task_id must be non-empty when provided")
            object.__setattr__(self, "factory_task_id", self.factory_task_id.strip())
        if self.request_key is not None:
            if not isinstance(self.request_key, str) or not self.request_key.strip():
                raise ValueError("request_key must be non-empty when provided")
            object.__setattr__(self, "request_key", self.request_key.strip())


@dataclass(frozen=True)
class CapabilityResult:
    """Observable result payload for an allowed capability."""

    data: Mapping[str, Any] = field(default_factory=dict)
    status: str = "ok"
    provenance: str = "local"

    def __post_init__(self) -> None:
        if not isinstance(self.data, Mapping):
            raise ValueError("data must be a mapping")
        if not isinstance(self.status, str) or not self.status:
            raise ValueError("status must be a non-empty string")
        if not isinstance(self.provenance, str) or not self.provenance:
            raise ValueError("provenance must be a non-empty string")
        object.__setattr__(self, "data", dict(self.data))


@dataclass(frozen=True)
class CapabilityDecision:
    """Allow/deny decision with reason, optional result, and provenance."""

    allowed: bool
    capability_id: str
    reason: str
    local_task_id: str
    result: CapabilityResult | None = None
    requester: str = "main_model"
    requester_id: str | None = None
    conversation_id: str | None = None
    factory_task_id: str | None = None
    offline: bool = False
    availability: str = "available"

    def __post_init__(self) -> None:
        if type(self.allowed) is not bool:
            raise ValueError("allowed must be bool")
        if not isinstance(self.capability_id, str) or not self.capability_id:
            raise ValueError("capability_id is required")
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("reason is required")
        if not isinstance(self.local_task_id, str) or not self.local_task_id:
            raise ValueError("local_task_id is required")
        if self.result is not None and not isinstance(self.result, CapabilityResult):
            raise ValueError("result must be CapabilityResult or None")
        if self.allowed and self.result is None:
            raise ValueError("allowed decisions must include a result")
        if not self.allowed and self.result is not None:
            raise ValueError("denied decisions must not include a result")

    def to_public_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "allowed": self.allowed,
            "capability_id": self.capability_id,
            "reason": self.reason,
            "local_task_id": self.local_task_id,
            "requester": self.requester,
            "requester_id": self.requester_id,
            "conversation_id": self.conversation_id,
            "factory_task_id": self.factory_task_id,
            "offline": self.offline,
            "availability": self.availability,
        }
        if self.result is not None:
            payload["result"] = {
                "status": self.result.status,
                "provenance": self.result.provenance,
                "data": dict(self.result.data),
            }
        else:
            payload["result"] = None
        return payload


def _deny(
    request: CapabilityRequest,
    reason: str,
    *,
    offline: bool = False,
    availability: str = "denied",
) -> CapabilityDecision:
    return CapabilityDecision(
        allowed=False,
        capability_id=request.capability_id,
        reason=reason,
        local_task_id=request.local_task_id,
        result=None,
        requester=request.requester,
        requester_id=request.requester_id,
        conversation_id=request.conversation_id,
        factory_task_id=request.factory_task_id,
        offline=offline,
        availability=availability,
    )


def _allow(
    request: CapabilityRequest,
    reason: str,
    data: Mapping[str, Any],
    *,
    provenance: str = "local",
    status: str = "ok",
    availability: str = "available",
) -> CapabilityDecision:
    return CapabilityDecision(
        allowed=True,
        capability_id=request.capability_id,
        reason=reason,
        local_task_id=request.local_task_id,
        result=CapabilityResult(data=data, status=status, provenance=provenance),
        requester=request.requester,
        requester_id=request.requester_id,
        conversation_id=request.conversation_id,
        factory_task_id=request.factory_task_id,
        offline=False,
        availability=availability,
    )


class CapabilityBroker:
    """Fail-closed shared broker. Discoverable allowlist; default deny."""

    VERSION = "capability-broker/v1"

    def __init__(
        self,
        *,
        project_registry: ProjectRegistryView | None = None,
        voice_session: VoiceSessionView | None = None,
        display_enumerator: DisplayEnumerator | None = None,
        window_enumerator: WindowEnumerator | None = None,
        app_inventory: AppInventoryFn | None = None,
        task_identity_registry: Any | None = None,
        action_authorizer: Callable[[CapabilityRequest, ActionRequest], None] | None = None,
        action_dispatcher: Callable[[ActionRequest], tuple[Mapping[str, Any], bool]] | None = None,
        offline: bool = False,
    ) -> None:
        self._project_registry = project_registry
        self._voice_session = voice_session
        self._display_enumerator = display_enumerator
        self._window_enumerator = window_enumerator
        self._app_inventory = app_inventory
        self._task_identity_registry = task_identity_registry
        self._action_authorizer = action_authorizer
        self._action_dispatcher = action_dispatcher
        self._offline = bool(offline)
        self._handlers: MutableMapping[str, Callable[[CapabilityRequest], CapabilityDecision]] = {
            CapabilityId.ENUMERATE_DISPLAYS.value: self._handle_enumerate_displays,
            CapabilityId.LIST_WINDOWS.value: self._handle_list_windows,
            CapabilityId.LIST_APPS.value: self._handle_list_apps,
            CapabilityId.OPEN_REGISTERED_PROJECT.value: self._handle_open_registered_project,
            CapabilityId.SPEAK_LOCAL.value: self._handle_speak_local,
            CapabilityId.FILES_OPEN.value: self._handle_files_open,
        }

    def discover(self) -> tuple[dict[str, object], ...]:
        """Return allowlisted capability descriptors for main-model tool discovery."""
        return (
            {
                "capability_id": CapabilityId.ENUMERATE_DISPLAYS.value,
                "mode": "read",
                "description": "Enumerate attached displays (metadata only).",
            },
            {
                "capability_id": CapabilityId.LIST_WINDOWS.value,
                "mode": "read",
                "description": "List visible top-level windows (title/pid metadata).",
            },
            {
                "capability_id": CapabilityId.LIST_APPS.value,
                "mode": "read",
                "description": "Installed-app inventory (registry + Start Menu); no launch.",
            },
            {
                "capability_id": CapabilityId.OPEN_REGISTERED_PROJECT.value,
                "mode": "registry",
                "description": "Resolve a project that already exists in the project registry.",
            },
            {
                "capability_id": CapabilityId.SPEAK_LOCAL.value,
                "mode": "local_voice",
                "description": "Speak via local voice session only; never cloud TTS.",
            },
            {
                "capability_id": CapabilityId.FILES_OPEN.value,
                "mode": "user_session_effect",
                "execution": "prepared_only",
                "description": "Prepare one authorized registered document/app open action.",
            },
        )

    def request(self, request: CapabilityRequest) -> CapabilityDecision:
        """Evaluate and optionally execute an allowlisted capability.

        Main models call this directly. Unknown IDs and missing authority deny.
        """
        if not isinstance(request, CapabilityRequest):
            raise TypeError("request must be CapabilityRequest")

        if self._offline and request.capability_id not in {
            # Offline subset: pure local reads that do not need network still
            # require their enumerators; speak_local is local-only.
            CapabilityId.SPEAK_LOCAL.value,
            CapabilityId.OPEN_REGISTERED_PROJECT.value,
            CapabilityId.LIST_APPS.value,
            CapabilityId.ENUMERATE_DISPLAYS.value,
            CapabilityId.LIST_WINDOWS.value,
            CapabilityId.FILES_OPEN.value,
        }:
            return _deny(
                request,
                "broker is offline; capability unavailable",
                offline=True,
                availability="offline",
            )

        if request.capability_id not in ALLOWED_CAPABILITY_IDS:
            return _deny(
                request,
                f"capability not allowlisted (default deny): {request.capability_id}",
                availability="not_allowlisted",
            )

        handler = self._handlers.get(request.capability_id)
        if handler is None:
            return _deny(
                request,
                f"capability allowlisted but handler missing (fail closed): {request.capability_id}",
                availability="handler_missing",
            )

        # Pre-check cross-system identity collisions before side effects.
        identity_error = self._precheck_task_identity(request)
        if identity_error is not None:
            return _deny(
                request,
                f"task identity rejected: {identity_error}",
                availability="identity_collision",
            )

        try:
            decision = handler(request)
        except Exception as exc:  # noqa: BLE001 - fail closed, never raise as allow
            return _deny(
                request,
                f"capability execution failed closed: {exc}",
                availability="error",
            )

        if not isinstance(decision, CapabilityDecision):
            return _deny(
                request,
                "handler returned non-CapabilityDecision (fail closed)",
                availability="error",
            )

        if decision.allowed and request.capability_id != CapabilityId.FILES_OPEN.value:
            bind_error = self._bind_task_identity(request)
            if bind_error is not None:
                # Extremely rare race: treat as deny so identity stays consistent.
                return _deny(
                    request,
                    f"task identity rejected: {bind_error}",
                    availability="identity_collision",
                )

        return decision

    def request_or_raise(self, request: CapabilityRequest) -> CapabilityDecision:
        """Same as ``request`` but raises ``DeniedCapabilityError`` on deny."""
        decision = self.request(request)
        if not decision.allowed:
            raise DeniedCapabilityError(decision.reason)
        return decision

    def _precheck_task_identity(self, request: CapabilityRequest) -> str | None:
        """Return error string if request would collide with existing bindings."""
        if self._task_identity_registry is None:
            return None

        from li.capabilities.task_identity import TaskIdentityValidationError

        registry = self._task_identity_registry
        try:
            try:
                existing = registry.get(request.local_task_id)
            except KeyError:
                existing = None

            if existing is not None:
                if (
                    request.factory_task_id is not None
                    and existing.factory_task_id is not None
                    and request.factory_task_id != existing.factory_task_id
                ):
                    return "factory_task_id mismatch for existing local_task_id"
                if (
                    request.conversation_id is not None
                    and existing.conversation_id is not None
                    and request.conversation_id != existing.conversation_id
                ):
                    return "conversation_id mismatch for existing local_task_id"
                return None

            # New local task: factory/conversation keys must not already be owned.
            if request.factory_task_id is not None:
                try:
                    owner = registry.get_by_factory(request.factory_task_id)
                except KeyError:
                    owner = None
                if owner is not None and owner.local_task_id != request.local_task_id:
                    return (
                        f"factory_task_id already bound to {owner.local_task_id}: "
                        f"{request.factory_task_id}"
                    )
            if request.conversation_id is not None:
                try:
                    owner = registry.get_by_conversation(request.conversation_id)
                except KeyError:
                    owner = None
                if owner is not None and owner.local_task_id != request.local_task_id:
                    return (
                        f"conversation_id already bound to {owner.local_task_id}: "
                        f"{request.conversation_id}"
                    )
            return None
        except TaskIdentityValidationError as exc:
            return str(exc)

    def _bind_task_identity(self, request: CapabilityRequest) -> str | None:
        """Register identity on first successful allow; None if already present/ok."""
        if self._task_identity_registry is None:
            return None

        from li.capabilities.task_identity import (
            TaskIdentityCollision,
            TaskIdentityRecord,
            TaskIdentityValidationError,
        )

        registry = self._task_identity_registry
        try:
            try:
                registry.get(request.local_task_id)
                return None  # already bound and prechecked
            except KeyError:
                pass
            registry.register(
                TaskIdentityRecord(
                    local_task_id=request.local_task_id,
                    factory_task_id=request.factory_task_id,
                    conversation_id=request.conversation_id,
                    capability_id=request.capability_id,
                )
            )
            return None
        except TaskIdentityCollision as exc:
            return str(exc)
        except TaskIdentityValidationError as exc:
            return str(exc)

    # --- allowlisted handlers -------------------------------------------------

    def _handle_files_open(self, request: CapabilityRequest) -> CapabilityDecision:
        if set(request.args) != {"action"}:
            return _deny(
                request,
                "files.open accepts exactly one typed action and no executable or path arguments",
                availability="invalid_args",
            )
        try:
            action = parse_action_request(request.args["action"])
        except (TypeError, ValueError) as exc:
            return _deny(
                request,
                f"files.open action contract rejected: {exc}",
                availability="invalid_args",
            )
        if action.task_id != request.local_task_id:
            return _deny(
                request, "files.open task identity mismatch", availability="identity_mismatch"
            )
        if request.request_key is None or action.request_key != request.request_key:
            return _deny(
                request, "files.open request key mismatch", availability="identity_mismatch"
            )
        if action.requester.kind != request.requester:
            return _deny(
                request, "files.open requester kind mismatch", availability="identity_mismatch"
            )
        if request.requester_id is None or action.requester.id != request.requester_id:
            return _deny(
                request, "files.open requester identity mismatch", availability="identity_mismatch"
            )
        if self._action_authorizer is None:
            return _deny(
                request,
                "files.open unavailable: no registered-target authorizer bound",
                availability="unavailable",
            )
        if self._action_dispatcher is None:
            return _deny(
                request,
                "files.open unavailable: no durable action dispatcher bound",
                availability="unavailable",
            )
        try:
            self._action_authorizer(request, action)
        except (KeyError, OSError, PermissionError, TypeError, ValueError) as exc:
            return _deny(
                request,
                f"files.open authorization rejected: {exc}",
                availability="unauthorized",
            )
        try:
            stored, admitted = self._action_dispatcher(action)
        except (KeyError, OSError, PermissionError, TypeError, ValueError) as exc:
            return _deny(
                request,
                f"files.open durable admission failed closed: {exc}",
                availability="conflict",
            )
        if not isinstance(stored, Mapping) or type(admitted) is not bool:
            return _deny(
                request,
                "files.open dispatcher returned an invalid result",
                availability="error",
            )
        if (
            stored.get("action_id") != action.action_id
            or stored.get("task_id") != action.task_id
            or stored.get("request_sha256") != action.digest
            or not isinstance(stored.get("state"), str)
        ):
            return _deny(
                request,
                "files.open dispatcher result does not match the authorized action",
                availability="error",
            )
        state = str(stored["state"])
        return _allow(
            request,
            "files.open action authorized and durably recorded",
            {
                "action_id": action.action_id,
                "task_id": action.task_id,
                "request_digest": action.digest,
                "state": state,
                "admitted": admitted,
            },
            provenance="local.work_store",
            status="prepared" if admitted else "existing",
        )

    def _handle_enumerate_displays(self, request: CapabilityRequest) -> CapabilityDecision:
        if self._display_enumerator is None:
            return _deny(
                request,
                "enumerate_displays unavailable: no display enumerator bound",
                availability="unavailable",
            )
        try:
            raw = self._display_enumerator()
        except Exception as exc:  # noqa: BLE001
            return _deny(
                request,
                f"enumerate_displays failed closed: {exc}",
                availability="error",
            )
        displays = _normalize_display_rows(raw)
        return _allow(
            request,
            "enumerate_displays allowed (read)",
            {"displays": displays, "count": len(displays)},
            provenance="local.displays",
        )

    def _handle_list_windows(self, request: CapabilityRequest) -> CapabilityDecision:
        if self._window_enumerator is None:
            return _deny(
                request,
                "list_windows unavailable: no window enumerator bound",
                availability="unavailable",
            )
        try:
            raw = self._window_enumerator()
        except Exception as exc:  # noqa: BLE001
            return _deny(
                request,
                f"list_windows failed closed: {exc}",
                availability="error",
            )
        windows = _normalize_window_rows(raw)
        return _allow(
            request,
            "list_windows allowed (read)",
            {"windows": windows, "count": len(windows)},
            provenance="local.windows",
        )

    def _handle_list_apps(self, request: CapabilityRequest) -> CapabilityDecision:
        if self._app_inventory is None:
            return _deny(
                request,
                "list_apps unavailable: no app inventory bound",
                availability="unavailable",
            )
        try:
            raw = self._app_inventory()
        except Exception as exc:  # noqa: BLE001
            return _deny(
                request,
                f"list_apps failed closed: {exc}",
                availability="error",
            )
        apps: list[dict[str, object]] = []
        for item in raw:
            if hasattr(item, "to_public_dict"):
                apps.append(dict(item.to_public_dict()))
            elif isinstance(item, Mapping):
                apps.append(dict(item))
            else:
                return _deny(
                    request,
                    f"list_apps inventory item has unsupported type: {type(item)!r}",
                    availability="error",
                )
        return _allow(
            request,
            "list_apps allowed (read inventory)",
            {
                "apps": apps,
                "count": len(apps),
                "connected": "NOT_CHECKED",
                "callable": "NOT_CHECKED",
                "tested": "NOT_CHECKED",
            },
            provenance="local.app_inventory",
        )

    def _handle_open_registered_project(
        self, request: CapabilityRequest
    ) -> CapabilityDecision:
        if self._project_registry is None:
            return _deny(
                request,
                "open_registered_project unavailable: no project registry bound",
                availability="unavailable",
            )
        project_id = request.args.get("project_id")
        if not isinstance(project_id, str) or not project_id.strip():
            return _deny(
                request,
                "open_registered_project requires args.project_id",
                availability="invalid_args",
            )
        project_id = project_id.strip()
        # Explicit refusal of launch/exec style args.
        for banned in ("executable", "exe", "command", "shell", "argv", "launch_path"):
            if banned in request.args:
                return _deny(
                    request,
                    f"open_registered_project refuses exec-style arg: {banned}",
                    availability="refused_exec",
                )
        try:
            project = self._project_registry.get(project_id)
        except KeyError:
            return _deny(
                request,
                f"project not in registry (fail closed): {project_id}",
                availability="not_registered",
            )
        except Exception as exc:  # noqa: BLE001
            return _deny(
                request,
                f"project registry lookup failed closed: {exc}",
                availability="error",
            )

        # Resolve identity only — never spawn processes or open shells.
        data = _project_public_view(project)
        data["opened"] = False
        data["launch"] = "not_performed"
        data["note"] = (
            "Registered project resolved only; arbitrary executable launch is out of scope"
        )
        return _allow(
            request,
            "open_registered_project allowed (registry resolve only)",
            data,
            provenance="local.project_registry",
            status="resolved",
        )

    def _handle_speak_local(self, request: CapabilityRequest) -> CapabilityDecision:
        if self._voice_session is None:
            return _deny(
                request,
                "speak_local unavailable: no local voice session bound",
                availability="unavailable",
            )
        text = request.args.get("text")
        utterance_id = request.args.get("utterance_id")
        if not isinstance(text, str) or not text.strip():
            return _deny(
                request,
                "speak_local requires non-empty args.text",
                availability="invalid_args",
            )
        if not isinstance(utterance_id, str) or not utterance_id.strip():
            return _deny(
                request,
                "speak_local requires non-empty args.utterance_id",
                availability="invalid_args",
            )
        # Refuse cloud routing hints.
        provider = request.args.get("provider")
        if isinstance(provider, str) and provider.strip().lower() not in {"", "local"}:
            return _deny(
                request,
                f"speak_local refuses non-local provider: {provider}",
                availability="refused_cloud",
            )
        for banned in ("cloud", "api_key", "endpoint", "voice_url"):
            if banned in request.args:
                return _deny(
                    request,
                    f"speak_local refuses cloud-related arg: {banned}",
                    availability="refused_cloud",
                )
        try:
            self._voice_session.start_speaking(utterance_id.strip())
        except Exception as exc:  # noqa: BLE001
            return _deny(
                request,
                f"speak_local voice session failed closed: {exc}",
                availability="error",
            )
        return _allow(
            request,
            "speak_local allowed (local voice session only)",
            {
                "utterance_id": utterance_id.strip(),
                "text_length": len(text.strip()),
                "provider": "local",
                "cloud": False,
                # Actual PCM playback remains NOT_CHECKED at foundation layer.
                "playback": "NOT_CHECKED",
            },
            provenance="local.voice.session",
            status="queued_local",
        )


def _normalize_display_rows(raw: Sequence[Mapping[str, Any]] | Sequence[Any]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise TypeError(f"display row must be mapping, got {type(item)!r}")
        display_id = item.get("id", item.get("display_id"))
        if display_id is None or str(display_id).strip() == "":
            raise ValueError("display row missing id")
        bounds = item.get("bounds")
        row: dict[str, object] = {
            "id": str(display_id),
            "label": str(item.get("label") or item.get("name") or f"Display {display_id}"),
        }
        if bounds is not None:
            if not isinstance(bounds, Mapping):
                raise ValueError("display bounds must be a mapping")
            row["bounds"] = {
                "x": int(bounds.get("x", 0)),
                "y": int(bounds.get("y", 0)),
                "width": int(bounds.get("width", 0)),
                "height": int(bounds.get("height", 0)),
            }
        if "scale_factor" in item or "scaleFactor" in item:
            scale = item.get("scale_factor", item.get("scaleFactor"))
            row["scale_factor"] = float(scale) if scale is not None else 1.0
        if "is_primary" in item or "primary" in item:
            row["is_primary"] = bool(item.get("is_primary", item.get("primary")))
        rows.append(row)
    return rows


def _normalize_window_rows(raw: Sequence[Mapping[str, Any]] | Sequence[Any]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise TypeError(f"window row must be mapping, got {type(item)!r}")
        title = item.get("title")
        if title is None:
            raise ValueError("window row missing title")
        row: dict[str, object] = {
            "title": str(title),
        }
        if "pid" in item:
            row["pid"] = int(item["pid"])
        if "hwnd" in item:
            row["hwnd"] = str(item["hwnd"])
        if "process_name" in item:
            # Metadata only — never a launch path execution.
            row["process_name"] = str(item["process_name"])
        rows.append(row)
    return rows


def _project_public_view(project: Any) -> dict[str, object]:
    if isinstance(project, Mapping):
        project_id = project.get("id") or project.get("project_id")
        name = project.get("name")
        root = project.get("root")
    else:
        project_id = getattr(project, "id", None)
        name = getattr(project, "name", None)
        root = getattr(project, "root", None)
    if not project_id:
        raise ValueError("project missing id")
    return {
        "project_id": str(project_id),
        "name": str(name) if name is not None else None,
        "root": str(root) if root is not None else None,
    }
