"""OS platform substrate probe (HZ-045, HZ-050).

ARCHITECTURE.md §12 names ``li/integrations/linux/`` as the location for "Desktop,
service and package capabilities", so this package is the prescribed place, not a
parallel implementation.  ARCHITECTURE's "Components and ownership" table gives OS
adapters the ownership of "Platform-native devices, windows, files, permissions and
installation" and forbids them from "Copying a live OS tree into the project".

Design rules enforced here (each has a test in
``tests/hz/test_linux_adapters.py``):

1. The probe is **injected**, exactly like ``li/voice/devices.py`` injects
   ``Enumerator`` and ``li/capabilities/broker.py`` injects ``DisplayEnumerator``.
   Every fact is read through a :class:`SystemView`, so a test can present "no
   ``/proc``, no systemd, no ``$DISPLAY``" on any host and the result must be an
   explicit :class:`PlatformInfo`, never an exception.
2. **Fail closed.**  An OS that is neither Linux nor Windows is reported as
   :data:`OS_UNKNOWN` with ``availability=UNAVAILABLE``.  :class:`PlatformInfo`
   refuses construction with a friendly state for an unknown OS, so no call site
   can reintroduce a default.  An unread fact becomes the sentinel ``"unknown"``,
   never a plausible value.
3. **No host authority leak.**  This module never reads the registry (no
   ``winreg``), never shells out, and never assumes a drive letter.  Windows facts
   come from environment variables and file identity only.
4. **WSL is not silently native.**  :attr:`PlatformInfo.wsl` is recorded from the
   kernel string and ``WSL_DISTRO_NAME`` and is informational only: it never makes a
   root native, and ``li.integrations.linux.suites`` refuses to certify a
   native-Linux claim from a WSL host mount.

Ported surfaces: the fact-supplying role of ``li/power.py`` (``host()``,
``_gpu_once()``, ``gpu()``, which hardcode ``/mnt/c/Windows/System32/cmd.exe``)
becomes :class:`SystemView`; ``li/smart_router.py``'s ``runtime`` fact *input*
becomes :class:`RoutingFactSource`.
"""
from __future__ import annotations

import os
import platform as _stdlib_platform
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from li.hz.availability import OWNER_PLATFORM, AvailabilityState, CapabilityFault

# --------------------------------------------------------------------------- #
# Explicit vocabularies.  "unknown" is a value, never a guess.                 #
# --------------------------------------------------------------------------- #

OS_LINUX = "linux"
OS_WINDOWS = "windows"
OS_UNKNOWN = "unknown"
KNOWN_OPERATING_SYSTEMS: frozenset[str] = frozenset({OS_LINUX, OS_WINDOWS})

INIT_SYSTEMD = "systemd"
INIT_OPENRC = "openrc"
INIT_RUNIT = "runit"
INIT_S6 = "s6"
INIT_BUSYBOX = "busybox-init"
INIT_WINDOWS = "windows-service-control"
INIT_NONE = "none"
INIT_OTHER = "other"
INIT_UNKNOWN = "unknown"
INIT_KINDS: frozenset[str] = frozenset(
    {
        INIT_SYSTEMD,
        INIT_OPENRC,
        INIT_RUNIT,
        INIT_S6,
        INIT_BUSYBOX,
        INIT_WINDOWS,
        INIT_NONE,
        INIT_OTHER,
        INIT_UNKNOWN,
    }
)

SESSION_WAYLAND = "wayland"
SESSION_X11 = "x11"
SESSION_TTY = "tty"
SESSION_NONE = "none"
SESSION_WINDOWS_DESKTOP = "windows_desktop"
SESSION_UNKNOWN = "unknown"
#: Session types in which a graphical compositor is actually reachable.
GRAPHICAL_SESSIONS: frozenset[str] = frozenset({SESSION_WAYLAND, SESSION_X11, SESSION_WINDOWS_DESKTOP})
NON_GRAPHICAL_SESSIONS: frozenset[str] = frozenset({SESSION_TTY, SESSION_NONE})

