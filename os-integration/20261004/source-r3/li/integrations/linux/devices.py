"""Device facets, degraded-mode availability and the capability-broker port (HZ-045, HZ-050).

Three jobs, all of them the "OS adapters" row of ARCHITECTURE's components table:

1. **A facet vocabulary with a total state.**  Every device question resolves to one
   of the seven ``li/hz/availability.AvailabilityState`` values, and an *unobserved*
   facet is :data:`~li.hz.availability.AvailabilityState.NOT_CHECKED` -- never
   ``AVAILABLE``.  :class:`AvailabilityTable` is frozen, so a refusal cannot grow
   state; :func:`converge` proves it.
2. **The degraded-mode runtime.**  ``docs/portfolio/LINUX_SPEC.md`` "Boot,
   installation and updates" requires exactly this: "Boot a VM without audio devices
   and without a graphical session as additional negative cases.  Report
   AUDIO_UNAVAILABLE/DISPLAY_UNAVAILABLE and offer supported text-only task access;
   missing devices must not crash-loop system services."  :class:`TextOnlyRuntime`
   is that supported text-only access, and it *refuses* device-bound effects instead
   of quietly skipping them.
3. **The capability-broker port.**  ``li/capabilities/broker.py:226-249`` already
   injects ``display_enumerator``, ``window_enumerator`` and ``app_inventory`` as
   plain callables and turns their absence into a structured deny.  This module
   supplies those callables for Linux in the broker's own documented row shapes
   (``_normalize_display_rows`` at ``broker.py:757``, ``_normalize_window_rows`` at
   ``broker.py:788``), so the broker is ported by *feeding* it, never by forking it.

Deliberately absent: any launch path.  ``LinuxAppInventory`` reads ``.desktop``
metadata and drops ``Exec`` on the floor, mirroring ``_handle_open_registered_project``
(``broker.py:669``) which refuses ``executable``/``exe``/``command``/``shell``/``argv``
arguments, and ``_handle_list_apps`` (``broker.py:626-628``) which reports
``connected``/``callable``/``tested`` as ``NOT_CHECKED``.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from li.hz.availability import (
    NON_SUCCESS_STATES,
    OWNER_PLATFORM,
    AvailabilityState,
    CapabilityFault,
)
from li.hz.plan import EffectClass, Plan, PlanStep
from li.integrations.linux.platform import SystemView

# --------------------------------------------------------------------------- #
# Facets                                                                       #
# --------------------------------------------------------------------------- #

FACET_AUDIO = "audio"
FACET_MICROPHONE = "microphone"
FACET_SPEAKER = "speaker"
FACET_DISPLAY = "display"
FACET_WINDOW = "window"
FACET_APP_INVENTORY = "app_inventory"
FACET_NOTIFICATION = "notification"
FACET_PRESENCE = "presence"
FACET_SERVICE = "service"
FACET_PACKAGE = "package"
FACETS: frozenset[str] = frozenset(
    {
        FACET_AUDIO,
        FACET_MICROPHONE,
        FACET_SPEAKER,
        FACET_DISPLAY,
        FACET_WINDOW,
        FACET_APP_INVENTORY,
        FACET_NOTIFICATION,
        FACET_PRESENCE,
        FACET_SERVICE,
        FACET_PACKAGE,
    }
)
#: Capabilities that must not run when their facet is not available.
DEVICE_BOUND_FACETS: Mapping[str, str] = {
    "linux.audio.capture": FACET_MICROPHONE,
    "linux.audio.render": FACET_SPEAKER,
    "speak_local": FACET_SPEAKER,
    "listen_local": FACET_MICROPHONE,
    "enumerate_displays": FACET_DISPLAY,
    "list_windows": FACET_WINDOW,
    "desktop.notify": FACET_NOTIFICATION,
    "presence.show": FACET_PRESENCE,
}
#: The only effect classes a degraded (no audio, no graphics) session may execute.
TEXT_ONLY_EFFECTS: frozenset[str] = frozenset({EffectClass.NONE.value, EffectClass.READ.value})

MISSING_FACET_CODE = "DEVICE_FACET_NOT_OBSERVED"
DEPENDENCY_NOT_MET_CODE = "DEPENDENCY_NOT_MET"
OBSERVATION_MISSING_CODE = "OBSERVATION_MISSING"
HANDLER_MISSING_CODE = "CAPABILITY_HANDLER_MISSING"
DEVICE_EFFECT_REFUSED_CODE = "DEGRADED_SESSION_REFUSES_DEVICE_EFFECT"


@dataclass(frozen=True)
class DeviceEndpoint:
    """One enumerable endpoint.  Metadata only -- never PCM, never a recording path.

    ``metadata`` carries the facet-specific observations a row builder needs (a
    display's ``bounds``/``scale_factor``, a window's ``pid``).  It is copied out
    field by field by :func:`display_rows` / :func:`window_rows`, so an unexpected
    key -- a Win32 ``hwnd``, an exec line -- cannot reach a broker row.
    """

    endpoint_id: str
    name: str
    kind: str
    is_default: bool = False
    source: str = "injected"
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for field_name in ("endpoint_id", "name", "kind", "source"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")
        if type(self.is_default) is not bool:
            raise ValueError("is_default must be a bool")
        if not isinstance(self.metadata, Mapping):
            raise ValueError("metadata must be a mapping")


@runtime_checkable
class EndpointEnumerator(Protocol):
    def __call__(self) -> Sequence[DeviceEndpoint]: ...


def facet_fault(
    facet: str,
    state: AvailabilityState,
    *,
    capability: str,
    code: str,
    reason: str,
    next_action: str,
    message: str = "",
    candidates: tuple[str, ...] = (),
    evidence_refs: tuple[str, ...] = (),
    stage: str = "installed",
) -> CapabilityFault:
    """One construction point for a facet refusal, so codes stay stable."""
    return CapabilityFault(
        state=state,
        capability=capability or ("linux." + facet),
        code=code,
        reason=reason,
        owner=OWNER_PLATFORM,
        next_action=next_action,
        message=message or "This device is not available right now.",
        candidates=candidates,
        evidence_refs=evidence_refs or ("device/" + facet,),
        stage=stage,
    )


def not_checked_facet_fault(facet: str, *, capability: str = "") -> CapabilityFault:
    return facet_fault(
        facet,
        AvailabilityState.NOT_CHECKED,
        capability=capability or ("linux." + facet),
        code=MISSING_FACET_CODE,
        reason=f"the {facet} facet was never observed on this substrate",
        next_action="platform.observe_device_facet",
        message="This action was not checked against the device state, so it did not run.",
        stage="installed",
    )


@dataclass(frozen=True)
class FacetAvailability:
    """The state of one facet, with the refusal that goes with it."""

    facet: str
    state: AvailabilityState
    fault: CapabilityFault | None = None
    endpoints: tuple[DeviceEndpoint, ...] = ()

    def __post_init__(self) -> None:
        if self.facet not in FACETS:
            raise ValueError(f"facet must be one of {sorted(FACETS)}")
        if not isinstance(self.state, AvailabilityState):
            raise ValueError("state must be an AvailabilityState")
        if not isinstance(self.fault, (CapabilityFault, type(None))):
            raise ValueError("fault must be a CapabilityFault or None")
        if self.fault is not None and self.fault.state is not self.state:
            raise ValueError("a facet fault must carry the same state as the facet")
        if self.state in (AvailabilityState.UNAVAILABLE, AvailabilityState.DEGRADED):
            if self.fault is None:
                raise ValueError(
                    f"{self.state.value} must carry a fault with an owner and next_action"
                )
        if self.state in (AvailabilityState.AVAILABLE,) and self.fault is not None:
            raise ValueError("an AVAILABLE facet has no fault to report")
        if self.state is AvailabilityState.NEEDS_SELECTION:
            if self.fault is None or not self.fault.candidates:
                raise ValueError("NEEDS_SELECTION must carry candidates")
        if not isinstance(self.endpoints, tuple):
            raise ValueError("endpoints must be a tuple")

    @property
    def allowed(self) -> bool:
        return self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)


@dataclass(frozen=True)
class AvailabilityTable:
    """Frozen facet -> state map.  Being frozen *is* the no-crash-loop guarantee."""

    observations: tuple[FacetAvailability, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.observations, tuple):
            raise ValueError("observations must be a tuple of FacetAvailability")
        seen: set[str] = set()
        for item in self.observations:
            if not isinstance(item, FacetAvailability):
                raise ValueError("observations must contain FacetAvailability")
            if item.facet in seen:
                raise ValueError(f"duplicate facet {item.facet}")
            seen.add(item.facet)

    @property
    def facets(self) -> tuple[str, ...]:
        return tuple(item.facet for item in self.observations)

    def observation(self, facet: str) -> FacetAvailability | None:
        for item in self.observations:
            if item.facet == facet:
                return item
        return None

    def state_for(self, facet: str) -> AvailabilityState:
        """An unobserved facet is NOT_CHECKED.  Absence is never read as presence."""
        found = self.observation(facet)
        return found.state if found is not None else AvailabilityState.NOT_CHECKED

    def fault_for(self, facet: str, *, capability: str = "") -> CapabilityFault | None:
        found = self.observation(facet)
        if found is None:
            return not_checked_facet_fault(facet, capability=capability)
        return found.fault

    @property
    def degraded_facets(self) -> tuple[str, ...]:
        return tuple(
            item.facet
            for item in self.observations
            if item.state.value in NON_SUCCESS_STATES
        )

    @property
    def device_bound_work_possible(self) -> bool:
        return any(
            item.state is AvailabilityState.AVAILABLE
            for item in self.observations
            if item.facet in (FACET_DISPLAY, FACET_MICROPHONE, FACET_SPEAKER)
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "facets": [
                {
                    "facet": item.facet,
                    "state": item.state.value,
                    "code": None if item.fault is None else item.fault.code,
                    "endpoints": len(item.endpoints),
                }
                for item in self.observations
            ]
        }


# --------------------------------------------------------------------------- #
# No-crash-loop convergence                                                    #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ConvergenceReport:
    """Evidence that repeated refusal is idempotent and stateless."""

    times: int
    result_fingerprints: tuple[str, ...]
    state_snapshots: tuple[str, ...]

    @property
    def identical_refusals(self) -> bool:
        return len(set(self.result_fingerprints)) <= 1

    @property
    def no_state_growth(self) -> bool:
        return len(set(self.state_snapshots)) <= 1

    @property
    def converged(self) -> bool:
        return self.times > 0 and self.identical_refusals and self.no_state_growth

    def to_public_dict(self) -> dict[str, object]:
        return {
            "times": self.times,
            "identical_refusals": self.identical_refusals,
            "no_state_growth": self.no_state_growth,
            "converged": self.converged,
            "distinct_results": len(set(self.result_fingerprints)),
            "distinct_states": len(set(self.state_snapshots)),
        }


def _state_snapshot(target: Any) -> str:
    if target is None:
        return "<no-target>"
    values = getattr(target, "__dict__", None)
    if values is None:
        slots = getattr(type(target), "__slots__", ())
        pairs = {name: getattr(target, name, None) for name in slots}
        values = pairs
    try:
        return repr(sorted((str(key), repr(val)) for key, val in dict(values).items()))
    except Exception:  # noqa: BLE001 - an unsortable attribute still must be compared
        return repr(sorted(str(values)))


def converge(
    call: Callable[[], Any], *, times: int = 8, target: Any = None
) -> ConvergenceReport:
    """Call ``call()`` ``times`` and report whether refusal and state are identical.

    The suite uses this as the crash-loop control: a service that retried, queued, or
    accumulated history would show up as a differing ``state_snapshots`` entry.
    """
    if isinstance(times, bool) or not isinstance(times, int) or times < 1:
        raise ValueError("times must be a positive int")
    results: list[str] = []
    snapshots: list[str] = []
    for _ in range(times):
        snapshots.append(_state_snapshot(target))
        results.append(repr(call()))
    snapshots.append(_state_snapshot(target))
    return ConvergenceReport(times=times, result_fingerprints=tuple(results), state_snapshots=tuple(snapshots))


# --------------------------------------------------------------------------- #
# Degraded-mode text-only runtime                                              #
# --------------------------------------------------------------------------- #

StepHandler = Callable[[PlanStep], str]


@dataclass(frozen=True)
class StepOutcome:
    """What happened to one plan step.  ``observation`` is the postcondition evidence."""

    step_id: str
    capability: str
    state: AvailabilityState
    observation: str = ""
    fault: CapabilityFault | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.state, AvailabilityState):
            raise ValueError("state must be an AvailabilityState")
        if self.state is AvailabilityState.AVAILABLE:
            if not self.observation.strip():
                raise ValueError("an observed step must carry its postcondition observation")
            if self.fault is not None:
                raise ValueError("an observed step has no fault to report")
        elif self.fault is None:
            raise ValueError("a step that did not run must carry the refusal that stopped it")

    @property
    def ran(self) -> bool:
        return self.state is AvailabilityState.AVAILABLE

    def to_public_dict(self) -> dict[str, object]:
        return {
            "step_id": self.step_id,
            "capability": self.capability,
            "state": self.state.value,
            "observation": self.observation,
            "code": None if self.fault is None else self.fault.code,
        }


@dataclass(frozen=True)
class TextOnlyRuntime:
    """Executes READ/NONE plans when audio and graphics are both unavailable.

    ``handlers`` is the injected capability table (same shape as
    ``CapabilityBroker._handlers``).  A capability with no handler is
    ``NOT_CHECKED``, never ``AVAILABLE``: a degraded session may do less, it may not
    claim more.
    """

    availability: AvailabilityTable
    handlers: Mapping[str, StepHandler] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.availability, AvailabilityTable):
            raise ValueError("availability must be an AvailabilityTable")
        if not isinstance(self.handlers, Mapping):
            raise ValueError("handlers must be a mapping of capability to callable")

    # -- per-step questions -------------------------------------------------- #

    def facet_for_capability(self, capability: str) -> str | None:
        return DEVICE_BOUND_FACETS.get(capability)

    def refusal_for(self, step: PlanStep) -> CapabilityFault | None:
        """The reason this step cannot run here, or ``None`` when it may proceed."""
        if step.effect.value not in TEXT_ONLY_EFFECTS:
            return facet_fault(
                FACET_DISPLAY,
                AvailabilityState.DENIED,
                capability=step.capability,
                code=DEVICE_EFFECT_REFUSED_CODE,
                reason=(
                    f"a degraded session with no graphical session does not run "
                    f"{step.effect.value} effects"
                ),
                next_action="operator.restore_graphical_session",
                message="This action needs a desktop session that is not available.",
                evidence_refs=("effect/" + step.effect.value,),
            )
        facet = self.facet_for_capability(step.capability)
        if facet is None:
            return None
        state = self.availability.state_for(facet)
        if state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED):
            return None
        existing = self.availability.fault_for(facet, capability=step.capability)
        assert existing is not None  # facet_fault is mandatory for non-success states
        return existing

    # -- the run ------------------------------------------------------------- #

    def run(self, plan: Plan) -> tuple[StepOutcome, ...]:
        """Run every step that a degraded session can honestly complete."""
        if not isinstance(plan, Plan):
            raise ValueError("run() takes a Plan")
        if not plan.executable:
            raise ValueError("a plan with unresolved selection or ambiguity cannot run")
        handlers = dict(self.handlers)
        completed: set[str] = set()
        outcomes: list[StepOutcome] = []
        for step in plan.steps:
            blocked = tuple(dep for dep in step.depends_on if dep not in completed)
            if blocked:
                outcomes.append(
                    StepOutcome(
                        step_id=step.step_id,
                        capability=step.capability,
                        state=AvailabilityState.DENIED,
                        fault=facet_fault(
                            FACET_SERVICE,
                            AvailabilityState.DENIED,
                            capability=step.capability,
                            code=DEPENDENCY_NOT_MET_CODE,
                            reason="depends on " + ", ".join(blocked) + " which did not complete",
                            next_action="plan.review_dependency",
                            message="This step was skipped because an earlier step did not finish.",
                            evidence_refs=tuple("step/" + dep for dep in blocked),
                        ),
                    )
                )
                continue
            refusal = self.refusal_for(step)
            if refusal is not None:
                outcomes.append(
                    StepOutcome(
                        step_id=step.step_id,
                        capability=step.capability,
                        state=refusal.state,
                        fault=refusal,
                    )
                )
                continue
            handler = handlers.get(step.capability)
            if handler is None:
                outcomes.append(
                    StepOutcome(
                        step_id=step.step_id,
                        capability=step.capability,
                        state=AvailabilityState.NOT_CHECKED,
                        fault=facet_fault(
                            FACET_SERVICE,
                            AvailabilityState.NOT_CHECKED,
                            capability=step.capability,
                            code=HANDLER_MISSING_CODE,
                            reason="no handler is registered for this capability",
                            next_action="capability.register_handler",
                            message="No handler is available for this action, so nothing was done.",
                        ),
                    )
                )
                continue
            observation = str(handler(step) or "")
            if not observation.strip():
                outcomes.append(
                    StepOutcome(
                        step_id=step.step_id,
                        capability=step.capability,
                        state=AvailabilityState.NOT_CHECKED,
                        fault=facet_fault(
                            FACET_SERVICE,
                            AvailabilityState.NOT_CHECKED,
                            capability=step.capability,
                            code=OBSERVATION_MISSING_CODE,
                            reason="the handler returned no postcondition observation",
                            next_action="capability.fix_observation",
                            message="The action ran but its result could not be confirmed.",
                        ),
                    )
                )
                continue
            completed.add(step.step_id)
            outcomes.append(
                StepOutcome(
                    step_id=step.step_id,
                    capability=step.capability,
                    state=AvailabilityState.AVAILABLE,
                    observation=observation.strip(),
                )
            )
        return tuple(outcomes)


# --------------------------------------------------------------------------- #
# Capability-broker port                                                       #
# --------------------------------------------------------------------------- #


def display_rows(endpoints: Sequence[DeviceEndpoint]) -> list[dict[str, Any]]:
    """``enumerate_displays`` rows in ``broker._normalize_display_rows``' shape."""
    rows: list[dict[str, Any]] = []
    for item in endpoints:
        bounds = dict(item.metadata or {})
        rows.append(
            {
                "id": item.endpoint_id,
                "label": item.name,
                "bounds": {
                    "x": int(bounds.get("x", 0)),
                    "y": int(bounds.get("y", 0)),
                    "width": int(bounds.get("width", 0)),
                    "height": int(bounds.get("height", 0)),
                },
                "scale_factor": float(bounds.get("scale_factor", 1.0)),
                "is_primary": bool(item.is_default),
            }
        )
    return rows


