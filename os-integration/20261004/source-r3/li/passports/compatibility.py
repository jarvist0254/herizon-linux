"""Compatibility route passports — HZ-069 (LINUX_SPEC "Desktop product and
compatibility", ARCHITECTURE §6 "Compatibility" head row, release gate 12).

The spec sentences this module is built around:

*"Each route declares file-format fidelity, device access, offline behavior,
performance and security limits. Never infer universal gaming support from Proton or
full commercial-app support from web availability."*

*"Compatibility | Select native, sandboxed, web, Wine/Proton, VM or remote route |
Untested routes remain NOT_CHECKED."* (ARCHITECTURE §6)

Two things are kept deliberately far apart:

*availability* — :class:`RouteObservation`, "this machine has ``flatpak`` in ``$PATH``"
*support*      — :class:`Passport`, "this route was measured and here is what it does"

:func:`assess_compatibility` is the only way to a route verdict and it reads the second
from the *measurements*, never from the first.  A present-but-untested route is
``NOT_CHECKED`` and its reason names the measurements that are missing, dimension by
dimension.  There is no function in this file that maps an observation to a state; the
type of :func:`assess_compatibility` requires ``RouteMeasurement`` records to produce
anything other than ``NOT_CHECKED``.

Every route carries its five declared limit dimensions
(``fidelity``, ``device_access``, ``offline``, ``performance``, ``security``) — a route
passport with an empty limit string cannot be built.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping, Optional, Sequence

from li.passports.hardware import (
    DeviceIdentity,
    Measurement,
    Passport,
    PassportState,
    not_checked_passport,
    parse_passport_state,
)

__all__ = [
    "BANNED_CLAIM_PHRASES",
    "LIMIT_DIMENSIONS",
    "ROUTE_CATALOG",
    "ROUTE_ORDER",
    "ROUTE_REQUIRES_DEVICE",
    "ROUTE_UNIVERSAL_CLAIMS",
    "ClaimRefused",
    "Route",
    "RouteLimits",
    "RouteMeasurement",
    "RouteObservation",
    "assess_compatibility",
    "build_compatibility_matrix",
    "compatibility_claim",
    "missing_dimensions",
    "parse_route",
    "route_limits",
]


class Route(str, Enum):
    """The six routes LINUX_SPEC names, no more."""

    NATIVE = "native"
    SANDBOXED = "sandboxed"
    WEB = "web"
    WINE_PROTON = "wine_proton"
    BOUNDED_VM = "bounded_vm"
    REMOTE = "remote"


ROUTE_ORDER: tuple[Route, ...] = (
    Route.NATIVE,
    Route.SANDBOXED,
    Route.WEB,
    Route.WINE_PROTON,
    Route.BOUNDED_VM,
    Route.REMOTE,
)

#: The five dimensions a route must be measured against.  ``RouteLimits`` is keyed by
#: exactly these, so a route cannot be declared with three of five.
LIMIT_DIMENSIONS: tuple[str, ...] = (
    "fidelity",
    "device_access",
    "offline",
    "performance",
    "security",
)

#: The universal claim each route is most often sold as, recorded so the code can name
#: the claim it refuses.  The values are what must *never* be asserted; the measured
#: scope replaces them.
ROUTE_UNIVERSAL_CLAIMS: Mapping[Route, str] = MappingProxyType(
    {
        Route.NATIVE: "native packages always integrate (portals and permissions still apply)",
        Route.SANDBOXED: "a sandboxed app has the same reach as a packaged-native one",
        Route.WEB: "web availability means full commercial app support",
        Route.WINE_PROTON: "Proton means universal gaming support",
        Route.BOUNDED_VM: "a VM route means the host's devices and files are available",
        Route.REMOTE: "a remote session counts as offline-capable local support",
    }
)

#: Phrase level refusal for operator-facing copy (§"Best-feature observatory": avoid a
#: universal "best of all distros" claim; §"Desktop product and compatibility").
BANNED_CLAIM_PHRASES: tuple[str, ...] = (
    "universal gaming",
    "every game",
    "all games",
    "full commercial app support",
    "best of all distros",
    "works out of the box",
    "fully supported",
)


def parse_route(value: object) -> Route:
    """Strict route parse; ``proton``/``flatpak``/``pwa`` normalize onto their route."""
    if isinstance(value, Route):
        return value
    aliases = {
        "wine": Route.WINE_PROTON,
        "proton": Route.WINE_PROTON,
        "wine/proton": Route.WINE_PROTON,
        "flatpak": Route.SANDBOXED,
        "snap": Route.SANDBOXED,
        "pwa": Route.WEB,
        "browser": Route.WEB,
        "vm": Route.BOUNDED_VM,
        "qemu": Route.BOUNDED_VM,
        "remote_windows": Route.REMOTE,
    }
    if isinstance(value, str):
        text = value.strip().lower().replace("-", "_").replace(" ", "_")
        if text in aliases:
            return aliases[text]
        for member in Route:
            if member.value == text:
                return member
    raise ValueError(f"route must be one of {[member.value for member in Route]}, got {value!r}")


@dataclass(frozen=True)
class RouteLimits:
    """The declared limits of a route — one non-empty statement per dimension."""

    fidelity: str
    device_access: str
    offline: str
    performance: str
    security: str

    def __post_init__(self) -> None:
        for dimension in LIMIT_DIMENSIONS:
            value = getattr(self, dimension)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"a route must declare its {dimension} limit, got {value!r}")
            object.__setattr__(self, dimension, value.strip())

    def as_dimension_statements(self) -> tuple[str, ...]:
        return tuple(f"{dimension}: {getattr(self, dimension)}" for dimension in LIMIT_DIMENSIONS)

    def dimension(self, name: str) -> str:
        if name not in LIMIT_DIMENSIONS:
            raise ValueError(f"{name} is not a limit dimension")
        return getattr(self, name)


#: Declared routes, from LINUX_SPEC "Desktop product and compatibility".  These are
#: *declarations of the mechanism's boundary*, not verdicts: no route here is PASS, and
#: :func:`assess_compatibility` never reads them as evidence of support.
_ROUTE_LIMIT_STATEMENTS: Mapping[Route, RouteLimits] = MappingProxyType(
    {
        Route.NATIVE: RouteLimits(
            fidelity=(
                "full fidelity for formats the packaged application itself handles; file "
                "association and clipboard are the session's, not Herizon's to promise"
            ),
            device_access=(
                "direct access to devices the session grants; a portal or permission may "
                "still refuse a specific device"
            ),
            offline=(
                "usable offline once installed; a model, ASR or TTS asset that was never "
                "downloaded remains unavailable offline"
            ),
            performance="host performance with no translation layer between app and kernel",
            security=(
                "runs with the user's privileges and the distro's update authority; "
                "publisher and SBOM provenance must be shown per package"
            ),
        ),
        Route.SANDBOXED: RouteLimits(
            fidelity=(
                "only file formats reachable through the granted portals; a format stored "
                "outside the sandbox's visible paths is not supported by this route"
            ),
            device_access=(
                "no USB, serial, raw ALSA/PipeWire device, or display control unless the "
                "manifest declares that permission and it was granted"
            ),
            offline=(
                "the app runs offline once its runtime is installed; runtime and app "
                "updates, and first-run fetches, need network"
            ),
            performance=(
                "near-host after start, with a cold-start and I/O cost from the sandbox; "
                "the numbers are per-app measurements, not a property of Flatpak"
            ),
            security=(
                "namespace and seccomp confinement with an explicit permission list; a "
                "granted filesystem or session-bus portal widens reach back toward native"
            ),
        ),
        Route.WEB: RouteLimits(
            fidelity=(
                "only formats the browser decodes; no shell integration, no local file "
                "association unless the PWA registers one and it was verified"
            ),
            device_access=(
                "no local peripheral access beyond the browser's own device APIs, each "
                "prompted per session; printers, serial devices and system audio are absent"
            ),
            offline=(
                "none unless the app ships a verified service-worker cache; availability of "
                "a web app is not evidence of offline support"
            ),
            performance=(
                "bounded by the browser and the network round trip; a remote render is not "
                "local latency and must not be quoted as if it were"
            ),
            security=(
                "site origin and provider account scope; credentials and document content "
                "leave this machine, so no Herizon authority is granted by this route"
            ),
        ),
        Route.WINE_PROTON: RouteLimits(
            fidelity=(
                "Win32 API and D3D-to-Vulkan translation only; DRM, kernel-mode drivers, "
                "shell extensions and anti-cheat clients are commonly unsupported per title"
            ),
            device_access=(
                "only devices the translation layer exposes; a dongle, audio interface or "
                "capture card behind a Windows driver is not passed through by this route"
            ),
            offline=(
                "usable offline once the prefix and Proton runtime exist; a first run that "
                "downloads a runtime or launches a license check is not offline"
            ),
            performance=(
                "translation overhead applies; frame time, load time and audio latency "
                "parity are unproven per title until measured on this hardware"
            ),
            security=(
                "an unverified Windows binary tree runs in a user-writable prefix; no "
                "elevated Herizon authority may ever be attached to this route"
            ),
        ),
        Route.BOUNDED_VM: RouteLimits(
            fidelity=(
                "full guest fidelity; host integration is limited to the display, "
                "clipboard and shared-folder channels the configuration actually enables"
            ),
            device_access=(
                "assigned devices only; USB or audio passthrough is a configuration act "
                "that must be observed per device, never assumed from the hypervisor"
            ),
            offline=(
                "the guest runs offline; host-side sync, activation and update traffic may "
                "not, and the VM must be proven to boot without them"
            ),
            performance=(
                "vCPU, RAM and disk allocation decide it; without GPU passthrough the "
                "guest is software-graphics and cannot certify a physical GPU"
            ),
            security=(
                "isolation depends on the hypervisor configuration, Secure Boot state and "
                "shared-folder policy; a bounded VM is not automatically a safe one"
            ),
        ),
        Route.REMOTE: RouteLimits(
            fidelity=(
                "whatever the remote host renders, streamed; local formats exist only "
                "through a verified redirection channel"
            ),
            device_access=(
                "local peripherals appear in the session only if redirection is enabled "
                "and measured for that device class"
            ),
            offline=(
                "none: without connectivity the route does not exist, so no offline claim "
                "may ever be recorded for it"
            ),
            performance=(
                "network-bound; latency, jitter and codec quality are the ceiling, and "
                "they are measurements rather than properties of the provider"
            ),
            security=(
                "credentials and screen content are processed on another tenant's "
                "hardware; business data sent this way is outside Herizon's data scope"
            ),
        ),
    }
)

ROUTE_CATALOG: Mapping[Route, RouteLimits] = MappingProxyType(dict(_ROUTE_LIMIT_STATEMENTS))

#: Declared per-route device dependency.  A route that needs a specific device to mean
#: anything (a GPU for Wine/Proton, an audio device for a VM's passthrough) is recorded
#: here so :func:`assess_compatibility` can require the device observation.
ROUTE_REQUIRES_DEVICE: Mapping[Route, bool] = MappingProxyType(
    {
        Route.NATIVE: False,
        Route.SANDBOXED: False,
        Route.WEB: False,
        Route.WINE_PROTON: True,
        Route.BOUNDED_VM: True,
        Route.REMOTE: False,
    }
)


def route_limits(route: object) -> RouteLimits:
    """The declared boundary of a route."""
    parsed = parse_route(route)
    return ROUTE_CATALOG[parsed]


@dataclass(frozen=True)
class RouteObservation:
    """What the machine appears to have.  This is availability, never support.

    ``present`` cannot turn into a verdict: the type is not accepted anywhere a state is
    produced, and :func:`assess_compatibility` reads it only to write the reason string.
    """

    route: Route
    present: bool
    how: str = ""
    implementation: str = ""
    version: str = ""
    observed_at: str = ""
    device: Optional[DeviceIdentity] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "route", parse_route(self.route))
        if type(self.present) is not bool:
            raise ValueError("present must be a bool: the route either was found or was not")
        object.__setattr__(self, "how", str(self.how).strip())
        object.__setattr__(self, "implementation", str(self.implementation).strip())
        object.__setattr__(self, "version", str(self.version).strip())
        object.__setattr__(self, "observed_at", str(self.observed_at).strip())
        if self.present:
            if not self.how:
                raise ValueError("a present route must say how it was detected (how)")
            if not self.observed_at:
                raise ValueError("a present route must carry observed_at")
        if self.device is not None and not isinstance(self.device, DeviceIdentity):
            raise ValueError("observation device must be a DeviceIdentity")

    def statement(self) -> str:
        identity = " ".join(part for part in (self.implementation, self.version) if part)
        if self.present:
            return f"{self.route.value} route present ({identity or 'unnamed'}) via {self.how}"
        return f"{self.route.value} route not present (checked via {self.how or 'no method stated'})"


@dataclass(frozen=True)
class RouteMeasurement:
    """One dimension of one route, measured, with a verdict someone signed."""

    dimension: str
    outcome: PassportState
    measurement: Measurement

    def __post_init__(self) -> None:
        if self.dimension not in LIMIT_DIMENSIONS:
            raise ValueError(f"dimension must be one of {LIMIT_DIMENSIONS}, got {self.dimension!r}")
        state = parse_passport_state(self.outcome)
        if state is PassportState.NOT_CHECKED:
            raise ValueError(
                "a RouteMeasurement cannot record NOT_CHECKED — that is the absence of "
                "this record, which assess_compatibility reports by itself"
            )
        if state is PassportState.PARTIAL and not self.measurement.unmet:
            raise ValueError("PARTIAL must name the requirement left unmet")
        object.__setattr__(self, "outcome", state)


def missing_dimensions(measurements: Sequence[RouteMeasurement]) -> tuple[str, ...]:
    """Dimensions with no measurement record at all, in declared order."""
    recorded = {item.dimension for item in measurements}
    return tuple(dimension for dimension in LIMIT_DIMENSIONS if dimension not in recorded)


def _worst(outcomes: Sequence[PassportState]) -> PassportState:
    """FAIL outranks PARTIAL outranks PASS.  Never called on an empty sequence."""
    if PassportState.FAIL in outcomes:
        return PassportState.FAIL
    if PassportState.PARTIAL in outcomes:
        return PassportState.PARTIAL
    return PassportState.PASS


def _decisive(
    measurements: Sequence[RouteMeasurement], state: PassportState
) -> RouteMeasurement:
    for item in measurements:
        if item.outcome is state:
            return item
    return measurements[0]


def _scope_label(route: Route, measurements: Sequence[RouteMeasurement]) -> str:
    """The measured scope of a passport: the widest thing the evidence actually covers."""
    for item in measurements:
        if item.measurement.notes:
            return item.measurement.notes
    return f"{route.value} route"


def _check_route_invariants(route: Route, items: Sequence[RouteMeasurement]) -> None:
    """Per-route rules that no measurement can argue past."""
    for item in items:
        if (
            route is Route.REMOTE
            and item.dimension == "offline"
            and item.outcome is PassportState.PASS
        ):
            raise ValueError(
                "the remote route cannot record an offline PASS: without connectivity "
                "the route does not exist"
            )
        if (
            route is Route.WEB
            and item.dimension == "device_access"
            and item.outcome is PassportState.PASS
        ):
            raise ValueError(
                "the web route cannot record a device_access PASS for local peripherals: "
                "the browser's own device APIs are the whole of it"
            )
        if item.measurement.device is not None and not item.measurement.device.present:
            raise ValueError(
                f"the {route.value} {item.dimension} measurement names an absent device "
                f"({item.measurement.device.device_id})"
            )


def assess_compatibility(
    route: object,
    observation: Optional[RouteObservation] = None,
    measurements: Sequence[RouteMeasurement] = (),
) -> Passport:
    """One route's passport.

    ``NOT_CHECKED`` whenever any of the five dimensions has no measurement — *including*
    when the route is installed and obviously present.  The reason string names each
    missing dimension so the gap is visible rather than implied.
    """
    parsed = parse_route(route)
    limits = ROUTE_CATALOG[parsed]
    declared = limits.as_dimension_statements()
    items = tuple(measurements)
    if observation is not None and parse_route(observation.route) is not parsed:
        raise ValueError("observation route does not match the route being assessed")
    _check_route_invariants(parsed, items)
    requires_device = ROUTE_REQUIRES_DEVICE[parsed]
    subject = f"{parsed.value}:{_scope_label(parsed, items)}"
    gap = missing_dimensions(items)
    if gap:
        missing = [f"{dimension} on the {parsed.value} route" for dimension in gap]
        reason = observation.statement() if observation is not None else ""
        if observation is not None and observation.present:
            reason += "; availability is not support"
        return not_checked_passport(
            subject,
            subject_kind="compatibility_route",
            missing=missing,
            device=None if observation is None else observation.device,
            requires_device=requires_device,
            reason=reason,
            limits=declared,
        )
    state = _worst([item.outcome for item in items])
    decisive = _decisive(items, state)
    device = decisive.measurement.device
    if requires_device and device is None:
        return not_checked_passport(
            subject,
            subject_kind="compatibility_route",
            missing=(f"the device the {parsed.value} route was measured on",),
            requires_device=True,
            limits=declared,
        )
    reason = ""
    if state is not PassportState.PASS:
        reason = (
            decisive.measurement.unmet[0]
            if decisive.measurement.unmet
            else decisive.measurement.notes
        )
    return Passport(
        subject=subject,
        state=state,
        subject_kind="compatibility_route",
        requires_device=requires_device,
        measurement=decisive.measurement,
        device=device,
        reason=reason,
        limits=declared,
    )


def build_compatibility_matrix(
    observations: Sequence[RouteObservation] = (),
    measurements: Optional[Mapping[object, Sequence[RouteMeasurement]]] = None,
) -> tuple[Passport, ...]:
    """One passport per declared route, in declared order (release gate 12 support matrix).

    Called with no arguments it returns six ``NOT_CHECKED`` passports — the truthful
    state of this repository today, since no route has been measured here.
    """
    measured: dict[Route, tuple[RouteMeasurement, ...]] = {}
    for key, value in dict(measurements or {}).items():
        measured[parse_route(key)] = tuple(value)
    by_route: dict[Route, RouteObservation] = {}
    for observation in observations:
        parsed = parse_route(observation.route)
        if parsed in by_route:
            raise ValueError(f"two observations for the {parsed.value} route")
        by_route[parsed] = observation
    return tuple(
        assess_compatibility(route, by_route.get(route), measured.get(route, ()))
        for route in ROUTE_ORDER
    )


class ClaimRefused(ValueError):
    """A support claim the records do not support."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _scan_banned(text: str) -> str:
    lowered = text.lower()
    for phrase in BANNED_CLAIM_PHRASES:
        if phrase in lowered:
            return phrase
    return ""