AUDIO_PIPEWIRE = "pipewire"
AUDIO_PULSEAUDIO = "pulseaudio"
AUDIO_ALSA = "alsa"
AUDIO_WASAPI = "wasapi"
AUDIO_NONE = "none"
AUDIO_UNKNOWN = "unknown"
AUDIO_BACKENDS: frozenset[str] = frozenset(
    {
        AUDIO_PIPEWIRE,
        AUDIO_PULSEAUDIO,
        AUDIO_ALSA,
        AUDIO_WASAPI,
        AUDIO_NONE,
        AUDIO_UNKNOWN,
    }
)

#: Fault codes owned by this module.  Automation consumes these, never prose.
PLATFORM_UNSUPPORTED_CODE = "PLATFORM_UNSUPPORTED"
PLATFORM_FACTS_INCOMPLETE_CODE = "PLATFORM_FACTS_INCOMPLETE"
ROUTING_HARDWARE_NOT_CHECKED_CODE = "ROUTING_HARDWARE_NOT_CHECKED"
DEFAULT_PLATFORM_NEXT_ACTION = "platform.provide_supported_substrate"


# --------------------------------------------------------------------------- #
# Injected system view                                                         #
# --------------------------------------------------------------------------- #


@runtime_checkable
class SystemView(Protocol):
    """The only channel an adapter may use to learn about the running system.

    Every method is total: it returns a sentinel instead of raising, because a
    missing ``/proc`` or a denied ``listdir`` is a *fact* to report, not an error
    to propagate.
    """

    def os_name(self) -> str: ...

    def system(self) -> str: ...

    def release(self) -> str: ...

    def env(self, key: str) -> str | None: ...

    def exists(self, path: str) -> bool: ...

    def read_text(self, path: str) -> str | None: ...

    def list_dir(self, path: str) -> Sequence[str]: ...

    def which(self, name: str) -> str | None: ...


@dataclass(frozen=True)
class RealSystemView:
    """Stdlib :class:`SystemView` over the live machine.  Read-only; no subprocess.

    ``root`` re-prefixes every filesystem path, which is how a test points the whole
    probe at ``tmp_path`` instead of the real ``/`` — the same injectable-root idea
    already used by ``li/file_operations.py``'s
    ``windows_desktop_from_wsl(*, users_root=None)``.
    """

    root: str = ""

    def os_name(self) -> str:
        return os.name

    def system(self) -> str:
        try:
            return _stdlib_platform.system()
        except Exception:  # noqa: BLE001 - a probe that cannot name the OS says so
            return "unknown"

    def release(self) -> str:
        try:
            return _stdlib_platform.release()
        except Exception:  # noqa: BLE001
            return "unknown"

    def env(self, key: str) -> str | None:
        value = os.environ.get(key)
        if value is None:
            return None
        value = value.strip()
        return value or None

    def _scoped(self, path: str) -> str:
        if not self.root:
            return path
        return os.path.join(self.root, path.lstrip("/\\").replace("\\", "/"))

    def exists(self, path: str) -> bool:
        try:
            return os.path.exists(self._scoped(path))
        except Exception:  # noqa: BLE001
            return False

    def read_text(self, path: str) -> str | None:
        try:
            with open(self._scoped(path), "r", encoding="utf-8", errors="replace") as handle:
                return handle.read()
        except Exception:  # noqa: BLE001 - absent, unreadable and denied are one answer
            return None

    def list_dir(self, path: str) -> Sequence[str]:
        try:
            return tuple(sorted(os.listdir(self._scoped(path))))
        except Exception:  # noqa: BLE001
            return ()

    def which(self, name: str) -> str | None:
        try:
            return shutil.which(name)
        except Exception:  # noqa: BLE001
            return None


@dataclass(frozen=True)
class FakeSystemView:
    """A deterministic :class:`SystemView` double, used by the suite and by callers."""

    name: str = OS_UNKNOWN
    sysname: str = "unknown"
    kernel_release: str = "unknown"
    environment: Mapping[str, str] = field(default_factory=dict)
    files: Mapping[str, str] = field(default_factory=dict)
    directories: Mapping[str, Sequence[str]] = field(default_factory=dict)
    execs: Mapping[str, str] = field(default_factory=dict)

    def os_name(self) -> str:
        return self.name

    def system(self) -> str:
        return self.sysname

    def release(self) -> str:
        return self.kernel_release

    def env(self, key: str) -> str | None:
        value = dict(self.environment).get(key)
        if value is None:
            return None
        return value.strip() or None

    def exists(self, path: str) -> bool:
        return path in dict(self.files) or path in dict(self.directories)

    def read_text(self, path: str) -> str | None:
        return dict(self.files).get(path)

    def list_dir(self, path: str) -> Sequence[str]:
        return tuple(dict(self.directories).get(path, ()))

    def which(self, name: str) -> str | None:
        return dict(self.execs).get(name)


