"""Linux voice backend behind the ``li/voice`` injection contract (HZ-045, HZ-050).

``li/voice/__init__.py`` already exports the contract this module honours, and
``li/voice/devices.py`` already states the rule in its own docstring: "Enumeration is
fail-closed."  ``enumerate_devices`` raises ``DeviceEnumerationError`` on an error or
an empty list, and ``default_capture`` / ``default_render`` raise rather than
returning ``None``.  A missing microphone therefore cannot become a silent no-op here
either -- it becomes a refusal with an owner and a next action.

Two faces, on purpose:

* :meth:`LinuxVoiceAdapter.session` raises ``DeviceEnumerationError`` /
  ``AsrNotReady`` / ``TtsNotReady`` for the push-to-talk callers in
  ``li/voice/session.py`` that already handle those types;
* :meth:`LinuxVoiceAdapter.probe` never raises and returns the
  ``li/hz/availability.CapabilityFault`` the control plane must render.

``docs/portfolio/LINUX_SPEC.md`` ("Voice, multilingual and accessibility") is explicit
that "The Linux app must independently qualify microphone/speaker routing, local
transcription, TTS, barge-in, wake behavior, subtitles and device reconnect.  Windows
speech acceptance does not transfer automatically."  Nothing in this module claims
any of that: the default ASR/TTS probes report ``NOT_CHECKED`` exactly as
``li/voice/asr.py`` and ``li/voice/tts.py`` do, and a ``NOT_CHECKED`` state can never
be marked retryable (enforced by ``CapabilityFault.__post_init__``).
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from li.hz.availability import OWNER_PLATFORM, AvailabilityState, CapabilityFault
from li.integrations.linux.audio import AUDIO_CAPABILITY, LinuxAudioBackend
from li.integrations.linux.devices import (
    FACET_MICROPHONE,
    FACET_SPEAKER,
    AvailabilityTable,
    FacetAvailability,
    CapabilitySourceBundle,
    facet_fault,
)
from li.integrations.linux.display import LinuxDisplayAdapter
from li.integrations.linux.platform import PlatformInfo
from li.voice.asr import AsrNotReady, AsrProbeResult, probe_asr
from li.voice.devices import (
    AudioDevice,
    DeviceEnumerationError,
    DeviceKind,
    default_capture,
    default_render,
    enumerate_devices,
)
from li.voice.session import VoiceSession
from li.voice.tts import TtsNotReady, TtsProbeResult, probe_tts

VOICE_CAPABILITY = "linux.voice"
SPEAK_LOCAL_CAPABILITY = "speak_local"
LISTEN_LOCAL_CAPABILITY = "listen_local"
VOICE_UNAVAILABLE_CODE = "AUDIO_UNAVAILABLE"
VOICE_ENGINE_NOT_CHECKED_CODE = "VOICE_ENGINE_NOT_CHECKED"
VOICE_NEXT_ACTION = "voice.attach_device"
ENGINE_NEXT_ACTION = "voice.install_local_engine"

#: ``li/voice``'s ``Enumerator`` alias is ``Callable[[], Sequence[AudioDevice]]``.
Enumerator = Callable[[], Sequence[AudioDevice]]
AsrProbe = Callable[[], AsrProbeResult]
TtsProbe = Callable[[], TtsProbeResult]


@dataclass(frozen=True)
class VoiceReadiness:
    """One non-raising probe result for the whole voice path."""

    microphone: FacetAvailability
    speaker: FacetAvailability
    asr: AsrProbeResult | None
    tts: TtsProbeResult | None
    faults: tuple[CapabilityFault, ...] = ()

    @property
    def can_capture(self) -> bool:
        return self.microphone.state is AvailabilityState.AVAILABLE

    @property
    def can_render(self) -> bool:
        return self.speaker.state is AvailabilityState.AVAILABLE

    @property
    def usable(self) -> bool:
        """Ready for a real utterance: both devices *and* both local engines OK."""
        return (
            self.can_capture
            and self.can_render
            and self.engine_states_ok
            and self.asr is not None
            and self.tts is not None
            and self.asr.status == "OK"
            and self.tts.status == "OK"
        )

    @property
    def engine_states_ok(self) -> bool:
        return self.asr is not None and self.tts is not None

    def state(self) -> AvailabilityState:
        if not (self.can_capture and self.can_render):
            return AvailabilityState.UNAVAILABLE
        if not self.engine_states_ok:
            return AvailabilityState.NOT_CHECKED
        if self.asr.status != "OK" or self.tts.status != "OK":
            return AvailabilityState.DEGRADED
        return AvailabilityState.AVAILABLE

    def to_public_dict(self) -> dict[str, object]:
        return {
            "state": self.state().value,
            "microphone": self.microphone.state.value,
            "speaker": self.speaker.state.value,
            "asr": None if self.asr is None else self.asr.status,
            "tts": None if self.tts is None else self.tts.status,
            "faults": [fault.to_public_dict() for fault in self.faults],
        }


@dataclass(frozen=True)
class LinuxVoiceAdapter:
    """Linux capture/render backend plus local engine probes, all injected.

    ``audio`` supplies the endpoint enumerator (itself injected, defaulting to the
    ``/proc/asound/pcm`` probe in ``audio.py``); ``asr_probe`` / ``tts_probe`` default
    to ``li.voice``'s own fail-closed probes so this module never re-implements
    readiness and never loads a model.
    """

    audio: LinuxAudioBackend
    asr_probe: AsrProbe | None = None
    tts_probe: TtsProbe | None = None
    capability: str = VOICE_CAPABILITY

    def __post_init__(self) -> None:
        if not isinstance(self.audio, LinuxAudioBackend):
            raise ValueError("audio must be a LinuxAudioBackend")

    # -- the li/voice Enumerator seam ---------------------------------------- #

    def capture_enumerator(self) -> Enumerator:
        """Pass this straight into ``li.voice.devices.enumerate_devices``."""
        return self.audio.probe_enumerator()

    def endpoints(self) -> tuple[AudioDevice, ...]:
        return enumerate_devices(enumerator=self.capture_enumerator())

    def capture_device(self) -> AudioDevice:
        device = default_capture(self.endpoints())
        if device.kind is not DeviceKind.CAPTURE:  # pragma: no cover - defended upstream
            raise DeviceEnumerationError("selected capture endpoint is not a microphone")
        return device

    def render_device(self) -> AudioDevice:
        return default_render(self.endpoints())

    # -- non-raising face ---------------------------------------------------- #

    def probe(self) -> VoiceReadiness:
        table = self.audio.availability()
        microphone = table.observation(FACET_MICROPHONE)
        speaker = table.observation(FACET_SPEAKER)
        if microphone is None:
            microphone = _unobserved(FACET_MICROPHONE, self.capability)
        if speaker is None:
            speaker = _unobserved(FACET_SPEAKER, self.capability)
        faults: list[CapabilityFault] = []
        for facet in (microphone, speaker):
            if facet.fault is not None:
                faults.append(facet.fault)
        asr = self._probe(self.asr_probe, "asr")
        tts = self._probe(self.tts_probe, "tts")
        if isinstance(asr, AsrProbeResult) and asr.status != "OK":
            faults.append(self.engine_fault("asr", asr.status, asr.reason))
        if isinstance(tts, TtsProbeResult) and tts.status != "OK":
            faults.append(self.engine_fault("tts", tts.status, tts.reason))
        return VoiceReadiness(
            microphone=microphone,
            speaker=speaker,
            asr=asr if isinstance(asr, AsrProbeResult) else None,
            tts=tts if isinstance(tts, TtsProbeResult) else None,
            faults=tuple(faults),
        )

    def _probe(self, probe: Callable[[], object] | None, which: str) -> object | None:
        if probe is None:
            probe = probe_asr if which == "asr" else probe_tts
        try:
            return probe()
        except Exception as exc:  # noqa: BLE001 - a probe that throws is an abstention
            return None if exc is None else _ProbeFailure(which, type(exc).__name__, str(exc))

    def engine_fault(
        self, engine: str, status: str, reason: str
    ) -> CapabilityFault:
        state = (
            AvailabilityState.NOT_CHECKED
            if status != "OK"
            else AvailabilityState.AVAILABLE
        )
        return facet_fault(
            FACET_MICROPHONE if engine == "asr" else FACET_SPEAKER,
            state,
            capability=self.capability + "." + engine,
            code=VOICE_ENGINE_NOT_CHECKED_CODE,
            reason=f"{engine} reported {status}: {reason}",
            next_action=ENGINE_NEXT_ACTION,
            message=(
                "Local speech is not set up on this machine, so it was not used."
            ),
            evidence_refs=("engine/" + engine, "stage/installed"),
        )

    def device_fault(self, facet: str) -> CapabilityFault:
        existing = self.audio.availability().fault_for(facet, capability=SPEAK_LOCAL_CAPABILITY)
        if existing is not None:
            return existing
        return facet_fault(
            facet,
            AvailabilityState.UNAVAILABLE,
            capability=self.capability,
            code=VOICE_UNAVAILABLE_CODE,
            reason=f"no {facet} endpoint is available",
            next_action=VOICE_NEXT_ACTION,
            message="This audio device is not available, so nothing was played or recorded.",
        )

    # -- the raising face (li/voice session callers) ------------------------- #

    def session(self, **kwargs: object) -> VoiceSession:
        """A ready ``VoiceSession``, or an exception.  Never a muted-by-default session.

        ``li/voice/session.py`` models a session that can be ``OFFLINE``/``FAILED``,
        but constructing one implies speech is reachable: a device-less Linux boot
        must not get that far, so this raises instead of returning a session that
        would silently drop every utterance.
        """
        devices = self.endpoints()  # raises DeviceEnumerationError when audio is absent
        capture = default_capture(devices)
        render = default_render(devices)
        readiness = self.probe()
        if readiness.asr is None or readiness.tts is None:
            raise AsrNotReady("voice engine probes returned no result")
        if readiness.asr.status != "OK":
            raise AsrNotReady(readiness.asr.reason)
        if readiness.tts.status != "OK":
            raise TtsNotReady(readiness.tts.reason)
        session = VoiceSession(**kwargs)  # type: ignore[arg-type]
        session.mark_ready()
        # The selected endpoints are recorded on the session so a caller can prove
        # which device was chosen; a no-device session cannot reach this line.
        session.herizon_capture_device_id = capture.device_id  # type: ignore[attr-defined]
        session.herizon_render_device_id = render.device_id  # type: ignore[attr-defined]
        return session

    def availability(self) -> AvailabilityTable:
        return self.audio.availability()

    # -- broker wiring -------------------------------------------------------- #

    def speak_local_session(self) -> VoiceSession | None:
        """The ``voice_session`` seam for ``CapabilityBroker``.

        ``broker._handle_speak_local`` calls ``start_speaking(utterance_id)`` on
        whatever it is given and denies when it is ``None``; returning ``None`` here
        is therefore the fail-closed answer, in the broker's own vocabulary.
        """
        try:
            return self.session()
        except (DeviceEnumerationError, AsrNotReady, TtsNotReady, ValueError):
            return None

    def capability_bundle(
        self, display: LinuxDisplayAdapter, *, project_registry: object = None
    ) -> CapabilitySourceBundle:
        session = self.speak_local_session()
        return CapabilitySourceBundle(
            display_enumerator=(
                display.broker_display_rows if session is not None or display.session.graphical else None
            ),
            window_enumerator=display.broker_window_rows if display.session.window_control_supported else None,
            app_inventory=None,
            project_registry=project_registry,
            voice_session=session,
            availability=_merge(display.availability(), self.availability()),
        )


@dataclass(frozen=True)
class _ProbeFailure:
    engine: str
    kind: str
    detail: str


def _unobserved(facet: str, capability: str) -> FacetAvailability:
    return FacetAvailability(
        facet,
        AvailabilityState.NOT_CHECKED,
        facet_fault(
            facet,
            AvailabilityState.NOT_CHECKED,
            capability=capability,
            code=VOICE_ENGINE_NOT_CHECKED_CODE,
            reason=f"the {facet} facet was not observed",
            next_action=VOICE_NEXT_ACTION,
            message="The audio device state was not checked for this action.",
        ),
    )


def _merge(*tables: AvailabilityTable) -> AvailabilityTable:
    seen: dict[str, FacetAvailability] = {}
    for table in tables:
        for item in table.observations:
            seen.setdefault(item.facet, item)
    return AvailabilityTable(tuple(seen.values()))


__all__ = [
    "ENGINE_NEXT_ACTION",
    "LISTEN_LOCAL_CAPABILITY",
    "SPEAK_LOCAL_CAPABILITY",
    "VOICE_CAPABILITY",
    "VOICE_ENGINE_NOT_CHECKED_CODE",
    "VOICE_NEXT_ACTION",
    "VOICE_UNAVAILABLE_CODE",
    "VoiceReadiness",
    "LinuxVoiceAdapter",
]
