"""faster-whisper CPU int8 ASR wrapper (Systran/faster-whisper-small candidate).

Fail-closed: missing package or weights => NOT_CHECKED with actionable reason.
Never pretends success. CPU-first; does not load GPU models that would evict
the resident LLM. Does not download huge GPU models from this module.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


CANDIDATE_MODEL_ID = "Systran/faster-whisper-small"
DEFAULT_DEVICE = "cpu"
DEFAULT_COMPUTE_TYPE = "int8"

# Isolated staging weights root (never live LI).
_DEFAULT_MODEL_ROOT = Path(
    r"E:\python_gpu\jarvis_staging\20260906\voice-models"
)


class AsrNotReady(RuntimeError):
    """ASR backend is not ready (NOT_CHECKED / missing deps or weights)."""


@dataclass(frozen=True)
class AsrProbeResult:
    status: str  # "OK" | "NOT_CHECKED"
    reason: str
    model_id: str = CANDIDATE_MODEL_ID
    device: str = DEFAULT_DEVICE
    compute_type: str = DEFAULT_COMPUTE_TYPE
    model_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "model_id": self.model_id,
            "device": self.device,
            "compute_type": self.compute_type,
            "model_path": self.model_path,
        }


@dataclass(frozen=True)
class AsrResult:
    text: str
    language: str | None = None
    duration_s: float | None = None


def _probe_faster_whisper() -> Any | None:
    """Return the faster_whisper module if importable, else None."""
    try:
        import faster_whisper  # type: ignore

        return faster_whisper
    except Exception:  # noqa: BLE001
        return None


def _resolve_model_dir(model_dir: str | Path | None) -> Path | None:
    if model_dir is not None:
        path = Path(model_dir)
        return path if path.exists() else None
    env = os.environ.get("JARVIS_WHISPER_MODEL_DIR")
    if env:
        path = Path(env)
        if path.exists():
            return path
    candidate = _DEFAULT_MODEL_ROOT / "faster-whisper-small"
    if candidate.exists():
        return candidate
    # Hugging Face cache style under isolated root
    hf = _DEFAULT_MODEL_ROOT / "models--Systran--faster-whisper-small"
    if hf.exists():
        return hf
    return None


def _weights_look_present(path: Path) -> bool:
    if path.is_file():
        return True
    if not path.is_dir():
        return False
    markers = (
        "model.bin",
        "model.safetensors",
        "config.json",
        "vocabulary.txt",
        "tokenizer.json",
    )
    if any((path / m).exists() for m in markers):
        return True
    # nested snapshot dirs from huggingface_hub
    snaps = path / "snapshots"
    if snaps.is_dir():
        for child in snaps.iterdir():
            if child.is_dir() and any((child / m).exists() for m in markers):
                return True
    return False


def probe_asr(model_dir: str | Path | None = None) -> AsrProbeResult:
    """Probe local faster-whisper readiness without loading GPU weights."""
    fw = _probe_faster_whisper()
    if fw is None:
        return AsrProbeResult(
            status="NOT_CHECKED",
            reason=(
                "faster-whisper package is not installed. "
                "Install locally with: pip install faster-whisper "
                f"(CPU int8 candidate model: {CANDIDATE_MODEL_ID}). "
                "Do not load GPU ASR that would evict the resident LLM."
            ),
            model_id=CANDIDATE_MODEL_ID,
            device=DEFAULT_DEVICE,
            compute_type=DEFAULT_COMPUTE_TYPE,
        )

    resolved = _resolve_model_dir(model_dir)
    if resolved is None or not _weights_look_present(resolved):
        return AsrProbeResult(
            status="NOT_CHECKED",
            reason=(
                f"faster-whisper is installed but weights for {CANDIDATE_MODEL_ID} "
                f"were not found under the isolated model root "
                f"({_DEFAULT_MODEL_ROOT}) or JARVIS_WHISPER_MODEL_DIR. "
                "Place faster-whisper-small weights there before claiming ASR ready. "
                "Physical mic loop remains NOT_CHECKED until weights + device acceptance."
            ),
            model_id=CANDIDATE_MODEL_ID,
            device=DEFAULT_DEVICE,
            compute_type=DEFAULT_COMPUTE_TYPE,
            model_path=str(resolved) if resolved else None,
        )

    return AsrProbeResult(
        status="OK",
        reason="faster-whisper package and candidate weights are present (CPU int8).",
        model_id=CANDIDATE_MODEL_ID,
        device=DEFAULT_DEVICE,
        compute_type=DEFAULT_COMPUTE_TYPE,
        model_path=str(resolved),
    )


class FasterWhisperAsr:
    """Thin CPU int8 wrapper. Lazy-loads WhisperModel only when ready."""

    def __init__(
        self,
        *,
        model_dir: str | Path | None = None,
        device: str = DEFAULT_DEVICE,
        compute_type: str = DEFAULT_COMPUTE_TYPE,
        model_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.model_dir = model_dir
        self.device = device
        self.compute_type = compute_type
        self._model_factory = model_factory
        self._model: Any | None = None

    def ensure_ready(self) -> AsrProbeResult:
        result = probe_asr(self.model_dir)
        if result.status != "OK":
            raise AsrNotReady(result.reason)
        return result

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        probe = self.ensure_ready()
        if self.device.lower() not in ("cpu", "auto"):
            # Guardrail: refuse GPU path by default to protect resident LLM VRAM.
            if self.device.lower().startswith("cuda"):
                raise AsrNotReady(
                    "GPU ASR is refused by default (would risk evicting resident LLM). "
                    "Use device='cpu' with compute_type='int8'."
                )
        factory = self._model_factory
        if factory is None:
            from faster_whisper import WhisperModel  # type: ignore

            factory = WhisperModel
        model_ref = probe.model_path or CANDIDATE_MODEL_ID
        self._model = factory(
            model_ref,
            device=self.device,
            compute_type=self.compute_type,
        )
        return self._model

    def transcribe(
        self,
        pcm16le: bytes,
        *,
        sample_rate_hz: int = 16000,
        language: str | None = "en",
    ) -> AsrResult:
        """Transcribe in-memory PCM. Does not write microphone recordings to disk."""
        if not pcm16le:
            return AsrResult(text="", language=language, duration_s=0.0)
        model = self._load()
        # Convert PCM16LE bytes to float32 numpy array without retaining a file.
        try:
            import numpy as np
        except ImportError as exc:
            raise AsrNotReady(
                "numpy is required for in-memory ASR PCM conversion but is not installed"
            ) from exc

        audio = (
            np.frombuffer(pcm16le, dtype=np.int16).astype(np.float32) / 32768.0
        )
        segments, info = model.transcribe(
            audio,
            language=language,
            vad_filter=True,
        )
        text_parts = [seg.text for seg in segments]
        text = "".join(text_parts).strip()
        lang = getattr(info, "language", language)
        duration = getattr(info, "duration", None)
        return AsrResult(text=text, language=lang, duration_s=duration)