# --------------------------------------------------------------------------- #
# PlatformInfo                                                                 #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PlatformInfo:
    """One observation of the OS substrate.

    ``os``, ``kernel``, ``init``, ``session_type``, ``audio_backend`` and
    ``has_display`` are the six required facts; ``availability`` is required too so
    a caller never gets a free pass to ``AVAILABLE``.
    """

    os: str
    kernel: str
    init: str
    session_type: str
    audio_backend: str
    has_display: bool
    availability: AvailabilityState
    wsl: bool = False
    evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field_name in ("os", "kernel", "init", "session_type", "audio_backend"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required and must be a non-empty string")
        if not isinstance(self.availability, AvailabilityState):
            raise ValueError("availability must be an AvailabilityState")
        if type(self.has_display) is not bool:
            raise ValueError("has_display must be a bool")
        if type(self.wsl) is not bool:
            raise ValueError("wsl must be a bool")
        if self.init not in INIT_KINDS:
            raise ValueError(f"init must be one of {sorted(INIT_KINDS)}")
        if self.audio_backend not in AUDIO_BACKENDS:
            raise ValueError(f"audio_backend must be one of {sorted(AUDIO_BACKENDS)}")
        if not isinstance(self.evidence, tuple) or any(
            not isinstance(item, str) or not item.strip() for item in self.evidence
        ):
            raise ValueError("evidence must be a tuple of non-empty strings")
        # Fail closed, structurally: an unknown OS may never carry a friendly state.
        if self.os not in KNOWN_OPERATING_SYSTEMS:
            if self.availability is not AvailabilityState.UNAVAILABLE:
                raise ValueError(
                    f"an unknown os may only be reported UNAVAILABLE, not {self.availability.value}"
                )
        elif self.availability is AvailabilityState.NOT_CHECKED:
            # The mirror control: a known OS is a *checked* OS.
            raise ValueError("a known os is always checked; use AVAILABLE, DEGRADED or UNAVAILABLE")
        # has_display and session_type may never disagree.
        if self.has_display != (self.session_type in GRAPHICAL_SESSIONS):
            raise ValueError("has_display must agree with session_type")

    @property
    def known(self) -> bool:
        return self.os in KNOWN_OPERATING_SYSTEMS

    @property
    def native_kernel(self) -> bool:
        """A Linux kernel that does not report a Microsoft WSL build.

        Informational only: native *roots* are decided by ``paths.classify_root``,
        never by this property.
        """
        return self.os == OS_LINUX and not self.wsl

    @property
    def text_only_capable(self) -> bool:
        """Text-only work may proceed on any known substrate, even headless."""
        return self.availability in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "os": self.os,
            "kernel": self.kernel,
            "init": self.init,
            "session_type": self.session_type,
            "audio_backend": self.audio_backend,
            "has_display": self.has_display,
            "availability": self.availability.value,
            "wsl": self.wsl,
            "evidence": list(self.evidence),
        }


def platform_fault(
    info: PlatformInfo,
    *,
    capability: str = "linux.platform",
    next_action: str = DEFAULT_PLATFORM_NEXT_ACTION,
) -> CapabilityFault:
    """The structured refusal for a substrate that cannot host the capability."""
    if info.availability is AvailabilityState.UNAVAILABLE:
        return CapabilityFault(
            state=AvailabilityState.UNAVAILABLE,
            capability=capability,
            code=PLATFORM_UNSUPPORTED_CODE,
            reason=f"os {info.os!r} is not a qualified Herizon substrate",
            owner=OWNER_PLATFORM,
            next_action=next_action,
            message="This action is not available on this operating system.",
            evidence_refs=tuple("platform/" + item for item in info.evidence) or ("platform/os",),
        )
    if info.availability is AvailabilityState.DEGRADED:
        return CapabilityFault(
            state=AvailabilityState.DEGRADED,
            capability=capability,
            code=PLATFORM_FACTS_INCOMPLETE_CODE,
            reason=f"platform facts incomplete: init={info.init} session={info.session_type}",
            owner=OWNER_PLATFORM,
            next_action=next_action,
            message="Some system information is missing, so this action was not run.",
            evidence_refs=tuple("platform/" + item for item in info.evidence) or ("platform/os",),
        )
    raise ValueError("an AVAILABLE platform has no platform fault to report")


