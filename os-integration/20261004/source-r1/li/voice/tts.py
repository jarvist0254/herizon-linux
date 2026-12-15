"""Kokoro-82M CPU TTS wrapper (fail-closed).

Missing package or weights => NOT_CHECKED with actionable reason.
Does not pretend success. CPU-first baseline for local speech out.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


CANDIDATE_MODEL_ID = "hexgrad/Kokoro-82M"
DEFAULT_DEVICE = "cpu"
DEFAULT_VOICE = "af_heart"

_DEFAULT_MODEL_ROOT = Path(
    r"E:\python_gpu\jarvis_staging\20260906\voice-models"
)


class TtsNotReady(RuntimeError):
    """TTS backend is not ready (NOT_CHECKED / missing deps or weights)."""


@dataclass(frozen=True)
class TtsProbeResult:
    status: str  # "OK" | "NOT_CHECKED"
    reason: str
    model_id: str = CANDIDATE_MODEL_ID
    device: str = DEFAULT_DEVICE
    model_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "model_id": self.model_id,
            "device": self.device,
            "model_path": self.model_path,
        }


@dataclass(frozen=True)
class TtsResult:
    pcm16le: bytes
    sample_rate_hz: int
    voice_id: str
    text: str


def _probe_kokoro() -> Any | None:
    """Return a usable kokoro pipeline entrypoint if importable."""
    # Preferred modern package name
    try:
        import kokoro  # type: ignore

        return kokoro
    except Exception:  # noqa: BLE001
        pass
    # Alternate import paths used by some wheels
    try:
        from kokoro import KPipeline  # type: ignore  # noqa: F401

        import kokoro as k  # type: ignore

        return k
    except Exception:  # noqa: BLE001
        return None


def _resolve_model_dir(model_dir: str | Path | None) -> Path | None:
    if model_dir is not None:
        path = Path(model_dir)
        return path if path.exists() else None
    env = os.environ.get("JARVIS_KOKORO_MODEL_DIR")
    if env:
        path = Path(env)
        if path.exists():
            return path
    for name in ("Kokoro-82M", "kokoro-82m", "models--hexgrad--Kokoro-82M"):
        candidate = _DEFAULT_MODEL_ROOT / name
        if candidate.exists():
            return candidate
    return None


def _weights_look_present(path: Path) -> bool:
    if path.is_file():
        return path.suffix in {".pt", ".pth", ".onnx", ".bin", ".safetensors"}
    if not path.is_dir():
        return False
    markers = (
        "kokoro-v1_0.pth",
        "config.json",
        "model.onnx",
        "voices",
    )
    if any((path / m).exists() for m in markers):
        return True
    snaps = path / "snapshots"
    if snaps.is_dir():
        for child in snaps.iterdir():
            if child.is_dir() and any((child / m).exists() for m in markers):
                return True
    return False


def probe_tts(model_dir: str | Path | None = None) -> TtsProbeResult:
    """Probe local Kokoro readiness without claiming physical speaker acceptance."""
    mod = _probe_kokoro()
    if mod is None:
        return TtsProbeResult(
            status="NOT_CHECKED",
            reason=(
                "kokoro package is not installed. "
                "Install a local Kokoro-82M capable package (CPU) and place weights "
                f"under {_DEFAULT_MODEL_ROOT} before claiming TTS ready. "
                f"Candidate model: {CANDIDATE_MODEL_ID}."
            ),
            model_id=CANDIDATE_MODEL_ID,
            device=DEFAULT_DEVICE,
        )

    resolved = _resolve_model_dir(model_dir)
    # Some kokoro wheels bundle voices; treat import success + optional dir as partial OK
    # only when weights dir exists OR the package exposes KPipeline without external dir.
    has_pipeline = hasattr(mod, "KPipeline") or hasattr(mod, "pipeline")
    if resolved is not None and _weights_look_present(resolved):
        return TtsProbeResult(
            status="OK",
            reason="kokoro package and candidate weights are present (CPU).",
            model_id=CANDIDATE_MODEL_ID,
            device=DEFAULT_DEVICE,
            model_path=str(resolved),
        )
    if has_pipeline and resolved is None:
        # Package present but isolated weights not verified — still NOT_CHECKED.
        return TtsProbeResult(
            status="NOT_CHECKED",
            reason=(
                "kokoro package is importable but Kokoro-82M weights were not found "
                f"under the isolated model root ({_DEFAULT_MODEL_ROOT}) or "
                "JARVIS_KOKORO_MODEL_DIR. Place weights there; physical speaker "
                "playback remains NOT_CHECKED until device acceptance."
            ),
            model_id=CANDIDATE_MODEL_ID,
            device=DEFAULT_DEVICE,
        )
    return TtsProbeResult(
        status="NOT_CHECKED",
        reason=(
            f"kokoro is installed but weights for {CANDIDATE_MODEL_ID} are missing "
            f"or incomplete under {_DEFAULT_MODEL_ROOT}."
        ),
        model_id=CANDIDATE_MODEL_ID,
        device=DEFAULT_DEVICE,
        model_path=str(resolved) if resolved else None,
    )


class KokoroTts:
    """CPU Kokoro wrapper. Lazy-loads only when probe status is OK."""

    def __init__(
        self,
        *,
        model_dir: str | Path | None = None,
        device: str = DEFAULT_DEVICE,
        voice_id: str = DEFAULT_VOICE,
        pipeline_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.model_dir = model_dir
        self.device = device
        self.voice_id = voice_id
        self._pipeline_factory = pipeline_factory
        self._pipeline: Any | None = None

    def ensure_ready(self) -> TtsProbeResult:
        result = probe_tts(self.model_dir)
        if result.status != "OK":
            raise TtsNotReady(result.reason)
        return result

    def _load(self) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        if self.device.lower().startswith("cuda"):
            raise TtsNotReady(
                "GPU TTS is refused by default (resource guard for resident LLM). "
                "Use device='cpu'."
            )
        probe = self.ensure_ready()
        factory = self._pipeline_factory
        if factory is None:
            try:
                from kokoro import KPipeline  # type: ignore

                factory = KPipeline
            except Exception as exc:  # noqa: BLE001
                raise TtsNotReady(
                    f"kokoro KPipeline unavailable: {exc}"
                ) from exc
        # lang_code 'a' = American English in upstream kokoro
        try:
            self._pipeline = factory(lang_code="a")
        except TypeError:
            self._pipeline = factory()
        # Keep probe path for diagnostics; pipeline may use hub cache.
        _ = probe
        return self._pipeline

    def synthesize(self, text: str, *, voice_id: str | None = None) -> TtsResult:
        """Synthesize text to in-memory PCM16LE. Does not auto-play."""
        if not text or not text.strip():
            return TtsResult(
                pcm16le=b"",
                sample_rate_hz=24000,
                voice_id=voice_id or self.voice_id,
                text=text or "",
            )
        pipeline = self._load()
        voice = voice_id or self.voice_id
        try:
            import numpy as np
        except ImportError as exc:
            raise TtsNotReady(
                "numpy is required for TTS PCM conversion but is not installed"
            ) from exc

        audio_parts: list[Any] = []
        sample_rate = 24000
        # KPipeline yields (graphemes, phonemes, audio) triples in upstream API.
        for item in pipeline(text, voice=voice):
            if isinstance(item, tuple) and len(item) >= 3:
                audio = item[2]
            else:
                audio = item
            if audio is None:
                continue
            audio_parts.append(np.asarray(audio, dtype=np.float32))
        if not audio_parts:
            return TtsResult(
                pcm16le=b"",
                sample_rate_hz=sample_rate,
                voice_id=voice,
                text=text,
            )
        combined = np.concatenate(audio_parts)
        clipped = np.clip(combined, -1.0, 1.0)
        pcm = (clipped * 32767.0).astype(np.int16).tobytes()
        return TtsResult(
            pcm16le=pcm,
            sample_rate_hz=sample_rate,
            voice_id=voice,
            text=text,
        )
