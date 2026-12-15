"""Linux audio backend and the ``AUDIO_UNAVAILABLE`` degraded mode (HZ-050).

``docs/portfolio/LINUX_SPEC.md`` ("Boot, installation and updates") requires a VM
booted **without audio devices** to "Report AUDIO_UNAVAILABLE ... and offer supported
text-only task access; missing devices must not crash-loop system services".  This
module is that report.  ``display.py`` is its graphical twin.

The contract is *inherited*, not invented.  ``li/voice/devices.py`` already defines
the shape this lane must honour:

* ``Enumerator = Callable[[], Sequence[AudioDevice]]`` injected into
  ``enumerate_devices(*, enumerator=None)``;
* that function **fails closed** -- an error or an empty list becomes
  ``DeviceEnumerationError``, never a silent empty success;
* ``default_capture`` / ``default_render`` raise rather than returning ``None`` when
  the kind is absent.

:class:`LinuxAudioBackend` keeps both faces: the raising face for
``li/voice``/``li/voice/session.py`` callers that already handle
``DeviceEnumerationError``, and the non-raising :class:`FacetAvailability` face for
the HZ control plane, which must return a ``CapabilityFault`` rather than propagate.
The two are proven consistent by one test.

The real probe reads ``/proc/asound/pcm``, which -- unlike ``/proc/asound/cards`` --
does distinguish ``playback`` from ``capture`` endpoints.  A card list would have
forced a guess about which endpoints are microphones, so it is not used.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from li.hz.availability import AvailabilityState, CapabilityFault
from li.integrations.linux.devices import (
    FACET_AUDIO,
    FACET_MICROPHONE,
    FACET_SPEAKER,
    AvailabilityTable,
    FacetAvailability,
    facet_fault,
)
from li.integrations.linux.platform import SystemView, RealSystemView
from li.voice.devices import (
    AudioDevice,
    DeviceEnumerationError,
    DeviceKind,
    default_capture,
    default_render,
    enumerate_devices,
)

AUDIO_CAPABILITY = "linux.audio"
AUDIO_UNAVAILABLE_CODE = "AUDIO_UNAVAILABLE"
AUDIO_AMBIGUOUS_CODE = "AUDIO_NEEDS_SELECTION"
AUDIO_NEXT_ACTION = "audio.attach_capture_and_render_devices"
ASOUND_PCM_PATH = "/proc/asound/pcm"
ASOUND_CARDS_PATH = "/proc/asound/cards"

_ALSA_PCM_RE = re.compile(
    r"^\s*(?P<device>\d{2}-\d{2}):\s*(?P<name>[^:]+?)\s*:\s*(?P<roles>.*?)\s*$"
)
_PLAYBACK_RE = re.compile(r"\bplayback\s+(\d+)")
_CAPTURE_RE = re.compile(r"\bcapture\s+(\d+)")
_CARD_NAME_RE = re.compile(r"^\s*\d+\s+\[(?P<tag>[^\]]+)\]\s*:\s*(?P<detail>.*)$")


def _role_count(pattern: re.Pattern, roles: str) -> int:
    match = pattern.search(roles or "")
    if match is None:
        return 0
    try:
        return int(match.group(1))
    except ValueError:  # pragma: no cover - the regex only admits digits
        return 0


def alsa_pcm_devices(text: str | None) -> tuple[AudioDevice, ...]:
    """Parse ``/proc/asound/pcm`` into capture/render endpoints.

    The real file is ``<card>-<dev>: <id> : playback N[: capture M]``, so the two
    roles are searched for independently rather than assumed to appear in a fixed
    order.  Unknown or unparseable content yields ``()`` -- the caller then fails
    closed.  Nothing is invented from ``/proc/asound/cards`` when the PCM list is
    missing.
    """
    if not text:
        return ()
    devices: list[AudioDevice] = []
    saw_capture_default = False
    saw_render_default = False
    for raw in text.splitlines():
        match = _ALSA_PCM_RE.match(raw)
        if match is None:
            continue
        roles = match.group("roles")
        identity = "alsa:" + match.group("device")
        label = (match.group("name") or "").strip() or match.group("device")
        if _role_count(_CAPTURE_RE, roles) > 0:
            devices.append(
                AudioDevice(
                    device_id=identity + ":capture",
                    name=label,
                    kind=DeviceKind.CAPTURE,
                    is_default=not saw_capture_default,
                )
            )
            saw_capture_default = True
        if _role_count(_PLAYBACK_RE, roles) > 0:
            devices.append(
                AudioDevice(
                    device_id=identity + ":playback",
                    name=label,
                    kind=DeviceKind.RENDER,
                    is_default=not saw_render_default,
                )
            )
            saw_render_default = True
    return tuple(devices)


def alsa_card_names(text: str | None) -> tuple[str, ...]:
    """Card tags from ``/proc/asound/cards`` -- provenance copy, never a device list."""
    if not text:
        return ()
    tags: list[str] = []
    for raw in text.splitlines():
        match = _CARD_NAME_RE.match(raw.strip())
        if match is not None:
            tags.append(match.group("tag").strip())
    return tuple(tags)


@dataclass(frozen=True)
class LinuxAudioBackend:
    """Injected Linux audio backend.  Every entry point is total or fails closed.

    ``enumerator`` overrides the probe entirely (the ``li/voice`` contract); when it
    is absent the backend reads ``/proc/asound/pcm`` through the injected
    :class:`SystemView`, so no subprocess, no device ioctl and no ALSA binding is
    reached from this lane.
    """

    system: SystemView | None = None
    enumerator: Callable[[], Sequence[AudioDevice]] | None = None
    capability: str = AUDIO_CAPABILITY

    # -- plumbing ------------------------------------------------------------ #

    def __post_init__(self) -> None:
        if not isinstance(self.capability, str) or not self.capability.strip():
            raise ValueError("capability is required")

    @property
    def view(self) -> SystemView:
        return self.system if self.system is not None else RealSystemView()

    def probe_enumerator(self) -> Callable[[], Sequence[AudioDevice]]:
        if self.enumerator is not None:
            return self.enumerator
        return self._probe_alsa

    def _probe_alsa(self) -> Sequence[AudioDevice]:
        view = self.view
        pcm = alsa_pcm_devices(view.read_text(ASOUND_PCM_PATH))
        if pcm:
            return pcm
        cards = alsa_card_names(view.read_text(ASOUND_CARDS_PATH))
        if cards:
            # Cards exist but their roles are unknown: that is a failed probe, not a
            # device list.  Guessing "first card is a microphone" is exactly what
            # LINUX_SPEC forbids.
            raise DeviceEnumerationError(
                "ALSA reports cards "
                + ", ".join(cards)
                + " but no capture/render endpoints in "
                + ASOUND_PCM_PATH
            )
        raise DeviceEnumerationError("no ALSA capture or render endpoint was observed")

    # -- the raising face (li/voice contract) -------------------------------- #

    def endpoints(self) -> tuple[AudioDevice, ...]:
        """``li.voice.devices.enumerate_devices`` with this backend's enumerator."""
        return enumerate_devices(enumerator=self.probe_enumerator())

    def capture_device(self) -> AudioDevice:
        """The default microphone, or ``DeviceEnumerationError``.  Never ``None``."""
        return default_capture(self.endpoints())

    def render_device(self) -> AudioDevice:
        """The default speaker, or ``DeviceEnumerationError``.  Never ``None``."""
        return default_render(self.endpoints())

    # -- the non-raising face (HZ control plane) ----------------------------- #

    def facet(self, facet: str = FACET_AUDIO) -> FacetAvailability:
        return self.availability().observation(facet) or not_observed(facet, self.capability)

    def availability(self) -> AvailabilityTable:
        """One probe, three facets.  A refusal is computed, never accumulated."""
        try:
            devices = self.endpoints()
        except DeviceEnumerationError as exc:
            fault = self.unavailable_fault(reason=str(exc))
            return AvailabilityTable(
                (
                    FacetAvailability(FACET_AUDIO, AvailabilityState.UNAVAILABLE, fault),
                    FacetAvailability(FACET_MICROPHONE, AvailabilityState.UNAVAILABLE, fault),
                    FacetAvailability(FACET_SPEAKER, AvailabilityState.UNAVAILABLE, fault),
                )
            )
        captures = tuple(item for item in devices if item.kind is DeviceKind.CAPTURE)
        renders = tuple(item for item in devices if item.kind is DeviceKind.RENDER)
        audio_fault = None
        if not captures or not renders:
            audio_fault = self.unavailable_fault(
                reason="only "
                + ("capture" if not renders else "render")
                + " endpoints were observed",
                facet=FACET_AUDIO,
            )
        return AvailabilityTable(
            (
                FacetAvailability(
                    FACET_AUDIO,
                    AvailabilityState.AVAILABLE if audio_fault is None
                    else AvailabilityState.UNAVAILABLE,
                    audio_fault,
                    devices,
                ),
                _one_sided(captures, FACET_MICROPHONE, self.capability, devices),
                _one_sided(renders, FACET_SPEAKER, self.capability, devices),
            )
        )

    def unavailable_fault(
        self, *, reason: str, facet: str = FACET_MICROPHONE
    ) -> CapabilityFault:
        return facet_fault(
            facet,
            AvailabilityState.UNAVAILABLE,
            capability=self.capability,
            code=AUDIO_UNAVAILABLE_CODE,
            reason=reason,
            next_action=AUDIO_NEXT_ACTION,
            message=(
                "No audio device is available, so this action was not run. "
                "Text-only tasks still work."
            ),
            evidence_refs=("device/" + facet, "probe=proc-asound-pcm"),
        )

    def selection_fault(self, facet: str, candidates: Sequence[str]) -> CapabilityFault:
        return facet_fault(
            facet,
            AvailabilityState.NEEDS_SELECTION,
            capability=self.capability,
            code=AUDIO_AMBIGUOUS_CODE,
            reason=f"more than one {facet} endpoint is present",
            next_action="audio.select_device",
            message="Choose which audio device to use.",
            candidates=tuple(candidates),
        )

    def text_only_fault(self) -> CapabilityFault:
        """The copy a degraded session shows while still offering text work."""
        return self.unavailable_fault(
            reason="audio is unavailable on this substrate", facet=FACET_AUDIO
        )