# --------------------------------------------------------------------------- #
# Probes                                                                       #
# --------------------------------------------------------------------------- #


@runtime_checkable
class PlatformProbe(Protocol):
    """Injected like ``li/voice``'s ``Enumerator``: never raises, always answers."""

    name: str

    def detect(self) -> PlatformInfo: ...


def _clean(value: str | None) -> str:
    if value is None:
        return ""
    return value.strip()


def _evidence_tuple(items: Sequence[str]) -> tuple[str, ...]:
    return tuple(item for item in items if item)


def is_wsl_build(system: SystemView, kernel: str) -> bool:
    """True when the kernel or environment reports a Microsoft WSL build."""
    if _clean(system.env("WSL_DISTRO_NAME")) or _clean(system.env("WSL_INTEROP")):
        return True
    version = system.read_text("/proc/version") or ""
    haystack = f"{kernel} {version}".lower()
    return "microsoft" in haystack or "wsl1" in haystack or "-wsl" in haystack


class PosixPlatformProbe:
    """Linux probe built only on ``/proc``, ``/run``, ``/dev`` and the environment."""

    name = "posix"

    def __init__(self, system: SystemView | None = None) -> None:
        self._system: SystemView = system if system is not None else RealSystemView()

    @property
    def system(self) -> SystemView:
        return self._system

    def detect(self) -> PlatformInfo:
        system = self._system
        sysname = (_clean(system.system()) or "unknown").lower()
        kernel = _clean(system.release()) or "unknown"
        evidence = ["os=" + (OS_LINUX if sysname == "linux" else f"unqualified:{sysname}")]

        if sysname != "linux":
            # Fail closed: no fact about an OS this lane cannot name is worth a default.
            return PlatformInfo(
                os=OS_UNKNOWN,
                kernel=kernel,
                init=INIT_UNKNOWN,
                session_type=SESSION_UNKNOWN,
                audio_backend=AUDIO_UNKNOWN,
                has_display=False,
                availability=AvailabilityState.UNAVAILABLE,
                evidence=_evidence_tuple(evidence),
            )

        init, init_evidence = self._detect_init(system)
        evidence.append(init_evidence)
        session_type, session_evidence = self._detect_session(system)
        evidence.append(session_evidence)
        audio, audio_evidence = self._detect_audio(system)
        evidence.append(audio_evidence)
        wsl = is_wsl_build(system, kernel)
        if wsl:
            evidence.append("wsl=yes")

        facts_incomplete = INIT_UNKNOWN in (init,) or session_type == SESSION_UNKNOWN
        if audio == AUDIO_UNKNOWN:
            facts_incomplete = True
        if facts_incomplete:
            availability = AvailabilityState.DEGRADED
        elif session_type in NON_GRAPHICAL_SESSIONS:
            # Headless is an explicitly-known degraded state: text-only still runs.
            availability = AvailabilityState.DEGRADED
        else:
            availability = AvailabilityState.AVAILABLE

        return PlatformInfo(
            os=OS_LINUX,
            kernel=kernel,
            init=init,
            session_type=session_type,
            audio_backend=audio,
            has_display=session_type in GRAPHICAL_SESSIONS,
            availability=availability,
            wsl=wsl,
            evidence=_evidence_tuple(evidence),
        )

    @staticmethod
    def _detect_init(system: SystemView) -> tuple[str, str]:
        comm = _clean(system.read_text("/proc/1/comm"))
        if comm:
            return _map_init(comm), "init=" + comm
        if system.exists("/run/systemd/system"):
            return INIT_SYSTEMD, "init=systemd-dir"
        if system.exists("/run/openrc/softlevel"):
            return INIT_OPENRC, "init=openrc-dir"
        if system.exists("/proc/1"):
            # /proc is there but PID 1's name is unreadable: that is "unknown", not "none".
            return INIT_UNKNOWN, "init=unreadable"
        return INIT_UNKNOWN, "init=unobservable"

    @staticmethod
    def _detect_session(system: SystemView) -> tuple[str, str]:
        wayland = _clean(system.env("WAYLAND_DISPLAY"))
        display = _clean(system.env("DISPLAY"))
        declared = (_clean(system.env("XDG_SESSION_TYPE")) or "").lower()
        if wayland:
            return SESSION_WAYLAND, "session=wayland-env"
        if display:
            return SESSION_X11, "session=x11-env"
        if declared in (SESSION_WAYLAND, SESSION_X11):
            # A declared graphical session with no reachable display is not one.
            return SESSION_UNKNOWN, "session=" + declared + "-declared-without-display"
        if declared == SESSION_TTY:
            return SESSION_TTY, "session=tty-env"
        if system.exists("/dev/tty"):
            return SESSION_TTY, "session=tty-device"
        return SESSION_NONE, "session=none"

    @staticmethod
    def _detect_audio(system: SystemView) -> tuple[str, str]:
        runtime = _clean(system.env("XDG_RUNTIME_DIR"))
        if runtime and system.exists(runtime + "/pipewire-0"):
            return AUDIO_PIPEWIRE, "audio=pipewire-socket"
        if runtime and system.exists(runtime + "/pulse/native"):
            return AUDIO_PULSEAUDIO, "audio=pulse-socket"
        if system.exists("/run/pulse/native"):
            return AUDIO_PULSEAUDIO, "audio=pulse-system-socket"
        nodes = tuple(str(name) for name in system.list_dir("/dev/snd"))
        if any(name.startswith("pcmC") for name in nodes):
            return AUDIO_ALSA, "audio=alsa-pcm"
        if system.exists("/dev/snd"):
            return AUDIO_NONE, "audio=alsa-dir-empty"
        if system.exists("/proc/asound"):
            return AUDIO_UNKNOWN, "audio=asound-unreadable"
        return AUDIO_NONE, "audio=no-sound-subsystem"