def window_rows(endpoints: Sequence[DeviceEndpoint]) -> list[dict[str, Any]]:
    """``list_windows`` rows.  ``hwnd`` is a Win32 handle and is deliberately absent.

    Only the four keys this lane has a Linux source for are copied out of
    ``metadata``; anything else a compositor happens to expose is dropped, so a row
    can never smuggle a handle or a command line into the broker.
    """
    allowed = ("pid", "process_name", "workspace", "app_id")
    rows: list[dict[str, Any]] = []
    for item in endpoints:
        extra = dict(item.metadata or {})
        row: dict[str, Any] = {"title": item.name}
        for key in allowed:
            if extra.get(key) is not None:
                row[key] = extra[key]
        rows.append(row)
    return rows


@dataclass(frozen=True)
class LinuxAppEntry:
    """One ``.desktop`` entry: identity and provenance only, never an exec line."""

    desktop_id: str
    name: str
    source: str

    def __post_init__(self) -> None:
        for field_name in ("desktop_id", "name", "source"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")

    def as_inventory_row(self) -> dict[str, object]:
        return {
            "id": self.desktop_id,
            "name": self.name,
            "source": self.source,
            "connected": "NOT_CHECKED",
            "callable": "NOT_CHECKED",
            "tested": "NOT_CHECKED",
        }


DESKTOP_DIRECTORIES: tuple[str, ...] = (
    "/usr/share/applications",
    "/usr/local/share/applications",
    "~/.local/share/applications",
)
_EXEC_KEYS: frozenset[str] = frozenset({"exec", "tryexec", "startupnotify"})


def parse_desktop_entry(text: str, *, desktop_id: str, source: str) -> LinuxAppEntry | None:
    """Read ``Name=`` from a desktop entry, dropping every launch key."""
    name = ""
    for raw in str(text).splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "[")):
            continue
        key, _, value = line.partition("=")
        if not value:
            continue
        normalised = key.strip().lower()
        if normalised in _EXEC_KEYS:
            continue
        if normalised == "name":
            name = value.strip()
            break
    if not name:
        return None
    return LinuxAppEntry(desktop_id=desktop_id, name=name, source=source)