def not_observed(facet: str, capability: str) -> FacetAvailability:
    return FacetAvailability(
        facet,
        AvailabilityState.NOT_CHECKED,
        facet_fault(
            facet,
            AvailabilityState.NOT_CHECKED,
            capability=capability,
            code="AUDIO_FACET_NOT_OBSERVED",
            reason=f"{facet} was not part of this probe",
            next_action="audio.observe_device",
            message="The audio state was not checked for this action.",
        ),
    )


def _one_sided(
    endpoints: Sequence[AudioDevice], facet: str, capability: str, all_devices: Sequence[AudioDevice]
) -> FacetAvailability:
    if endpoints:
        return FacetAvailability(facet, AvailabilityState.AVAILABLE, None, tuple(all_devices))
    return FacetAvailability(
        facet,
        AvailabilityState.UNAVAILABLE,
        facet_fault(
            facet,
            AvailabilityState.UNAVAILABLE,
            capability=capability,
            code=AUDIO_UNAVAILABLE_CODE,
            reason=f"no {facet} (microphone/speaker) endpoint was observed",
            next_action=AUDIO_NEXT_ACTION,
            message=(
                "This audio device is not available, so nothing was played or recorded."
            ),
            evidence_refs=("device/" + facet,),
        ),
    )


__all__ = [
    "ASOUND_CARDS_PATH",
    "ASOUND_PCM_PATH",
    "AUDIO_AMBIGUOUS_CODE",
    "AUDIO_CAPABILITY",
    "AUDIO_NEXT_ACTION",
    "AUDIO_UNAVAILABLE_CODE",
    "LinuxAudioBackend",
    "alsa_card_names",
    "alsa_pcm_devices",
]