class WindowsPlatformProbe:
    """Windows probe using environment variables and file identity only.

    Deliberately never imports ``winreg`` and never parses a ``%APPDATA%`` value:
    ARCHITECTURE §13 forbids a registry or drive-letter assumption leaking out of a
    platform adapter into shared code, so this class is the only place a Windows
    fact is read and it reads as few as possible.
    """

    name = "windows"

    def __init__(self, system: SystemView | None = None) -> None:
        self._system: SystemView = system if system is not None else RealSystemView()

    @property
    def system(self) -> SystemView:
        return self._system

    def detect(self) -> PlatformInfo:
        system = self._system
        sysname = (_clean(system.system()) or "unknown").lower()
        kernel = _clean(system.release()) or "unknown"
        if sysname not in ("windows", "nt"):
            return PlatformInfo(
                os=OS_UNKNOWN,
                kernel=kernel,
                init=INIT_UNKNOWN,
                session_type=SESSION_UNKNOWN,
                audio_backend=AUDIO_UNKNOWN,
                has_display=False,
                availability=AvailabilityState.UNAVAILABLE,
                evidence=("os=unqualified:" + sysname,),
            )
        evidence = ["os=windows"]
        system_root = _clean(system.env("SystemRoot"))
        if system_root and system.exists(_join(system_root, "System32", "wdmaud.drv")):
            audio = AUDIO_WASAPI
            evidence.append("audio=wasapi-driver-file")
        elif system_root:
            audio = AUDIO_UNKNOWN
            evidence.append("audio=driver-unreadable")
        else:
            audio = AUDIO_UNKNOWN
            evidence.append("audio=no-systemroot-env")
        if system_root:
            init = INIT_WINDOWS
            evidence.append("init=service-control-manager")
        else:
            init = INIT_UNKNOWN
            evidence.append("init=unobservable")
        session_name = (_clean(system.env("SESSIONNAME")) or "").lower()
        if session_name == "console":
            session_type = SESSION_WINDOWS_DESKTOP
            evidence.append("session=console")
        elif session_name.startswith("rdp"):
            session_type = SESSION_WINDOWS_DESKTOP
            evidence.append("session=rdp")
        elif session_name == "services":
            session_type = SESSION_NONE
            evidence.append("session=services-non-interactive")
        else:
            session_type = SESSION_UNKNOWN
            evidence.append("session=unnamed")
        incomplete = session_type == SESSION_UNKNOWN or audio == AUDIO_UNKNOWN
        availability = AvailabilityState.DEGRADED if incomplete else AvailabilityState.AVAILABLE
        return PlatformInfo(
            os=OS_WINDOWS,
            kernel=kernel,
            init=init,
            session_type=session_type,
            audio_backend=audio,
            has_display=session_type in GRAPHICAL_SESSIONS,
            availability=availability,
            wsl=False,
            evidence=_evidence_tuple(evidence),
        )


