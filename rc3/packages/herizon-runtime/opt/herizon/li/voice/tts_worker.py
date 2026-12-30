"""Stdin/stdout JSON-lines worker for local neural TTS (Piper) plus playback.

Does not keep spoken audio on disk. PCM stays in memory, is played, then dropped.
"""
from __future__ import annotations

import io
import json
import os
import sys
import wave
from pathlib import Path
from typing import Any, Callable

MAX_SPEAK_CHARS = 2000
DEFAULT_LENGTH_SCALE = 0.95  # slightly slower than the 0.88 setting

def _find_model_root() -> Path:
    candidates = [
        Path(r"E:\python_gpu\voice-models"),
        Path(r"E:\python_gpu\jarvis_staging\20260907\voice-models"),
        Path(r"E:\python_gpu\jarvis_staging\20260906\voice-models"),
        Path(__file__).resolve().parent.parent.parent / "voice-models",
        Path(__file__).resolve().parent.parent.parent.parent / "voice-models",
    ]
    for c in candidates:
        if c.exists():
            return c
    return Path(r"E:\python_gpu\voice-models")

_DEFAULT_MODEL_ROOT = _find_model_root()

ROLE_FILES = {
    "lead": "en_US-ryan-medium.onnx",
    "manager": "en_US-ryan-medium.onnx",
    "solo": "en_US-ryan-medium.onnx",
    "ops": "en_US-ryan-medium.onnx",
    "specialist": "en_US-ryan-medium.onnx",
    "alpha": "en_US-ryan-medium.onnx",
    "beta": "en_US-ryan-medium.onnx",
    "gamma": "en_US-ryan-medium.onnx",
    "review": "en_US-lessac-medium.onnx",
    "alpha_review": "en_US-lessac-medium.onnx",
    "beta_review": "en_US-lessac-medium.onnx",
    "gamma_review": "en_US-lessac-medium.onnx",
    "scout": "en_US-lessac-medium.onnx",
    "research": "en_US-lessac-medium.onnx",
    "finance": "en_US-lessac-medium.onnx",
    "comms": "en_US-lessac-medium.onnx",
}
ROLE_LENGTH = {
    "lead": 0.95,
    "manager": 0.95,
    "solo": 0.95,
    "ops": 0.90,
    "specialist": 0.88,
    "alpha": 0.92,
    "beta": 0.90,
    "gamma": 0.88,
    "review": 1.02,
    "alpha_review": 1.02,
    "beta_review": 1.00,
    "gamma_review": 1.04,
    "scout": 0.86,
    "research": 0.86,
    "finance": 1.06,
    "comms": 0.98,
}


def resolve_piper_model(model_dir: str | Path | None = None) -> Path | None:
    if model_dir is not None:
        path = Path(model_dir)
        return path if path.exists() else None
    env = os.environ.get("JARVIS_PIPER_MODEL")
    if env:
        path = Path(env)
        if path.exists():
            return path
    root = _DEFAULT_MODEL_ROOT / "piper"
    if not root.exists():
        return None
    preferred = (
        "en_US-ryan-medium.onnx",
        "en_US-ryan-high.onnx",
        "en_US-hfc_male-medium.onnx",
        "en_US-lessac-medium.onnx",
        "en_US-lessac-high.onnx",
        "en_US-amy-medium.onnx",
    )
    for name in preferred:
        candidate = root / name
        if candidate.exists():
            return candidate
    matches = sorted(root.glob("*.onnx"))
    return matches[0] if matches else None


def probe_piper(model_dir: str | Path | None = None) -> dict[str, Any]:
    try:
        import piper  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "status": "NOT_CHECKED",
            "reason": f"piper-tts is not installed ({exc}).",
        }
    model = resolve_piper_model(model_dir)
    if model is None:
        return {
            "ok": False,
            "status": "NOT_CHECKED",
            "reason": "Piper voice model was not found under the isolated voice-models/piper directory.",
        }
    return {
        "ok": True,
        "status": "OK",
        "reason": "Piper neural voice is ready (CPU).",
        "model_path": str(model),
    }


def _pcm_to_wav(pcm: bytes, sample_rate_hz: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate_hz)
        handle.writeframes(pcm)
    return buffer.getvalue()


def _play_wav(wav_bytes: bytes) -> None:
    import winsound

    winsound.PlaySound(None, winsound.SND_PURGE)
    winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_NODEFAULT)


