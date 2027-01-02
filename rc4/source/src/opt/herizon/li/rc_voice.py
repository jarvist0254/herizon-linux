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
_MAX_AUDIO_GAP = 0.50  # over eight 60 ms periods without even silent PCM
_POSTSTOP_SECONDS = 25.0  # only after the recorder exits and releases its lock
RECOGNIZER = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'rc_noca_speech.py')

class VoiceError(RuntimeError):
    pass

@dataclass(frozen=True)
class Transcript:
    text: str
    confidence: float
    needs_review: bool = True
    alternatives: tuple = ()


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
        # A timed-out communicate() can leave an input pipe partially written.
        # A RAM-backed file gives the worker the full recording and a definite EOF.
        with os.fdopen(os.memfd_create('herizon-pcm', os.MFD_CLOEXEC), 'w+b') as pcm:
            pcm.write(data)
            pcm.seek(0)
            p = subprocess.Popen(['/usr/bin/python3', '-I', '-B', RECOGNIZER],
                                 stdin=pcm, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + timeout
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise VoiceError('Speech recognition cancelled.')
            if time.monotonic() >= deadline:
                raise VoiceError('Offline speech recognition timed out.')
            try:
                out, _ = p.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                continue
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
    options = result.get('alternatives', [])
    if not isinstance(options, list) or len(options)>1 or not all(
            isinstance(x,str) and len(x)<=100 and x.isprintable() for x in options):
        options = []
    return Transcript(text.strip(), confidence, alternatives=tuple(options))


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


def _device_reply(cmd, cancel_event):
    """Keep one device query alive through a server stall after Done."""
    deadline = time.monotonic() + _POSTSTOP_SECONDS
    if cancel_event.is_set():
        raise VoiceError('Capture was cancelled.')
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        while True:
            if cancel_event.is_set():
                raise VoiceError('Capture was cancelled.')
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(cmd, _POSTSTOP_SECONDS)
            try:
                out, _ = p.communicate(timeout=min(left, 0.15))
                break
            except subprocess.TimeoutExpired:
                continue
        if p.returncode:
            raise subprocess.CalledProcessError(p.returncode, cmd)
        return out
    finally:
        if p.poll() is None:
            p.kill()
            p.communicate()


def _pulse(*args, cancel_event=None):
    cmd = ['/usr/bin/pactl', '-f', 'json', *args]
    try:
        if cancel_event is None:
            out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, timeout=3, check=True).stdout
        else:
            out = _device_reply(cmd, cancel_event)
        value = json.loads(out)
        if args == ('info',) and isinstance(value, dict):
            return value
        if isinstance(value, list) and all(isinstance(x, dict) for x in value):
            return value
        raise ValueError('unexpected device list')
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise VoiceError('Check the audio service in Sound settings.') from e


def _is_input(row):
    name = row.get('name')
    props = row.get('properties') or {}
    # A PulseAudio monitor is playback, even if its name looks like a mic.
    absent = (None, '', 'n/a', '4294967295', 4294967295)
    if (not isinstance(name, str) or not name or name.endswith('.monitor')
            or row.get('monitor_of_sink') not in absent or row.get('monitor_source') not in absent
            or props.get('device.class') == 'monitor' or props.get('media.class') == 'Audio/Sink'):
        return False
    for port in row.get('ports') or []:
        if port.get('name') == row.get('active_port'):
            return port.get('availability') not in ('no', 'not available', 'unavailable')
    return True


def _headset_pair(row, sink):
    """Match the active output by hardware identifier, never by brand alone."""
    name = row['name']
    if not isinstance(sink, str):
        return False
    props = row.get('properties') or {}
    if name.startswith('bluez_input.') and sink.startswith('bluez_output.'):
        address = name.split('.')[1]
        return bool(address and address == sink.split('.')[1])
    if not (name.startswith('alsa_input.') and sink.startswith('alsa_output.')):
        return False
    device = name[len('alsa_input.'):].rsplit('.', 1)[0]
    if not device or device != sink[len('alsa_output.'):].rsplit('.', 1)[0]:
        return False
    port = str(row.get('active_port') or '').lower()
    if device.startswith('pci-'):
        return 'headset' in port
    if not device.startswith('usb-'):
        return False
    hints = (device, row.get('description'), port, props.get('device.form_factor'),
             props.get('device.product.name'))
    return any(word in str(h).lower() for word in ('headset','headphone','earbud') for h in hints)


def mic_label(row):
    raw = str(row.get('description') or row['name'])
    for port in row.get('ports') or []:
        if port.get('name') == row.get('active_port') and port.get('description'):
            raw = str(port['description']) + ' · ' + raw
            break
    text = ' '.join(''.join(c if c.isprintable() else ' ' for c in raw).split())
    return (text or 'Microphone')[:60]


