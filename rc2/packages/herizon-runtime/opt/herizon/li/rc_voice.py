"""Offline push-to-talk primitives shared by Herizon frontends.

No command dispatch or approval is performed here. Call blocking methods in a
worker; present and require explicit acceptance of the transcript in the UI.
"""
from __future__ import annotations
import json
import fcntl
import stat
import time
import math
import os
import subprocess
import threading
import wave
from dataclasses import dataclass
from pathlib import Path

RATE = 16000
MAX_BYTES = 224000  # seven seconds, mono signed 16-bit
RECOGNIZER = '/usr/lib/herizon/voice/recognize.py'

class VoiceError(RuntimeError):
    pass

@dataclass(frozen=True)
class Transcript:
    text: str
    confidence: float
    needs_review: bool = True
    alternatives: tuple = ()  # shipped recognizer supplies no alternatives


def _pcm(data: bytes) -> bytes:
    if not isinstance(data, bytes) or len(data) < 6400 or len(data) > MAX_BYTES or len(data) % 2:
        raise VoiceError('Expected 0.2 to 7 seconds of 16 kHz mono PCM16 audio.')
    return data


def transcribe_pcm(data: bytes, *, timeout: float = 30, cancel_event=None) -> Transcript:
    data = _pcm(data)
    # Silence is not a command and must never be sent to the orchestrator.
    if max(abs(int.from_bytes(data[i:i+2], 'little', signed=True)) for i in range(0, len(data), 2)) < 120:
        return Transcript('', 0.0)
    try:
        p = subprocess.Popen(['/usr/bin/python3', '-I', '-B', RECOGNIZER],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + timeout
        first = True
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise VoiceError('Speech recognition cancelled.')
            if time.monotonic() >= deadline:
                raise VoiceError('Offline speech recognition timed out.')
            try:
                out, _ = p.communicate(input=data if first else None, timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                first = False
        if p.returncode != 0 or len(out) > 16384:
            raise VoiceError('Offline speech recognition failed; use typed input.')
    except OSError as e:
        raise VoiceError('Offline speech recognition unavailable.') from e
    finally:
        if 'p' in locals() and p.poll() is None:
            p.kill(); p.communicate()
    try:
        result = json.loads(out)
        text, confidence = result['text'], float(result['confidence'])
        if not isinstance(text, str) or len(text) > 4096 or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError('invalid result')
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as e:
        raise VoiceError('Offline speech recognition returned an invalid result.') from e
    return Transcript(text.strip(), confidence)


def transcribe_wav(path: str, *, timeout: float = 30) -> Transcript:
    try:
        with wave.open(str(path), 'rb') as f:
            if (f.getnchannels(), f.getsampwidth(), f.getframerate(), f.getcomptype()) != (1, 2, RATE, 'NONE'):
                raise VoiceError('WAV must be uncompressed 16 kHz mono PCM16.')
            if not 3200 <= f.getnframes() <= MAX_BYTES // 2:
                raise VoiceError('WAV must be between 0.2 and 7 seconds.')
            frames = f.getnframes()
            data = f.readframes(frames)
            if len(data) != frames * 2:
                raise VoiceError("WAV audio is truncated.")
    except (wave.Error, EOFError, OSError) as e:
        raise VoiceError('Cannot read WAV audio.') from e
    return transcribe_pcm(data, timeout=timeout)


def audio_devices(kind: str) -> tuple[str, ...]:
    if kind not in ('sources', 'sinks'):
        raise ValueError('kind must be sources or sinks')
    try:
        p = subprocess.run(['/usr/bin/pactl', 'list', 'short', kind], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError) as e:
        raise VoiceError('Audio devices unavailable; check the local audio service.') from e
    rows = [line.split('\t') for line in p.stdout.splitlines()]
    # Monitor sources represent playback and should never silently feed ASR.
    return tuple(row[1] for row in rows if len(row) > 1 and not (kind == 'sources' and row[1].endswith('.monitor')))


class VoiceSession:
    """One explicit push-to-talk capture at a time; no background listening."""
    def __init__(self, on_status=None):
        self._lock = threading.RLock()
        self._capture = None
        self._player = None
        self._muted = False
        self._closed = False
        self._status = on_status or (lambda value: None)
        self._cancel_event = threading.Event()
        self._audio_fd = None
        self._transcribing = False

    def _acquire_audio(self):
        path = f'/tmp/herizon-voice-{os.getuid()}.lock'
        try:
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                raise OSError('unsafe audio lock')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if 'fd' in locals(): os.close(fd)
            raise VoiceError('Audio is busy in another Herizon voice session.') from e
        self._audio_fd = fd

    def _release_audio(self):
        fd, self._audio_fd = self._audio_fd, None
        if fd is not None:
            fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)

    def _say_status(self, value):
        try:
            self._status(value)
        except Exception:
            pass

    def start_capture(self, source=None):
        with self._lock:
            if self._closed or self._muted or self._capture is not None or self._transcribing:
                raise VoiceError('Microphone is closed, muted, busy, or already listening.')
            self.stop_speaking()
            cmd = ['/usr/bin/parec', '--raw', '--format=s16le', '--channels=1', '--rate=16000', '--latency-msec=60']
            if not source:
                try:
                    source = subprocess.run(['/usr/bin/pactl', 'get-default-source'], stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, text=True, timeout=3, check=True).stdout.strip()
                except (OSError, subprocess.SubprocessError) as e:
                    raise VoiceError('No default microphone is available.') from e
            if not source or source.endswith('.monitor') or source not in audio_devices('sources'):
                raise VoiceError('Select an available microphone source, not a playback monitor.')
            cmd.append('--device=' + source)
            self._acquire_audio()
            self._cancel_event.clear()
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as e:
                self._release_audio()
                raise VoiceError('Microphone capture is unavailable.') from e
            self._capture = p
            self._buf = bytearray()
            self._reader = threading.Thread(target=self._read_capture, args=(p,), daemon=True)
            self._reader.start()
            self._timer = threading.Timer(7.0, self._capture_deadline, args=(p,))
            self._timer.daemon = True
            self._timer.start()
            self._say_status('listening')

    def _read_capture(self, proc):
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            with self._lock:
                self._buf.extend(chunk[:max(0, MAX_BYTES-len(self._buf))])
                if len(self._buf) >= MAX_BYTES:
                    self._stop_capture(proc)
                    break

    def _capture_deadline(self, proc):
        self._stop_capture(proc)
        with self._lock:
            current = self._capture is proc
        if current:
            self._say_status('capture_complete')

    def _stop_capture(self, proc):
        if proc.poll() is None:
            proc.terminate()

    def finish_capture(self):
        with self._lock:
            p = self._capture
            if p is None:
                raise VoiceError('No microphone capture is active.')
            self._timer.cancel()
            self._stop_capture(p)
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            p.kill(); p.wait(timeout=2)
        self._reader.join(timeout=2)
        with self._lock:
            if self._capture is not p:
                raise VoiceError('Capture was cancelled.')
            self._capture = None
            self._transcribing = True
            self._release_audio()
            data = bytes(self._buf[:MAX_BYTES]); self._buf.clear()
        self._say_status('transcribing')
        try:
            return transcribe_pcm(data, cancel_event=self._cancel_event)
        finally:
            with self._lock: self._transcribing = False
            self._say_status('idle')

    def speak(self, text, sink=None):
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise VoiceError('Speech text must contain 1 to 4000 characters.')
        with self._lock:
            if self._closed or self._muted or self._capture is not None:
                raise VoiceError('Speech is unavailable while muted, closed, or listening.')
            sinks = audio_devices('sinks')
            if not sinks or (sink and sink not in sinks):
                raise VoiceError('Select an available audio output.')
            self.stop_speaking()
            self._acquire_audio()
            synth = player = None
            try:
                synth = subprocess.Popen(['/usr/bin/espeak-ng', '-v', 'en-us', '-s', '158', '--stdout', '--stdin'],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                args = ['/usr/bin/paplay']
                if sink: args += ['--device=' + sink]
                player = subprocess.Popen(args, stdin=synth.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                synth.stdout.close()
                synth.stdin.write(text.encode('utf8')); synth.stdin.close()
            except OSError as e:
                for p in (synth, player):
                    if p and p.poll() is None: p.kill(); p.wait()
                self._release_audio()
                raise VoiceError('Speech output is unavailable.') from e
            pair = (synth, player)
            self._player = pair
            def finished():
                out_code = player.wait(); synth_code = synth.wait()
                with self._lock:
                    if self._player is pair:
                        self._player = None
                        self._release_audio()
                        self._say_status('idle' if out_code == 0 and synth_code == 0 else 'error')
            threading.Thread(target=finished, daemon=True).start()
            self._say_status('speaking')

    def stop_speaking(self):
        with self._lock:
            pair, self._player = self._player, None
            if pair:
                for p in pair:
                    if p.poll() is None: p.terminate()
                for p in pair:
                    try: p.wait(timeout=2)
                    except subprocess.TimeoutExpired: p.kill(); p.wait(timeout=2)
                self._release_audio()

    def cancel(self):
        with self._lock:
            self._cancel_event.set()
            self.stop_speaking()
            p, self._capture = self._capture, None
            if p:
                self._timer.cancel(); self._stop_capture(p)
        if p:
            try: p.wait(timeout=2)
            except subprocess.TimeoutExpired: p.kill(); p.wait(timeout=2)
            self._reader.join(timeout=2)
            with self._lock:
                self._buf.clear()
                self._release_audio()
        self._say_status('idle')

    def mute(self, enabled=True):
        if enabled: self.cancel()
        self._muted = bool(enabled)
        self._say_status('muted' if self._muted else 'idle')

    def close(self):
        self.cancel(); self._closed = True