def synthesize_piper(text: str, voice: Any, length_scale: float = DEFAULT_LENGTH_SCALE) -> tuple[bytes, int]:
    pcm_parts: list[bytes] = []
    sample_rate = 22050
    try:
        from piper import SynthesisConfig

        config = SynthesisConfig(length_scale=length_scale, noise_scale=0.33, noise_w_scale=0.5)
    except Exception:  # noqa: BLE001
        config = None

    if hasattr(voice, "synthesize_wav"):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as handle:
            kwargs = {"syn_config": config} if config is not None else {"length_scale": length_scale}
            try:
                voice.synthesize_wav(text, handle, **kwargs)
            except TypeError:
                voice.synthesize_wav(text, handle)
        buffer.seek(0)
        with wave.open(buffer, "rb") as handle:
            return handle.readframes(handle.getnframes()), handle.getframerate()
    if hasattr(voice, "synthesize") and config is not None:
        for chunk in voice.synthesize(text, syn_config=config):
            sample_rate = int(getattr(chunk, "sample_rate", sample_rate) or sample_rate)
            audio = getattr(chunk, "audio_int16_bytes", None)
            if audio:
                pcm_parts.append(bytes(audio))
    return b"".join(pcm_parts), sample_rate


def handle_request(
    payload: dict[str, Any],
    *,
    voice: Any | None = None,
    play: Callable[[bytes], None] | None = None,
    synthesizer: Callable[[str, Any, float], tuple[bytes, int]] | None = None,
) -> dict[str, Any]:
    op = payload.get("op")
    if op == "probe":
        return probe_piper()
    if op != "speak":
        return {"ok": False, "error": f"Unsupported TTS operation: {op!r}"}
    raw = payload.get("text")
    if not isinstance(raw, str):
        return {"ok": False, "error": "Speech text is required"}
    text = " ".join(raw.split()).strip()
    if not text:
        return {"ok": False, "error": "Speech text is empty"}
    if len(text) > MAX_SPEAK_CHARS:
        return {"ok": False, "error": "Speech text exceeds the 2000-character bound"}
    role = payload.get("voice") if isinstance(payload.get("voice"), str) else "solo"
    voices = payload.get("_voices") if isinstance(payload.get("_voices"), dict) else None
    selected = None
    if isinstance(voices, dict):
        selected = voices.get(role) or voices.get("solo")
    if selected is None:
        selected = voice
    if selected is None:
        probe = probe_piper()
        if not probe.get("ok"):
            return {"ok": False, "error": probe.get("reason") or "Piper TTS is not ready"}
        from piper import PiperVoice

        selected = PiperVoice.load(probe["model_path"])
    length = payload.get("length_scale", ROLE_LENGTH.get(role, DEFAULT_LENGTH_SCALE))
    try:
        length_scale = float(length)
    except (TypeError, ValueError):
        length_scale = DEFAULT_LENGTH_SCALE
    length_scale = min(1.1, max(0.65, length_scale))
    synth = synthesizer or synthesize_piper
    pcm, rate = synth(text, selected, length_scale)
    if not pcm:
        return {"ok": False, "error": "Neural TTS produced no audio"}
    wav_bytes = _pcm_to_wav(pcm, rate)
    player = play or _play_wav
    player(wav_bytes)
    return {"ok": True, "engine": "piper", "sample_rate_hz": rate, "bytes": len(pcm)}


def main() -> int:
    probe = probe_piper()
    voice = None
    voices: dict[str, Any] = {}
    if probe.get("ok"):
        from piper import PiperVoice

        root = _DEFAULT_MODEL_ROOT / "piper"
        for role, name in ROLE_FILES.items():
            path = root / name
            if path.exists() and role not in voices:
                voices[role] = PiperVoice.load(str(path))
        voice = voices.get("solo") or voices.get("lead") or (PiperVoice.load(probe["model_path"]) if probe.get("model_path") else None)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(json.dumps({"ok": False, "error": "Invalid JSON request"}) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(payload, dict):
            sys.stdout.write(json.dumps({"ok": False, "error": "Request must be a JSON object"}) + "\n")
            sys.stdout.flush()
            continue
        if payload.get("op") == "shutdown":
            sys.stdout.write(json.dumps({"ok": True, "reason": "shutdown"}) + "\n")
            sys.stdout.flush()
            return 0
        if voices:
            payload = {**payload, "_voices": voices}
        response = handle_request(payload, voice=voice)
        if voice is None and response.get("ok") and payload.get("op") == "speak":
            # Keep the loaded voice for later turns when probe succeeded mid-run.
            loaded = probe_piper()
            if loaded.get("ok"):
                from piper import PiperVoice

                voice = PiperVoice.load(loaded["model_path"])
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