def select_microphone(rows, default, sink, chosen=None):
    usable = {row['name']:row for row in rows if _is_input(row)}
    if chosen:
        key = default if chosen == '@DEFAULT_SOURCE@' else chosen
        if key not in usable:
            raise VoiceError('Mic unavailable. Choose a connected input in Audio controls.')
        row = usable[key]
    else:
        paired = [row for row in usable.values() if _headset_pair(row, sink)]
        if len(paired) == 1:
            # An automatic change should not bypass a muted default input.
            if default in usable and paired[0] is not usable[default]:
                _check_level(usable[default])
            row = paired[0]
        elif default in usable:
            row = usable[default]
        elif len(usable) == 1:
            row = next(iter(usable.values()))
        elif not usable:
            raise VoiceError('No microphone found. Check Input Devices and the headset profile in Sound settings.')
        else:
            raise VoiceError('Choose a mic in Audio controls. No recording started.')
    _check_level(row)
    return row


def _check_level(row):
    if row.get('mute'):
        raise VoiceError('Mic muted. Unmute in Input Devices. ' + mic_label(row))
    levels = list((row.get('volume') or {}).values())
    if levels and all(x.get('value') == 0 for x in levels):
        raise VoiceError('Mic volume is zero. Raise it in Input Devices. ' + mic_label(row))


def microphone_options():
    rows = _pulse('list', 'sources')
    info = _pulse('info')
    return [r for r in rows if _is_input(r)], info.get('default_source_name'), info.get('default_sink_name')


def resolve_microphone(source=None, sink=None):
    if source and source != '@DEFAULT_SOURCE@':
        return select_microphone(_pulse('list', 'sources'), None, None, source)
    rows, default, output = microphone_options()
    return select_microphone(rows, default, sink or output, source)


def _check_source(source, *, cancel_event=None):
    if cancel_event is None:
        current = resolve_microphone(source['name'])
    else:
        rows = _pulse('list', 'sources', cancel_event=cancel_event)
        current = select_microphone(rows, None, None, source['name'])
    if any(source.get(k) != current.get(k) for k in ('index','active_port')):
        raise VoiceError('Mic changed. Check Input Devices and record again.')


def audio_devices(kind: str) -> tuple[str, ...]:
    if kind not in ('sources', 'sinks'):
        raise ValueError('kind must be sources or sinks')
    return tuple(r['name'] for r in _pulse('list', kind)
                 if r.get('name') and (kind != 'sources' or _is_input(r)))