@dataclass(frozen=True)
class LinuxAppInventory:
    """The ``app_inventory`` callable for Linux, reading ``.desktop`` files.

    ``system`` is the injected :class:`~li.integrations.linux.platform.SystemView`,
    so a test points it at ``tmp_path`` and nothing on the real host is read.  The
    result is metadata only: an entry can be *named*, never launched, from here.
    """

    system: SystemView
    roots: Sequence[str] = DESKTOP_DIRECTORIES

    def __call__(self) -> tuple[dict[str, object], ...]:
        return tuple(entry.as_inventory_row() for entry in self.entries())

    def entries(self) -> tuple[LinuxAppEntry, ...]:
        """Per-user entries override system ones, in ``roots`` order.

        That is the desktop-entry precedence the XDG spec states and the one a real
        ``~/.local/share/applications`` override relies on; the last root listed wins.
        """
        by_id: dict[str, LinuxAppEntry] = {}
        for root in self.roots:
            expanded = self._expand(root)
            for name in self.system.list_dir(expanded):
                spelling = str(name)
                if not spelling.lower().endswith(".desktop"):
                    continue
                desktop_id = spelling[: -len(".desktop")]
                if not desktop_id.strip():
                    continue
                text = self.system.read_text(posix_join(expanded, spelling))
                if text is None:
                    continue
                entry = parse_desktop_entry(text, desktop_id=desktop_id, source=expanded)
                if entry is not None:
                    by_id[desktop_id.lower()] = entry
        return tuple(by_id[key] for key in sorted(by_id))

    def _expand(self, root: str) -> str:
        if root.startswith("~/"):
            home = self.system.env("HOME") or self.system.env("USERPROFILE") or ""
            if not home:
                return root
            return posix_join(home, root[2:])
        return root


