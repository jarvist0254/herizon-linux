"""Linux display/session adapter and the ``DISPLAY_UNAVAILABLE`` degraded mode.

HZ-045 ports the desktop/display facet; HZ-050 supplies its degraded mode.  The
requirement is verbatim from ``docs/portfolio/LINUX_SPEC.md``: "Boot a VM without
audio devices and without a graphical session as additional negative cases.  Report
AUDIO_UNAVAILABLE/DISPLAY_UNAVAILABLE and offer supported text-only task access;
missing devices must not crash-loop system services."

ARCHITECTURE's components table also forbids this lane from promising what a
compositor cannot do -- "Do not promise arbitrary Wayland window control where the
selected compositor provides no supported interface" -- so the surface is
*capability-shaped*: a window list is offered only when a session type is one the
adapter actually has an enumerator for, and an unknown compositor reports
``NOT_CHECKED`` rather than a confident empty list.

Presence is ported here because presence *is* a display facet.
``desktop/src/renderer/features/presence/presenceState.ts`` is the wire authority and
has no Python counterpart (verified 2026-09-24: zero matches for "presence" in
``server/gateway.py``), so :data:`PRESENCE_STATES` mirrors its fourteen literal state
names exactly and :class:`LinuxPresenceAdapter` only projects availability onto them
-- it never runs the desktop's state machine from Python.

Display and window rows are emitted in the shapes
``li/capabilities/broker.py:757`` ``_normalize_display_rows`` and ``:788``
``_normalize_window_rows`` already accept, which is how this module feeds the existing
broker instead of forking it.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from li.hz.availability import AvailabilityState, CapabilityFault
from li.integrations.linux.devices import (
    FACET_DISPLAY,
    FACET_NOTIFICATION,
    FACET_PRESENCE,
    FACET_WINDOW,
    AvailabilityTable,
    DeviceEndpoint,
    FacetAvailability,
    display_rows,
    facet_fault,
    window_rows,
)
from li.integrations.linux.platform import (
    GRAPHICAL_SESSIONS,
    SESSION_UNKNOWN,
    SESSION_WAYLAND,
    SESSION_X11,
    PlatformInfo,
    SystemView,
)

DISPLAY_CAPABILITY = "linux.display"
DISPLAY_UNAVAILABLE_CODE = "DISPLAY_UNAVAILABLE"
DISPLAY_AMBIGUOUS_CODE = "DISPLAY_NEEDS_SELECTION"
WINDOW_UNAVAILABLE_CODE = "WINDOW_ENUMERATION_UNAVAILABLE"
COMPOSITOR_NOT_CHECKED_CODE = "COMPOSITOR_INTERFACE_NOT_CHECKED"
DISPLAY_NEXT_ACTION = "display.restore_graphical_session"
NOTIFICATION_NEXT_ACTION = "notification.configure_portal"

#: Mirrors ``presenceState.ts`` ``PRESENCE_STATES`` exactly (order included).
PRESENCE_STATES: tuple[str, ...] = (
    "starting",
    "idle",
    "listening",
    "transcribing",
    "reasoning",
    "speaking",
    "muted",
    "offline",
    "waiting_for_decision",
    "model_loading",
    "resource_limited",
    "reconnecting",
    "interrupted",
    "failed",
)
#: The two states a headless session may honestly report.
PRESENCE_HEADLESS_STATES: frozenset[str] = frozenset({"offline", "idle"})
PRESENCE_OFFLINE = "offline"

#: Session types this lane has a supported window enumerator for.
SUPPORTED_WINDOW_SESSIONS: frozenset[str] = frozenset({SESSION_WAYLAND, SESSION_X11})


@dataclass(frozen=True)
class SessionFacts:
    """The compositor facts the adapter needs, from the platform probe."""

    session_type: str = SESSION_UNKNOWN
    display_name: str | None = None
    wayland_display: str | None = None
    compositor_interface: str | None = None

    @property
    def graphical(self) -> bool:
        return self.session_type in GRAPHICAL_SESSIONS

    @property
    def window_control_supported(self) -> bool:
        return self.session_type in SUPPORTED_WINDOW_SESSIONS and bool(
            self.compositor_interface
        )

    @classmethod
    def from_platform(cls, info: PlatformInfo, system: SystemView | None = None) -> "SessionFacts":
        """Derive session facts from a :class:`PlatformInfo` observation."""
        view = system
        wayland = None
        display = None
        if view is not None:
            wayland = (view.env("WAYLAND_DISPLAY") or "").strip() or None
            display = (view.env("DISPLAY") or "").strip() or None
        return cls(
            session_type=info.session_type,
            display_name=display if info.session_type == SESSION_X11 else None,
            wayland_display=wayland if info.session_type == SESSION_WAYLAND else None,
            compositor_interface=_interface_for(info.session_type),
        )


def _interface_for(session_type: str) -> str | None:
    if session_type == SESSION_WAYLAND:
        return "wayland"
    if session_type == SESSION_X11:
        return "x11"
    return None


DisplayEnumerator = Callable[[], Sequence[DeviceEndpoint]]
WindowEnumerator = Callable[[], Sequence[DeviceEndpoint]]


@dataclass(frozen=True)
class LinuxDisplayAdapter:
    """Display / window / notification facets for a Linux session.

    ``display_enumerator`` and ``window_enumerator`` are injected (the
    ``DisplayEnumerator`` / ``WindowEnumerator`` pattern from
    ``li/capabilities/broker.py``).  With no enumerator, a non-graphical session is
    ``UNAVAILABLE`` with ``DISPLAY_UNAVAILABLE`` and a *graphical* session with no
    enumerator is ``NOT_CHECKED`` -- the two are different answers and neither is a
    silently empty success.
    """

    session: SessionFacts
    display_enumerator: DisplayEnumerator | None = None
    window_enumerator: WindowEnumerator | None = None
    notification_fault: CapabilityFault | None = None
    capability: str = DISPLAY_CAPABILITY

    def __post_init__(self) -> None:
        if not isinstance(self.session, SessionFacts):
            raise ValueError("session must be SessionFacts")
        if not isinstance(self.capability, str) or not self.capability.strip():
            raise ValueError("capability is required")

    # -- refusals ------------------------------------------------------------ #

    def unavailable_fault(
        self, facet: str, *, reason: str | None = None, code: str = DISPLAY_UNAVAILABLE_CODE
    ) -> CapabilityFault:
        return facet_fault(
            facet,
            AvailabilityState.UNAVAILABLE,
            capability=self.capability,
            code=code,
            reason=reason or f"no graphical session is active (session_type={self.session.session_type})",
            next_action=DISPLAY_NEXT_ACTION,
            message=(
                "No desktop session is available, so nothing was shown. "
                "Text-only tasks still work."
            ),
            evidence_refs=("session/" + self.session.session_type,),
        )

    def not_checked_fault(self, facet: str, *, code: str, reason: str) -> CapabilityFault:
        return facet_fault(
            facet,
            AvailabilityState.NOT_CHECKED,
            capability=self.capability,
            code=code,
            reason=reason,
            next_action="display.provide_enumerator",
            message="This desktop capability has not been checked on this compositor.",
            evidence_refs=("session/" + self.session.session_type,),
        )

    # -- probing ------------------------------------------------------------- #

    def endpoints(self, facet: str) -> tuple[DeviceEndpoint, ...]:
        """The observed endpoints for a facet, or ``()`` when it cannot be observed."""
        enumerator = self.display_enumerator if facet == FACET_DISPLAY else self.window_enumerator
        if enumerator is None or not self.session.graphical:
            return ()
        return tuple(enumerator())

    def _facet(self, facet: str, *, code: str, not_checked_code: str) -> FacetAvailability:
        enumerator = self.display_enumerator if facet == FACET_DISPLAY else self.window_enumerator
        if not self.session.graphical:
            return FacetAvailability(
                facet,
                AvailabilityState.UNAVAILABLE,
                self.unavailable_fault(facet, code=code),
            )
        if enumerator is None:
            return FacetAvailability(
                facet,
                AvailabilityState.NOT_CHECKED,
                self.not_checked_fault(
                    facet,
                    code=not_checked_code,
                    reason=f"no {facet} enumerator is wired for a {self.session.session_type} session",
                ),
            )
        rows = tuple(enumerator())
        if not rows:
            return FacetAvailability(
                facet,
                AvailabilityState.DEGRADED,
                facet_fault(
                    facet,
                    AvailabilityState.DEGRADED,
                    capability=self.capability,
                    code=code,
                    reason=f"the {facet} enumerator returned no endpoints",
                    next_action=DISPLAY_NEXT_ACTION,
                    message="The desktop reported no usable surfaces.",
                    evidence_refs=("session/" + self.session.session_type,),
                ),
                endpoints=(),
            )
        return FacetAvailability(facet, AvailabilityState.AVAILABLE, None, rows)

    def availability(self) -> AvailabilityTable:
        display = self._facet(FACET_DISPLAY, code=DISPLAY_UNAVAILABLE_CODE,
                              not_checked_code="DISPLAY_ENUMERATOR_MISSING")
        window = self._facet(FACET_WINDOW, code=WINDOW_UNAVAILABLE_CODE,
                             not_checked_code=COMPOSITOR_NOT_CHECKED_CODE)
        if self.notification_fault is not None:
            notification = FacetAvailability(
                FACET_NOTIFICATION, self.notification_fault.state, self.notification_fault
            )
        elif not self.session.graphical:
            notification = FacetAvailability(
                FACET_NOTIFICATION,
                AvailabilityState.UNAVAILABLE,
                self.unavailable_fault(
                    FACET_NOTIFICATION,
                    reason="no session bus is reachable without a graphical session",
                    code=DISPLAY_UNAVAILABLE_CODE,
                ),
            )
        else:
            notification = FacetAvailability(
                FACET_NOTIFICATION,
                AvailabilityState.NOT_CHECKED,
                self.not_checked_fault(
                    FACET_NOTIFICATION,
                    code="NOTIFICATION_PORTAL_NOT_CHECKED",
                    reason="no desktop notification portal was probed in this suite",
                ),
            )
        presence = self.presence_availability()
        return AvailabilityTable((display, window, notification, presence))

    # -- the broker-facing port ---------------------------------------------- #

    def broker_display_rows(self) -> list[dict[str, object]]:
        return display_rows(self.endpoints(FACET_DISPLAY))

    def broker_window_rows(self) -> list[dict[str, object]]:
        return window_rows(self.endpoints(FACET_WINDOW))

    # -- presence port -------------------------------------------------------- #

    def presence_state(self) -> str:
        """The only presence projection a headless Linux session may claim."""
        return "idle" if self.session.graphical else PRESENCE_OFFLINE

    def presence_availability(self) -> FacetAvailability:
        if not self.session.graphical:
            return FacetAvailability(
                FACET_PRESENCE,
                AvailabilityState.UNAVAILABLE,
                self.unavailable_fault(
                    FACET_PRESENCE,
                    reason=(
                        "presence needs a display surface; session_type="
                        + self.session.session_type
                    ),
                ),
            )
        surfaces = self.endpoints(FACET_DISPLAY)
        if not surfaces:
            return FacetAvailability(
                FACET_PRESENCE,
                AvailabilityState.NEEDS_SELECTION,
                facet_fault(
                    FACET_PRESENCE,
                    AvailabilityState.NEEDS_SELECTION,
                    capability=self.capability,
                    code=DISPLAY_AMBIGUOUS_CODE,
                    reason="no display surface has been chosen for presence",
                    next_action="display.select_surface",
                    message="Choose a display for the presence surface.",
                    candidates=("primary",),
                ),
            )
        return FacetAvailability(
            FACET_PRESENCE, AvailabilityState.AVAILABLE, None, surfaces
        )

    def text_only_alternative(self) -> tuple[str, ...]:
        """The supported text-only access LINUX_SPEC asks the refusal to offer."""
        return (
            "cli.text_task",
            "retrieval.exact_search",
            "intent.shell.text_input",
        )


def headless_session(info: PlatformInfo) -> bool:
    """True when the platform probe says no compositor is reachable."""
    return not info.has_display or info.session_type == SESSION_UNKNOWN


__all__ = [
    "COMPOSITOR_NOT_CHECKED_CODE",
    "DISPLAY_AMBIGUOUS_CODE",
    "DISPLAY_CAPABILITY",
    "DISPLAY_NEXT_ACTION",
    "DISPLAY_UNAVAILABLE_CODE",
    "LinuxDisplayAdapter",
    "PRESENCE_HEADLESS_STATES",
    "PRESENCE_OFFLINE",
    "PRESENCE_STATES",
    "SUPPORTED_WINDOW_SESSIONS",
    "SessionFacts",
    "WINDOW_UNAVAILABLE_CODE",
    "headless_session",
]