class UnknownPlatformProbe:
    """The fail-closed answer for an OS name this lane has never qualified."""

    name = "unknown"

    def __init__(self, system: SystemView | None = None) -> None:
        self._system: SystemView = system if system is not None else RealSystemView()

    @property
    def system(self) -> SystemView:
        return self._system

    def detect(self) -> PlatformInfo:
        system = self._system
        observed = _clean(system.os_name()) or "unset"
        return PlatformInfo(
            os=OS_UNKNOWN,
            kernel=_clean(system.release()) or "unknown",
            init=INIT_UNKNOWN,
            session_type=SESSION_UNKNOWN,
            audio_backend=AUDIO_UNKNOWN,
            has_display=False,
            availability=AvailabilityState.UNAVAILABLE,
            evidence=("osname=" + observed,),
        )


def _map_init(comm: str) -> str:
    lowered = comm.lower()
    if lowered == "systemd":
        return INIT_SYSTEMD
    if lowered in ("openrc-init", "openrc"):
        return INIT_OPENRC
    if lowered in ("runit", "runit-init"):
        return INIT_RUNIT
    if lowered.startswith("s6-"):
        return INIT_S6
    if lowered in ("busybox", "init"):
        return INIT_BUSYBOX
    return INIT_OTHER


def _join(*parts: str) -> str:
    """Join path fragments in one forward-slash grammar.

    Windows environment values arrive backslash-spelled (``C:\\Windows``), so each
    part is re-grammared before joining; otherwise a probe would build
    ``C:\\Windows/System32/...`` and match nothing on either host.
    """
    cleaned = [
        str(part).strip().replace("\\", "/").strip("/") for part in parts if str(part).strip("/\\ ")
    ]
    return "/".join(cleaned)


def probe_for(os_name: str, system: SystemView | None = None) -> PlatformProbe:
    """Select a probe from ``os.name``; an unrecognised value is never defaulted."""
    key = (os_name or "").strip().lower()
    if key == "posix":
        return PosixPlatformProbe(system)
    if key == "nt":
        return WindowsPlatformProbe(system)
    return UnknownPlatformProbe(system)


def detect_platform(
    system: SystemView | None = None, *, os_name: str | None = None
) -> PlatformInfo:
    """One-shot, total detection.  This call cannot raise for a weird machine."""
    view: SystemView = system if system is not None else RealSystemView()
    selected = (os_name if os_name is not None else view.os_name()) or ""
    try:
        return probe_for(selected, view).detect()
    except Exception:  # noqa: BLE001 - a probe that throws is worse than one that abstains
        return PlatformInfo(
            os=OS_UNKNOWN,
            kernel="unknown",
            init=INIT_UNKNOWN,
            session_type=SESSION_UNKNOWN,
            audio_backend=AUDIO_UNKNOWN,
            has_display=False,
            availability=AvailabilityState.UNAVAILABLE,
            evidence=("probe=raised-abstained",),
        )


# --------------------------------------------------------------------------- #
# Model-routing port (``li/smart_router.py`` fact input)                       #
# --------------------------------------------------------------------------- #