def posix_join(*parts: str) -> str:
    cleaned = [str(part).strip("/\\") for part in parts if str(part).strip("/\\")]
    joined = "/".join(cleaned)
    if parts and str(parts[0]).startswith("/") and not joined.startswith("/"):
        joined = "/" + joined
    return joined


@dataclass(frozen=True)
class CapabilitySourceBundle:
    """The five broker seams, supplied for Linux.

    ``as_broker_kwargs()`` is the whole point: it returns exactly the keyword names
    ``CapabilityBroker.__init__`` accepts, so the broker is configured for Linux
    without a subclass and without a second registry.
    """

    display_enumerator: Callable[[], Sequence[Mapping[str, Any]]] | None = None
    window_enumerator: Callable[[], Sequence[Mapping[str, Any]]] | None = None
    app_inventory: Callable[[], Sequence[Any]] | None = None
    project_registry: Any | None = None
    voice_session: Any | None = None
    availability: AvailabilityTable = AvailabilityTable()

    def as_broker_kwargs(self) -> dict[str, Any]:
        return {
            "display_enumerator": self.display_enumerator,
            "window_enumerator": self.window_enumerator,
            "app_inventory": self.app_inventory,
            "project_registry": self.project_registry,
            "voice_session": self.voice_session,
        }

    def unsupported_capabilities(self) -> tuple[str, ...]:
        missing = []
        if self.display_enumerator is None:
            missing.append("enumerate_displays")
        if self.window_enumerator is None:
            missing.append("list_windows")
        if self.app_inventory is None:
            missing.append("list_apps")
        if self.voice_session is None:
            missing.append("speak_local")
        if self.project_registry is None:
            missing.append("open_registered_project")
        return tuple(missing)