def compatibility_claim(passport: Passport, scope: str) -> str:
    """The operator-facing sentence a route passport is allowed to generate.

    Refused unless the passport is ``PASS`` and ``scope`` names a concrete measured
    thing, and refused whenever the copy drifts into a universal claim.  A
    ``NOT_CHECKED`` route has no claim available at all.
    """
    route_value = passport.subject.split(":", 1)[0]
    route = parse_route(route_value)
    if not isinstance(scope, str) or not scope.strip():
        raise ClaimRefused("HZ_CLAIM_SCOPE_MISSING", "a claim must name what was measured")
    banned = _scan_banned(scope) or _scan_banned(passport.subject)
    if banned:
        raise ClaimRefused(
            "HZ_CLAIM_UNIVERSAL",
            f"'{banned}' is a universal claim; {ROUTE_UNIVERSAL_CLAIMS[route]}",
        )
    if not passport.passes:
        raise ClaimRefused(
            "HZ_CLAIM_NOT_PASSED",
            f"the {route.value} route records {passport.state.value}, which supports no "
            "claim; measured scope: "
            + (passport.blocker or "not recorded"),
        )
    limits = "; ".join(passport.limits) if passport.limits else route_limits(route).as_dimension_statements()
    return (
        f"{scope}: supported via the {route.value} route, within these limits — {limits}"
    )