#: Facts ``RuntimeRouteFacts`` wants.  This lane measures them or says nothing.
UNMEASURED_ROUTE_FACTS: tuple[str, ...] = (
    "available",
    "resident",
    "installed",
    "free_vram_mib",
    "required_vram_mib",
    "cold_load_seconds",
    "generation_seconds",
    "context_tokens",
)
NOT_OBSERVED_SOURCE = "not_observed"


@dataclass(frozen=True)
class RoutingFactSource:
    """Turns platform facts into ``smart_router`` ``RuntimeRouteFacts`` inputs.

    ``li/smart_router.py`` already takes a caller-supplied ``runtime`` mapping and
    documents that "Residency is an observed state, not an estimate".  This port
    keeps that promise on Linux: an unmeasured fact is emitted as ``None`` with a
    ``not_observed`` source label so the router's own admission logic rejects the
    route, instead of this adapter inventing a VRAM number.
    """

    info: PlatformInfo
    observed: Mapping[str, Mapping[str, object]] = field(default_factory=dict)

    def runtime_facts(self, *routes: str) -> dict[str, dict[str, object]]:
        supplied = {str(key): dict(value or {}) for key, value in dict(self.observed).items()}
        table: dict[str, dict[str, object]] = {}
        for route in routes:
            measured = dict(supplied.get(route) or {})
            row: dict[str, object] = {}
            for fact in UNMEASURED_ROUTE_FACTS:
                row[fact] = measured.get(fact)  # missing => None, never 0/False
            row["health"] = measured.get("health")
            declared = measured.get("sources")
            declared_map = dict(declared) if isinstance(declared, Mapping) else {}
            row["sources"] = {
                fact: (str(declared_map[fact]) if fact in measured and measured[fact] is not None
                       and fact in declared_map else NOT_OBSERVED_SOURCE)
                for fact in UNMEASURED_ROUTE_FACTS
            }
            table[route] = row
        return table

    def hardware_fault(self, *, capability: str = "model.route.select") -> CapabilityFault | None:
        """Refusal when nothing at all was measured; ``None`` once any fact exists."""
        for value in dict(self.observed).values():
            if any(item is not None for item in dict(value or {}).values()):
                return None
        return CapabilityFault(
            state=AvailabilityState.NOT_CHECKED,
            capability=capability,
            code=ROUTING_HARDWARE_NOT_CHECKED_CODE,
            reason="no route facts were measured on this substrate",
            owner=OWNER_PLATFORM,
            next_action="routing.measure_route_facts",
            message="No measured model information is available yet, so no route was chosen.",
            evidence_refs=("platform/os=" + self.info.os,),
        )


__all__ = [
    "AUDIO_ALSA",
    "AUDIO_BACKENDS",
    "AUDIO_NONE",
    "AUDIO_PIPEWIRE",
    "AUDIO_PULSEAUDIO",
    "AUDIO_UNKNOWN",
    "AUDIO_WASAPI",
    "DEFAULT_PLATFORM_NEXT_ACTION",
    "FakeSystemView",
    "GRAPHICAL_SESSIONS",
    "INIT_BUSYBOX",
    "INIT_KINDS",
    "INIT_NONE",
    "INIT_OPENRC",
    "INIT_OTHER",
    "INIT_RUNIT",
    "INIT_S6",
    "INIT_SYSTEMD",
    "INIT_UNKNOWN",
    "INIT_WINDOWS",
    "KNOWN_OPERATING_SYSTEMS",
    "NON_GRAPHICAL_SESSIONS",
    "OS_LINUX",
    "OS_UNKNOWN",
    "OS_WINDOWS",
    "PLATFORM_FACTS_INCOMPLETE_CODE",
    "PLATFORM_UNSUPPORTED_CODE",
    "PlatformInfo",
    "PlatformProbe",
    "PosixPlatformProbe",
    "RealSystemView",
    "ROUTING_HARDWARE_NOT_CHECKED_CODE",
    "RoutingFactSource",
    "SESSION_NONE",
    "SESSION_TTY",
    "SESSION_WAYLAND",
    "SESSION_WINDOWS_DESKTOP",
    "SESSION_X11",
    "SystemView",
    "UnknownPlatformProbe",
    "WindowsPlatformProbe",
    "detect_platform",
    "is_wsl_build",
    "platform_fault",
    "probe_for",
]