__all__ = [
    "AvailabilityTable",
    "CapabilitySourceBundle",
    "ConvergenceReport",
    "DESKTOP_DIRECTORIES",
    "DEPENDENCY_NOT_MET_CODE",
    "DEVICE_BOUND_FACETS",
    "DEVICE_EFFECT_REFUSED_CODE",
    "DeviceEndpoint",
    "FACETS",
    "FACET_APP_INVENTORY",
    "FACET_AUDIO",
    "FACET_DISPLAY",
    "FACET_MICROPHONE",
    "FACET_NOTIFICATION",
    "FACET_PACKAGE",
    "FACET_PRESENCE",
    "FACET_SERVICE",
    "FACET_SPEAKER",
    "FACET_WINDOW",
    "FacetAvailability",
    "HANDLER_MISSING_CODE",
    "LinuxAppEntry",
    "LinuxAppInventory",
    "MISSING_FACET_CODE",
    "OBSERVATION_MISSING_CODE",
    "StepOutcome",
    "TEXT_ONLY_EFFECTS",
    "DEVICE_EFFECT_REFUSED_CODE",
    "TextOnlyRuntime",
    "converge",
    "display_rows",
    "facet_fault",
    "not_checked_facet_fault",
    "parse_desktop_entry",
    "window_rows",
]