class VoiceSession:
    """One explicit push-to-talk capture at a time; no background listening."""
    def __init__(self, on_status=None):
        self._lock = threading.RLock()
        self._capture = None
        self._starting = None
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

    def start_capture(self, source=None, sink=None, *, cancelled=None):
        attempt = cancelled if cancelled is not None else threading.Event()
        with self._lock:
            if attempt.is_set():
                raise VoiceError('Capture was cancelled.')
            if self._closed or self._muted or self._starting or self._capture is not None or self._transcribing:
                raise VoiceError('Microphone is closed, muted, busy, or already listening.')
            self.stop_speaking()
            self._starting = attempt
        try:
            selected = resolve_microphone(source, sink)
        except BaseException:
            with self._lock:
                if self._starting is attempt:
                    self._starting = None
            raise
        with self._lock:
            if self._starting is not attempt:
                raise VoiceError('Capture was cancelled.')
            self._starting = None
            if attempt.is_set() or self._closed or self._muted:
                raise VoiceError('Capture was cancelled.')
            self._source = selected
            cmd = ['/usr/bin/parec', '--raw', '--format=s16le', '--channels=1', '--rate=16000',
                   '--latency-msec=60', '--property=node.dont-reconnect=true',
                   '--device=' + self._source['name']]
            self._acquire_audio()
            self._cancel_event.clear()
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as e:
                self._release_audio()
                raise VoiceError('Microphone capture is unavailable.') from e
            self._capture = p
            self._buf = bytearray()
            self._ending = False
            self._failed = False
            self._interrupted = False
            self._audio_start = self._last_chunk = None
            self._started = time.monotonic()
            ready = threading.Event()
            self._timer = threading.Timer(7.0, self._capture_deadline, args=(p,))
            self._timer.daemon = True
            self._reader = threading.Thread(target=self._read_capture, args=(p, ready), daemon=True)
            self._reader.start()
            self._timer.start()
        # Opening a process does not prove the sound server is delivering audio.
        if ready.wait(2.5):
            # Some suspended PipeWire inputs apply mute and volume on wake.
            try:
                _check_source(selected)
            except BaseException:
                self.cancel(_expected=p)
                raise
            with self._lock:
                if self._capture is not p:
                    raise VoiceError('Capture was cancelled.')
                if self._buf and not self._failed and p.poll() is None and not attempt.is_set():
                    self._say_status('listening')
                    return mic_label(self._source)
        self.cancel(_expected=p)
        raise VoiceError('Mic did not start. Check Input Devices or choose another mic.')

    def _read_capture(self, proc, ready):
        try:
            with proc.stdout:
                while True:
                    chunk = proc.stdout.read1(4096)
                    if not chunk:
                        break
                    with self._lock:
                        if self._capture is not proc or self._ending:
                            break
                        now = time.monotonic()
                        if self._last_chunk is None:
                            # Opening a suspended device can take time. Start the
                            # audio clock with the first actual samples.
                            self._audio_start = now - len(chunk) / (2 * RATE)
                        elif now - self._last_chunk > _MAX_AUDIO_GAP:
                            self._interrupted = True
                        self._last_chunk = now
                        self._buf.extend(chunk[:MAX_BYTES-len(self._buf)])
                        ready.set()
                        if len(self._buf) >= MAX_BYTES:
                            self._capture_deadline(proc)
                            break
        except OSError:
            pass
        finally:
            with self._lock:
                if self._capture is proc and not self._ending:
                    # An unplugged mic must never yield a partial command.
                    self._failed = True
                    if self._buf:
                        self._capture_deadline(proc)
                ready.set()

    def capture_meter(self):
        """Bounded sample of the current explicit capture for the local UI."""
        with self._lock:
            if self._capture is None:
                return 0, 0, False
            clip = bytes(self._buf[-4096:])
            left = max(0, math.ceil(7.0 - (time.monotonic() - self._started)))
            ended = self._ending
        peak = max(map(abs, memoryview(clip[:len(clip)//2*2]).cast('h')), default=0)
        return left, peak, ended

    def _capture_deadline(self, proc):
        with self._lock:
            if self._capture is not proc or self._ending:
                return
            self._stop_capture(proc)
            self._say_status('capture_complete')

    def _stop_capture(self, proc):
        # Silence still produces samples. A live process with missing PCM
        # can otherwise turn the beginning of a sentence into a full draft.
        # Stop timing exactly once, before waiting for the UI or audio server.
        if not self._ending and self._last_chunk is not None:
            now = time.monotonic()
            missing = now - self._audio_start - len(self._buf) / (2 * RATE)
            if max(missing, now - self._last_chunk) > _MAX_AUDIO_GAP:
                self._interrupted = True
        self._ending = True
        self._timer.cancel()
        if proc.poll() is None:
            proc.terminate()

    def finish_capture(self):
        with self._lock:
            p = self._capture
            if p is None:
                raise VoiceError('No microphone capture is active.')
            if not self._ending and p.poll() is not None:
                self._failed = True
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
            failed = self._failed or self._reader.is_alive()
            interrupted = self._interrupted
            source = self._source
        try:
            if failed:
                raise VoiceError('Mic disconnected. Reconnect it and record again.')
            if interrupted:
                raise VoiceError('Mic interrupted. Check your input and record again.')
            if len(data) < 6400 or len(data) % 2:
                raise VoiceError('Mic stopped too soon. Wait for Listening and speak a sentence.')
            self._say_status('checking_input')
            _check_source(source, cancel_event=self._cancel_event)
            if self._cancel_event.is_set():
                raise VoiceError('Capture was cancelled.')
            self._say_status('transcribing')
            return transcribe_pcm(data, cancel_event=self._cancel_event)
        finally:
            with self._lock: self._transcribing = False
            self._say_status('idle')

    def speak(self, text, sink=None):
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise VoiceError('Speech text must contain 1 to 4000 characters.')
        with self._lock:
            if self._closed or self._muted or self._starting or self._capture is not None:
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

    def cancel(self, *, _expected=None):
        with self._lock:
            if _expected is not None and self._capture is not _expected:
                return
            if self._starting is not None:
                self._starting.set()
                self._starting = None
            self._cancel_event.set()
            self.stop_speaking()
            p, self._capture = self._capture, None
            if p:
                self._stop_capture(p)
        if p:
            try: p.wait(timeout=2)
            except subprocess.TimeoutExpired: p.kill(); p.wait(timeout=2)
            self._reader.join(timeout=2)
            with self._lock:
                self._buf.clear()
                self._release_audio()
        self._say_status('idle')

    def mute(self, enabled=True):
        with self._lock: self._muted = bool(enabled)
        if enabled: self.cancel()
        self._say_status('muted' if self._muted else 'idle')

    def close(self):
        with self._lock: self._closed = True
        self.cancel()
