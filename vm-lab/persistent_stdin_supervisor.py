"""Pinned, file-mailbox supervisor for one fixed EFI QA CLI session.

This module is host-side orchestration only. It never reads its own stdin and
has no command, shell, network, VM selection, or generic input interface.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Callable

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
RUN_ROOT = HERE / "runs"
EFI_UUID = "3de63cda-1b09-46b6-bd31-2b21bb49cfa3"
ROOT_ID = "854d09dc768949bfa8ef03369d5ba528"
TARGET = "alpha.txt"
EFFECT = "Open a read-only snapshot of these verified current text bytes in the text editor. Use Save As to make an editable copy."
FIXED_CLI_PATH = Path(r"E:\tmp\herizon-100-sprint-20261007\root\active-goal\builder-readiness\efi-fixed-phase-session-luna-2003\efi_fixed_phase_cli.py")
FIXED_CLI_SHA256 = "d626c4d68c9bc31280074bf55dab733e32b96a4e5765ea280e6a983204c6c309"
FIXED_OPERATOR_PATH = FIXED_CLI_PATH.parent / "fixed_phase_operator.py"
FIXED_OPERATOR_SHA256 = "586cfea0dc9bdd3607a8a16847aa316d55eca2a552746f89c6baa5a7b5fffc4a"
FIXED_BINDING_SHA256 = "58fa0864536f155b8b45bf322522910c7240a1aab0a0457bf5a5b7e83eae51a6"
FIXED_IMAGE_ROOT = FIXED_CLI_PATH.parent / "efi-files-open-luna2003"
FIXED_BASE = FIXED_CLI_PATH.parent.parent
FIXED_CONSOLE_OUT = FIXED_BASE / "qa-console-1448/efi-files-open-alpha-request-luna2003/alpha-request"
FIXED_MOUSE_OUT = FIXED_BASE / "qa-mouse-1558/efi-files-open-review-luna2003"
FIXED_CONSENT_OUT = FIXED_IMAGE_ROOT / "consent-luna2003-001"
FIXED_COMPLETION_PATH = FIXED_CONSENT_OUT / "COMPLETION.json"
FIXED_OUTPUTS = (FIXED_IMAGE_ROOT, FIXED_CONSOLE_OUT, FIXED_MOUSE_OUT, FIXED_CONSENT_OUT)
REQUIRED_OUTPUT_PARENTS = (FIXED_CLI_PATH.parent, FIXED_CONSOLE_OUT.parent, FIXED_MOUSE_OUT.parent)
PINNED_HELPERS = (
    (FIXED_BASE / "root_qa_console_1448.py", "0d2df79e288468347043ad000dd06abc57425a600afa2e37f0da769cfb382f28"),
    (FIXED_BASE / "qa-media-transfer-1447/efi/binding.json", "58fa0864536f155b8b45bf322522910c7240a1aab0a0457bf5a5b7e83eae51a6"),
    (FIXED_BASE / "root_guest_mouse_1558.py", "06238fc5809d50574bbe41a0c2e8488e799c525fa5070167a5bbde30c12cb103"),
    (FIXED_BASE / "current-qa-phase-admission-1367/qa_media_transfer.py", "8a2257a0b13099fa180edf04047fd39025225f02bcf2f366cfa0ed6f5e3c0f72"),
    (FIXED_BASE / "efi-fast-paired-operator-luna-1935/paired_operator.py", "32e02f9108ff97ec2c5db905794a51858c3c819c214333f87c04cdf391402f65"),
    (FIXED_BASE / "qa-mouse-1558/efi-files-open-consent-checkbox-1900/after.png", "f9344f31e7e341dabf995b6eb2d7febbf164e1cbcf6406fa6ec0ec7a293f6202"),
    (FIXED_BASE / "qa-mouse-1558/efi-files-open-review-alpha-1900/after.png", "8520683c631427a3e8dd828940b79af0f45d808499f515bd358bbd709d6df44e"),
)

PROPOSAL_NS = 60_000_000_000
CHECKBOX_CUTOFF_NS = 30_000_000_000
CONTINUE_CUTOFF_NS = 34_000_000_000
HARD_DEADLINE_NS = 50_000_000_000
MIN_CONTINUE_MARGIN_NS = 16_000_000_000
CANCEL_RESERVE_NS = 10_000_000_000
SCREEN = (1280, 800)
MAX_MAILBOX_BYTES = 16 * 1024
MAX_CHILD_LINE_BYTES = 1024 * 1024
MAX_OUTPUTS = 6
MAX_IMAGES = 4
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

class Refusal(RuntimeError):
    pass

class MailboxRefusal(Refusal):
    pass

class UnexpectedMailboxFile(Refusal):
    pass

class ChildResponseTimeout(Refusal):
    pass


_CLEAN_TERMINAL_STATUSES = frozenset({
    "IDLE_TIMEOUT", "PHASE_DEADLINE_TIMEOUT", "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE", "CANCELLED",
})


def _cleanup_verified(cleanup: dict[str, Any]) -> bool:
    receipt = cleanup.get("release_receipt")
    return (cleanup.get("stdin_eof_sent") is True and
            cleanup.get("termination") == "GRACEFUL_EOF" and
            type(cleanup.get("child_exit_code")) is int and cleanup.get("child_exit_code") == 0 and
            not cleanup.get("cleanup_errors") and type(receipt) is dict and
            receipt.get("status") == "SESSION_RELEASED" and receipt.get("session_unlocked") is True)


def _terminal_status(protocol_status: str, cleanup: dict[str, Any]) -> str:
    if protocol_status in _CLEAN_TERMINAL_STATUSES:
        return protocol_status if _cleanup_verified(cleanup) else "CLEANUP_FAILED"
    if cleanup.get("termination") == "NO_CHILD" and not cleanup.get("cleanup_errors"):
        return protocol_status
    if cleanup.get("cleanup_errors") or not _cleanup_verified(cleanup):
        return "CLEANUP_FAILED"
    return protocol_status

@dataclass(frozen=True)
class Limits:
    startup_timeout_s: float = 45.0
    idle_timeout_s: float = 300.0
    total_timeout_s: float = 900.0
    response_timeout_s: float = 25.0
    release_grace_s: float = 5.0
    poll_interval_s: float = 0.05

    def __post_init__(self) -> None:
        values = (self.startup_timeout_s, self.idle_timeout_s, self.total_timeout_s,
                  self.response_timeout_s, self.release_grace_s, self.poll_interval_s)
        if any(type(value) not in (float, int) or not math.isfinite(value) or value <= 0 for value in values):
            raise ValueError("All supervisor lifetime limits must be positive numbers")
        if (self.total_timeout_s > 900 or self.idle_timeout_s > 300 or self.startup_timeout_s > 60 or
                self.response_timeout_s > 30 or self.release_grace_s > 10 or self.poll_interval_s > 1):
            raise ValueError("Supervisor lifetime limit exceeds the fixed bound")

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def reject_reparse(path: Path) -> None:
    """Reject symlinks and Windows reparse points in every existing component."""
    absolute = Path(os.path.abspath(path))
    for item in (absolute, *absolute.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
            raise Refusal(f"Reparse path refused: {item}")

def _regular_file(path: Path) -> os.stat_result:
    reject_reparse(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
        raise Refusal("Mailbox entry must be a regular non-reparse file")
    return info

def _canonical_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")

def _write_exclusive(path: Path, value: Any) -> None:
    reject_reparse(path)
    raw = _canonical_json(value)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        try:
            path.unlink()
        except OSError:
            pass
        raise

def _validate_attempt_identity(attempt: Path) -> dict[str, Any]:
    reject_reparse(attempt)
    if not attempt.is_dir():
        raise Refusal("Owned per-attempt directory is absent")
    bootstrap_path = attempt / "bootstrap.json"
    _regular_file(bootstrap_path)
    try:
        value = json.loads(bootstrap_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Refusal("Per-attempt bootstrap receipt is unreadable") from exc
    expected = {"schema": "herizon.persistent-stdin-supervisor.bootstrap.v1",
                "attempt_id": attempt.name, "run_root": str(attempt.parent.resolve()),
                "mailbox": str((attempt / "mailbox").resolve()),
                "child_cli": str(FIXED_CLI_PATH), "child_cli_sha256": FIXED_CLI_SHA256,
                "vm_uuid": EFI_UUID}
    if type(value) is not dict or any(value.get(key) != expected_value for key, expected_value in expected.items()):
        raise Refusal("Mailbox path is not bound to this fixed child attempt")
    reject_reparse(attempt / "mailbox")
    return value

def _is_sha256(value: Any) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None

def _int_pair(value: Any, *, screen: tuple[int, int] = SCREEN) -> bool:
    return (isinstance(value, list) and len(value) == 2 and
            all(type(item) is int for item in value) and
            0 <= value[0] < screen[0] and 0 <= value[1] < screen[1])

def _geometry_ok(value: Any) -> bool:
    required = {"screen", "checkbox", "continue", "cancel", "crop_box"}
    if type(value) is not dict or set(value) != required:
        return False
    if value.get("screen") != [SCREEN[0], SCREEN[1]]:
        return False
    if any(not _int_pair(value.get(key)) for key in ("checkbox", "continue", "cancel")):
        return False
    crop = value.get("crop_box")
    return (isinstance(crop, list) and len(crop) == 4 and
            all(type(item) is int for item in crop) and crop == [854, 516, 875, 538])

def validate_phase_message(message: Any, sequence: int) -> str:
    if type(sequence) is not int or not 1 <= sequence <= 3:
            raise MailboxRefusal("Mailbox sequence is outside the three-phase bound")
    if type(message) is not dict or type(message.get("phase")) is not str:
        raise MailboxRefusal("Mailbox phase must be a JSON object with a phase string")
    phase = message["phase"]
    if sequence == 1:
        if phase != "request" or set(message) != {"phase"}:
            raise MailboxRefusal("First message must be the exact fixed request phase")
    elif sequence == 2:
        expected = {"phase", "frame_sha256", "observed_ns", "review_point", "target", "root_id"}
        if phase != "result-attestation" or set(message) != expected:
            raise MailboxRefusal("Second message must be the exact result attestation")
        if (not _is_sha256(message["frame_sha256"]) or type(message["observed_ns"]) is not int or
                message["observed_ns"] <= 0 or not _int_pair(message["review_point"]) or
                message["target"] != TARGET or message["root_id"] != ROOT_ID):
            raise MailboxRefusal("Result attestation fields or geometry are invalid")
    else:
        if phase == "review-attestation":
            expected = {"phase", "frame_sha256", "observed_ns", "target", "root_id",
                        "read_only", "checkbox_unchecked", "effect", "geometry"}
            if set(message) != expected:
                raise MailboxRefusal("Review attestation contains missing or overbroad fields")
            if (not _is_sha256(message["frame_sha256"]) or type(message["observed_ns"]) is not int or
                    message["observed_ns"] <= 0 or message["target"] != TARGET or
                    message["root_id"] != ROOT_ID or message["read_only"] is not True or
                    message["checkbox_unchecked"] is not True or message["effect"] != EFFECT or
                    not _geometry_ok(message["geometry"])):
                raise MailboxRefusal("Review attestation must prove the exact read-only, unchecked, current geometry")
        elif phase == "cancel":
            expected = {"phase", "frame_sha256", "point", "geometry"}
            if set(message) != expected or not _is_sha256(message["frame_sha256"]):
                raise MailboxRefusal("Cancel message contains missing or overbroad fields")
            if not _int_pair(message["point"]) or not _geometry_ok(message["geometry"]):
                raise MailboxRefusal("Cancel geometry is invalid")
            if message["point"] != message["geometry"]["cancel"]:
                raise MailboxRefusal("Cancel point must match its current-frame geometry")
        else:
            raise MailboxRefusal("Third message must be review-attestation or bounded cancel")
    return phase

def write_phase_file(attempt_dir: Path | str, sequence: int, message: Any) -> Path:
    """Create one exclusive JSON mailbox file; never writes to a process stdin."""
    attempt = Path(attempt_dir)
    validate_phase_message(message, sequence)
    _validate_attempt_identity(attempt)
    mailbox = attempt / "mailbox"
    if not mailbox.is_dir():
        raise Refusal("Exact per-attempt mailbox directory is absent")
    path = mailbox / f"{sequence:03d}.json"
    raw = _canonical_json(message)
    if len(raw) > MAX_MAILBOX_BYTES:
        raise Refusal("Phase JSON exceeds the fixed mailbox size bound")
    _write_exclusive(path, message)
    return path

def validate_attestation_frame(message: dict[str, Any], latest_frame: dict[str, Any], expected_phase: str) -> None:
    """Bind an attestation file to the immediately preceding CLI frame receipt."""
    if expected_phase not in {"request-result", "review-dialog"}:
        raise Refusal("Unknown attestation frame phase")
    phase = message.get("phase")
    time_matches = (phase == "cancel" and expected_phase == "review-dialog") or (
        type(message.get("observed_ns")) is int and
        message.get("observed_ns") == latest_frame.get("captured_monotonic_ns"))
    if (latest_frame.get("phase") != expected_phase or not _is_sha256(latest_frame.get("sha256")) or
            message.get("frame_sha256") != latest_frame.get("sha256") or not time_matches):
        raise MailboxRefusal("Attestation does not match the immediately preceding captured frame")
    if expected_phase == "request-result" and message.get("phase") != "result-attestation":
        raise MailboxRefusal("Result attestation phase does not match its frame")
    if expected_phase == "review-dialog" and message.get("phase") not in {"review-attestation", "cancel"}:
        raise MailboxRefusal("Review attestation phase does not match its frame")

def _read_stable_message(path: Path, timeout_s: float, poll_s: float) -> tuple[bytes, os.stat_result]:
    deadline = time.monotonic() + timeout_s
    previous: tuple[int, int] | None = None
    while time.monotonic() < deadline:
        first = _regular_file(path)
        signature = (first.st_size, first.st_mtime_ns)
        if first.st_size > MAX_MAILBOX_BYTES:
                raise MailboxRefusal("Mailbox file exceeds the fixed size bound")
        if previous == signature:
            flags = os.O_RDONLY
            if hasattr(os, "O_BINARY"):
                flags |= os.O_BINARY
            fd = os.open(path, flags)
            try:
                opened = os.fstat(fd)
                if not stat.S_ISREG(opened.st_mode) or (opened.st_size, opened.st_mtime_ns) != signature:
                    raise MailboxRefusal("Mailbox file changed while opening")
                with os.fdopen(fd, "rb") as stream:
                    raw = stream.read(MAX_MAILBOX_BYTES + 1)
                after = _regular_file(path)
                if len(raw) > MAX_MAILBOX_BYTES or (after.st_size, after.st_mtime_ns) != signature:
                    raise MailboxRefusal("Mailbox file changed while being read")
                return raw, after
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
        previous = signature
        time.sleep(min(poll_s, max(0.0, deadline - time.monotonic())))
    raise MailboxRefusal("Mailbox file did not become stable before its deadline")

def _read_child_lines(stream: Any, out_queue: queue.Queue, max_bytes: int) -> None:
    try:
        while True:
            line = stream.readline(max_bytes + 1)
            if not line:
                out_queue.put(("eof", None))
                return
            if len(line) > max_bytes or not line.endswith(b"\n"):
                out_queue.put(("overflow", None))
                return
            out_queue.put(("line", line.rstrip(b"\r\n")))
    except BaseException as exc:
        out_queue.put(("reader-error", type(exc).__name__))

def _safe_image_reference(value: dict[str, Any], image_root: Path) -> dict[str, str] | None:
    path_text, expected = value.get("path"), value.get("sha256")
    if type(path_text) is not str or not path_text.casefold().endswith(".png"):
        return None
    if not _is_sha256(expected):
        raise Refusal("Child image reference lacks a canonical SHA-256")
    path = Path(path_text)
    reject_reparse(path)
    resolved_root = image_root.resolve(strict=True)
    resolved_path = path.resolve(strict=True)
    if not resolved_path.is_relative_to(resolved_root):
        raise Refusal("Child image escaped the fixed candidate evidence root")
    info = resolved_path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise Refusal("Child image is not a regular file")
    actual = sha256_file(resolved_path)
    if actual != expected:
        raise Refusal("Child image hash differs from its phase receipt")
    return {"path": str(resolved_path), "sha256": actual}

def _collect_images(value: Any, image_root: Path) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    if isinstance(value, dict):
        image = _safe_image_reference(value, image_root)
        if image is not None:
            found.append(image)
        for child in value.values():
            found.extend(_collect_images(child, image_root))
    elif isinstance(value, list):
        for child in value:
            found.extend(_collect_images(child, image_root))
    return found

def _verify_prepared(value: dict[str, Any], image_root: Path) -> None:
    if value.get("status") != "PREPARED_NO_GUEST_INPUT" or value.get("vm_uuid") != EFI_UUID:
        raise Refusal("Fixed CLI did not prepare the exact EFI session")
    frame = value.get("initial_frame")
    if type(frame) is not dict or len(_collect_images(frame, image_root)) != 1:
        raise Refusal("Prepared response lacks one current pinned-root frame")

def _response_phase(value: dict[str, Any], expected: str, image_root: Path) -> tuple[int, int]:
    if value.get("status") != "FRAME_READY_FOR_MANUAL_INSPECTION" or value.get("phase") != expected:
        raise Refusal("Fixed CLI refused or returned an unexpected protocol phase")
    if len(_collect_images(value, image_root)) != 1:
        raise Refusal("Frame response lacks exactly one hash-verified current image")
    captured = value.get("captured_monotonic_ns")
    origin = value.get("origin_enter_start_monotonic_ns")
    deadline = value.get("proposal_deadline_monotonic_ns")
    if type(captured) is not int or captured <= 0 or type(origin) is not int or origin <= 0:
        raise Refusal("Frame response lacks monotonic capture/origin evidence")
    if type(deadline) is not int or deadline != origin + PROPOSAL_NS:
        raise Refusal("Frame response changed the fixed 60-second proposal deadline")
    if captured < origin:
        raise Refusal("Frame response predates the measured request origin")
    return origin, deadline

def _check_send_window(phase: str, origin: int | None, deadline: int | None, now: int) -> None:
    if phase == "request":
        if origin is not None or deadline is not None:
            raise Refusal("The fixed request can only be the first input")
        return
    if origin is None or deadline != origin + PROPOSAL_NS:
        raise Refusal("Post-request phase lacks the original request timing origin")
    elapsed = now - origin
    proposal_left = deadline - now
    hard_left = HARD_DEADLINE_NS - elapsed
    if phase == "result-attestation":
        if elapsed < 0 or elapsed >= CHECKBOX_CUTOFF_NS or proposal_left <= 0:
            raise Refusal("Review action is outside the fixed 30-second/proposal window")
    elif phase == "review-attestation":
        if (elapsed < 0 or elapsed >= CHECKBOX_CUTOFF_NS or elapsed >= CONTINUE_CUTOFF_NS or
                proposal_left < MIN_CONTINUE_MARGIN_NS or hard_left < MIN_CONTINUE_MARGIN_NS or now >= deadline):
            raise Refusal("Consent action does not preserve the original cutoffs and 16-second margin")
    elif phase == "cancel":
        if elapsed < 0 or elapsed >= HARD_DEADLINE_NS or min(proposal_left, hard_left) <= CANCEL_RESERVE_NS:
            raise Refusal("Cancel is outside the original bounded 10-second reserve")
    else:
        raise Refusal("Unknown fixed phase")

def spawn_fixed_child() -> subprocess.Popen:
    """Spawn only the pinned CLI; no shell, extra args, or caller-selected command."""
    _preflight_fixed_sources()
    if os.name != "nt":
        raise Refusal("The pinned VirtualBox QA CLI is Windows-only")
    argv = [sys.executable, "-B", str(FIXED_CLI_PATH), "--live-input", "--confirm-vm-uuid", EFI_UUID]
    return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, shell=False, cwd=str(FIXED_CLI_PATH.parent),
                            bufsize=0, creationflags=CREATE_NO_WINDOW)

def _verify_pinned_sources() -> None:
    pinned = ((FIXED_CLI_PATH, FIXED_CLI_SHA256), (FIXED_OPERATOR_PATH, FIXED_OPERATOR_SHA256), *PINNED_HELPERS)
    for path, expected in pinned:
        reject_reparse(path)
        if not path.is_file() or sha256_file(path) != expected:
            raise Refusal(f"Pinned source or helper mismatch: {path.name}")

def _preflight_fixed_sources() -> None:
    _verify_pinned_sources()
    for parent in REQUIRED_OUTPUT_PARENTS:
        reject_reparse(parent)
        if not parent.is_dir():
            raise Refusal(f"Required evidence parent is absent: {parent}")
    for output in FIXED_OUTPUTS:
        reject_reparse(output)
        if output.exists():
            raise Refusal(f"Fixed candidate evidence output is already claimed: {output}")

class PersistentStdinSupervisor:
    def __init__(self, *, run_root: Path | str, attempt_id: str,
                 spawn_child: Callable[..., Any] = None, image_root: Path | str = FIXED_IMAGE_ROOT,
                 limits: Limits = Limits(), completion_path: Path | str = FIXED_COMPLETION_PATH):
        if type(attempt_id) is not str or re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", attempt_id) is None:
            raise Refusal("Attempt id must be a bounded lowercase slug")
        self.run_root = Path(run_root)
        self.attempt_id = attempt_id
        self.attempt_dir = self.run_root / attempt_id
        self.spawn_child = spawn_child or (lambda **_kwargs: spawn_fixed_child())
        self.image_root = Path(image_root)
        self.completion_path = Path(completion_path)
        self.limits = limits
        self.events_path = self.attempt_dir / "events.jsonl"
        self.mailbox = self.attempt_dir / "mailbox"
        self.receipts = self.attempt_dir / "receipts"
        self._events_lock = threading.Lock()
        self._outputs: list[dict[str, Any]] = []
        self._images: list[dict[str, str]] = []
        self._inputs_forwarded = 0
        self._child = None
        self._reader_thread = None
        self._reader_queue: queue.Queue = queue.Queue(maxsize=16)
        self._stdin_closed = False
        self._started_ns = 0
        self._origin_ns: int | None = None
        self._deadline_ns: int | None = None
        self._owns_attempt_dir = False

    def _event(self, name: str, **details: Any) -> None:
        if not self._owns_attempt_dir:
            return
        event = {"observed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "monotonic_ns": time.monotonic_ns(), "event": name, **details}
        with self._events_lock:
            with self.events_path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                stream.flush()

    def _verify_completion(self, response: dict[str, Any]) -> None:
        """Bind completion credit to the one fixed, hash-verified CLI receipt."""
        if response.get("status") != "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE":
            raise Refusal("Fixed CLI did not report the bounded consent sequence")
        try:
            path = Path(response["completion_path"])
            expected_sha = response["completion_sha256"]
        except (KeyError, TypeError) as exc:
            raise Refusal("Completion response omitted its pinned receipt") from exc
        if path.resolve() != self.completion_path.resolve() or not _is_sha256(expected_sha):
            raise Refusal("Completion receipt path or digest differs from the fixed output")
        _regular_file(path)
        if sha256_file(path) != expected_sha:
            raise Refusal("Completion receipt digest mismatch")
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise Refusal("Completion receipt is not readable JSON") from exc
        origin, deadline = self._origin_ns, self._deadline_ns
        fields = ("origin_enter_start_monotonic_ns", "proposal_deadline_ns",
                  "checkbox_verified_monotonic_ns", "continue_click_end_monotonic_ns",
                  "elapsed_ns", "completion_elapsed_ns")
        if (not isinstance(receipt, dict) or receipt.get("schema") != "herizon.qa-paired-consent-sequence.v1" or
                receipt.get("status") != "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE" or
                receipt.get("vm_uuid") != EFI_UUID or receipt.get("binding_sha256") != FIXED_BINDING_SHA256 or
                receipt.get("action_effect") != "NOT_CHECKED" or
                receipt.get("host_mouse_api_used") is not False or receipt.get("machine_settings_changed") is not False or
                any(type(receipt.get(key)) is not int for key in fields)):
            raise Refusal("Completion receipt identity, effect, or timing fields are invalid")
        checkbox = receipt["checkbox_verified_monotonic_ns"]
        continue_end = receipt["continue_click_end_monotonic_ns"]
        elapsed, completed = receipt["elapsed_ns"], receipt["completion_elapsed_ns"]
        if (origin is None or deadline is None or receipt["origin_enter_start_monotonic_ns"] != origin or
                receipt["proposal_deadline_ns"] != deadline or checkbox < origin or
                checkbox - origin >= CHECKBOX_CUTOFF_NS or continue_end < checkbox or
                continue_end - origin >= CONTINUE_CUTOFF_NS or elapsed != continue_end - origin or
                completed < elapsed or completed >= HARD_DEADLINE_NS or origin + completed >= deadline):
            raise Refusal("Completion receipt violates the fixed consent timing window")

    def _setup(self) -> None:
        reject_reparse(self.run_root)
        self.run_root.mkdir(parents=True, exist_ok=True)
        reject_reparse(self.run_root)
        self.attempt_dir.mkdir(parents=False, exist_ok=False)
        self._owns_attempt_dir = True
        for directory in (self.mailbox, self.receipts, self.receipts / "inputs",
                          self.receipts / "outputs", self.attempt_dir / "images"):
            directory.mkdir(parents=False, exist_ok=False)
        _write_exclusive(self.attempt_dir / "bootstrap.json", {
            "schema": "herizon.persistent-stdin-supervisor.bootstrap.v1",
            "attempt_id": self.attempt_id, "run_root": str(self.run_root.resolve()),
            "status": "STARTING_FIXED_CHILD",
            "mailbox": str(self.mailbox.resolve()), "child_cli": str(FIXED_CLI_PATH),
            "child_cli_sha256": FIXED_CLI_SHA256, "vm_uuid": EFI_UUID,
            "reads_supervisor_stdin": False,
        })

    def _next_child_output(self, deadline_ns: int) -> dict[str, Any]:
        while time.monotonic_ns() < deadline_ns:
            remaining = max(0.001, min(0.1, (deadline_ns - time.monotonic_ns()) / 1_000_000_000))
            try:
                kind, payload = self._reader_queue.get(timeout=remaining)
            except queue.Empty:
                if self._child.poll() is not None:
                    raise Refusal("Fixed child exited before its next protocol response")
                continue
            if kind == "overflow":
                raise Refusal("Fixed child stdout exceeded the bounded line size")
            if kind == "reader-error":
                raise Refusal(f"Fixed child stdout reader failed: {payload}")
            if kind == "eof":
                raise Refusal("Fixed child closed stdout before a protocol response")
            try:
                value = json.loads(payload.decode("utf-8", errors="strict"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise Refusal("Fixed child emitted a non-JSON stdout line") from exc
            if type(value) is not dict:
                raise Refusal("Fixed child output must be one JSON object per line")
            if len(self._outputs) >= MAX_OUTPUTS:
                raise Refusal("Fixed child output count exceeded its bound")
            index = len(self._outputs) + 1
            _write_exclusive(self.receipts / "outputs" / f"{index:03d}.json", value)
            images = _collect_images(value, self.image_root)
            if len(self._images) + len(images) > MAX_IMAGES:
                raise Refusal("Fixed child image count exceeded its bound")
            self._images.extend(images)
            self._outputs.append(value)
            self._event("child-output", output_index=index, child_output=value, verified_images=images)
            return value
        raise ChildResponseTimeout("Fixed child protocol response timed out")

    def _expected_message(self, sequence: int, deadline_ns: int, total_deadline_ns: int) -> tuple[dict[str, Any], Path]:
        while time.monotonic_ns() < min(deadline_ns, total_deadline_ns):
            _validate_attempt_identity(self.attempt_dir)
            entries = list(self.mailbox.iterdir())
            expected = self.mailbox / f"{sequence:03d}.json"
            unexpected = [entry for entry in entries if entry != expected]
            if unexpected:
                raise UnexpectedMailboxFile("Unexpected, duplicate, or out-of-order mailbox file")
            if expected.exists():
                raw, _ = _read_stable_message(expected, timeout_s=min(2.0, self.limits.idle_timeout_s),
                                              poll_s=self.limits.poll_interval_s)
                try:
                    value = json.loads(raw.decode("utf-8", errors="strict"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise MailboxRefusal("Mailbox JSON is malformed") from exc
                phase = validate_phase_message(value, sequence)
                if sequence == 1:
                    if phase != "request":
                        raise MailboxRefusal("First mailbox phase is not the one fixed request")
                elif sequence == 2 and phase != "result-attestation":
                    raise MailboxRefusal("Second mailbox phase must be result-attestation")
                accepted = self.receipts / "inputs" / f"{sequence:03d}.json"
                if accepted.exists():
                    raise UnexpectedMailboxFile("Input receipt already exists; duplicate message refused")
                reject_reparse(accepted)
                os.rename(expected, accepted)
                moved_raw, _ = _read_stable_message(accepted, timeout_s=min(2.0, self.limits.idle_timeout_s),
                                                    poll_s=self.limits.poll_interval_s)
                if len(moved_raw) > MAX_MAILBOX_BYTES or hashlib.sha256(moved_raw).digest() != hashlib.sha256(raw).digest():
                    raise MailboxRefusal("Mailbox bytes changed between stable read and exclusive receipt move")
                return value, accepted
            time.sleep(self.limits.poll_interval_s)
        if time.monotonic_ns() >= total_deadline_ns:
            raise Refusal("Total supervisor lifetime reached its fixed bound")
        raise TimeoutError("Bounded mailbox idle deadline elapsed")

    def _await_response_deadline(self, phase: str, before_ns: int) -> int:
        if phase == "request":
            return before_ns + int(self.limits.response_timeout_s * 1_000_000_000)
        assert self._origin_ns is not None
        if phase == "result-attestation":
            return self._origin_ns + CHECKBOX_CUTOFF_NS
        if phase == "review-attestation" or phase == "cancel":
            return self._origin_ns + HARD_DEADLINE_NS
        raise Refusal("Unknown phase response deadline")

    def _close_child(self) -> dict[str, Any]:
        if self._child is None:
            return {"stdin_eof_sent": False, "child_exit_code": None, "termination": "NO_CHILD"}
        cleanup_errors: list[dict[str, str]] = []
        if not self._stdin_closed:
            try:
                if self._child.stdin is not None:
                    self._child.stdin.close()
                self._stdin_closed = True
                self._event("child-stdin-eof")
            except (BrokenPipeError, OSError) as exc:
                self._stdin_closed = True
                cleanup_errors.append({"operation": "stdin_eof", "error_type": type(exc).__name__,
                                       "detail": str(exc)})
                self._event("child-stdin-close-error", error_type=type(exc).__name__)
        termination = "GRACEFUL_EOF"
        try:
            self._child.wait(timeout=self.limits.release_grace_s)
        except subprocess.TimeoutExpired:
            termination = "OWNED_CHILD_TERMINATE"
            self._event("owned-child-terminate")
            self._child.terminate()
            try:
                self._child.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                termination = "OWNED_CHILD_KILL"
                self._event("owned-child-kill")
                self._child.kill()
                self._child.wait(timeout=1.0)
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=1.0)
            try:
                self._drain_final_output()
            except Exception as exc:
                cleanup_errors.append({"operation": "final_output_drain", "error_type": type(exc).__name__,
                                       "detail": str(exc)})
                self._event("cleanup-error", operation="final_output_drain", error_type=type(exc).__name__)
        release_path = self.image_root / "release-receipt.json"
        release = None
        if release_path.is_file():
            try:
                reject_reparse(release_path)
                release = json.loads(release_path.read_text(encoding="utf-8"))
            except Exception as exc:
                release = {"status": "RELEASE_RECEIPT_UNREADABLE"}
                cleanup_errors.append({"operation": "release_receipt_read", "error_type": type(exc).__name__,
                                       "detail": str(exc)})
                self._event("cleanup-error", operation="release_receipt_read", error_type=type(exc).__name__)
        return {"stdin_eof_sent": True, "child_exit_code": self._child.returncode,
                "termination": termination, "release_receipt_path": str(release_path),
                "release_receipt": release, "cleanup_errors": cleanup_errors}

    def _drain_final_output(self) -> None:
        while True:
            try:
                kind, payload = self._reader_queue.get_nowait()
            except queue.Empty:
                return
            if kind != "line":
                continue
            try:
                value = json.loads(payload.decode("utf-8", errors="strict"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._event("child-final-non-json-output")
                continue
            if type(value) is dict and len(self._outputs) < MAX_OUTPUTS:
                index = len(self._outputs) + 1
                _write_exclusive(self.receipts / "outputs" / f"{index:03d}.json", value)
                images = _collect_images(value, self.image_root)
                self._images.extend(images)
                self._outputs.append(value)
                self._event("child-output", output_index=index, child_output=value, verified_images=images)

    def _save_result(self, protocol_status: str, detail: str | None, cleanup: dict[str, Any]) -> dict[str, Any]:
        result = {"schema": "herizon.persistent-stdin-supervisor.result.v1", "attempt_id": self.attempt_id,
                  "status": _terminal_status(protocol_status, cleanup), "protocol_status": protocol_status,
                  "detail": detail, "inputs_forwarded": self._inputs_forwarded,
                  "origin_enter_start_monotonic_ns": self._origin_ns,
                  "proposal_deadline_monotonic_ns": self._deadline_ns,
                  "child_outputs": self._outputs, "verified_images": self._images,
                  "cleanup": cleanup, "installed_acceptance": "NOT_CHECKED"}
        if self._owns_attempt_dir:
            _write_exclusive(self.attempt_dir / "result.json", result)
        return result

    def run(self) -> dict[str, Any]:
        status, detail = "SUPERVISOR_REFUSED", None
        cleanup: dict[str, Any] = {"stdin_eof_sent": False, "child_exit_code": None, "termination": "NO_CHILD"}
        self._started_ns = time.monotonic_ns()
        total_deadline_ns = self._started_ns + int(self.limits.total_timeout_s * 1_000_000_000)
        try:
            self._setup()
            self._event("supervisor-start", attempt_id=self.attempt_id, reads_supervisor_stdin=False)
            self._child = self.spawn_child(stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, shell=False, bufsize=0)
            if self._child.stdin is None or self._child.stdout is None:
                raise Refusal("Fixed child pipes were not established")
            self._reader_thread = threading.Thread(target=_read_child_lines,
                args=(self._child.stdout, self._reader_queue, MAX_CHILD_LINE_BYTES), daemon=True)
            self._reader_thread.start()
            first_deadline = min(total_deadline_ns,
                                 time.monotonic_ns() + int(self.limits.startup_timeout_s * 1_000_000_000))
            prepared = self._next_child_output(first_deadline)
            _verify_prepared(prepared, self.image_root)
            _verify_pinned_sources()
            self._event("prepared", child_output=prepared)
            status = "WAITING_FOR_FIXED_REQUEST"
            sequence = 1
            while True:
                now = time.monotonic_ns()
                if now >= total_deadline_ns:
                    raise Refusal("Total supervisor lifetime reached its fixed bound")
                if sequence == 1:
                    message_deadline = min(total_deadline_ns,
                        now + int(self.limits.idle_timeout_s * 1_000_000_000))
                elif sequence == 2:
                    assert self._origin_ns is not None
                    message_deadline = min(total_deadline_ns, self._origin_ns + CHECKBOX_CUTOFF_NS,
                        now + int(self.limits.idle_timeout_s * 1_000_000_000))
                else:
                    assert self._origin_ns is not None
                    # The user may attest Review by 30s or cancel before the fixed 10s reserve.
                    message_deadline = min(total_deadline_ns,
                        self._origin_ns + HARD_DEADLINE_NS - CANCEL_RESERVE_NS,
                        now + int(self.limits.idle_timeout_s * 1_000_000_000))
                try:
                    message, receipt_path = self._expected_message(sequence, message_deadline, total_deadline_ns)
                except TimeoutError:
                    status = "IDLE_TIMEOUT" if sequence == 1 else "PHASE_DEADLINE_TIMEOUT"
                    detail = "No exclusive, valid phase file arrived before the fixed deadline"
                    self._event("mailbox-timeout", sequence=sequence)
                    break
                except UnexpectedMailboxFile as exc:
                    status = "UNEXPECTED_MAILBOX_FILE"
                    detail = str(exc)
                    self._event("mailbox-refused", sequence=sequence, error_type=type(exc).__name__)
                    break
                except MailboxRefusal as exc:
                    status = "INVALID_MAILBOX_MESSAGE"
                    detail = str(exc)
                    self._event("mailbox-refused", sequence=sequence, error_type=type(exc).__name__)
                    break
                phase = message["phase"]
                now = time.monotonic_ns()
                try:
                    if phase == "result-attestation":
                        validate_attestation_frame(message, self._outputs[-1], "request-result")
                    elif phase in {"review-attestation", "cancel"}:
                        validate_attestation_frame(message, self._outputs[-1], "review-dialog")
                    if self._inputs_forwarded == 0:
                        # Recheck after human frame review but before the timer-starting request phase.
                        _verify_pinned_sources()
                    _check_send_window(phase, self._origin_ns, self._deadline_ns, now)
                except MailboxRefusal as exc:
                    status = "INVALID_MAILBOX_MESSAGE"
                    detail = str(exc)
                    self._event("mailbox-refused", sequence=sequence, error_type=type(exc).__name__)
                    break
                except Refusal as exc:
                    status = "PHASE_TIMING_REFUSED"
                    detail = str(exc)
                    self._event("phase-timing-refused", sequence=sequence, phase=phase)
                    break
                serialized = _canonical_json(message)
                if len(serialized) > MAX_MAILBOX_BYTES:
                    raise Refusal("Phase exceeds the fixed input size limit")
                self._event("phase-forward", sequence=sequence, phase=phase,
                            input_receipt_path=str(receipt_path), input_sha256=hashlib.sha256(serialized).hexdigest())
                self._child.stdin.write(serialized)
                self._child.stdin.flush()
                self._inputs_forwarded += 1
                response_deadline = min(total_deadline_ns, self._await_response_deadline(phase, now))
                response = self._next_child_output(response_deadline)
                if response.get("status") in {"REFUSED_OR_FAILED", "PREPARE_REFUSED", "REFUSED"}:
                    status = "CHILD_REFUSED"
                    detail = response.get("error_type", "fixed CLI refusal")
                    self._event("child-refusal", response=response)
                    break
                if phase == "request":
                    self._origin_ns, self._deadline_ns = _response_phase(response, "request-result", self.image_root)
                    status = "WAITING_FOR_RESULT_ATTESTATION"
                    sequence = 2
                elif phase == "result-attestation":
                    origin, deadline = _response_phase(response, "review-dialog", self.image_root)
                    if origin != self._origin_ns or deadline != self._deadline_ns:
                        raise Refusal("Fixed CLI changed the original timing window")
                    status = "WAITING_FOR_REVIEW_ATTESTATION_OR_CANCEL"
                    sequence = 3
                elif phase == "review-attestation":
                    try:
                        self._verify_completion(response)
                    except Refusal as exc:
                        status = "COMPLETION_RECEIPT_REFUSED"
                        detail = str(exc)
                        self._event("completion-receipt-refused", error_type=type(exc).__name__)
                        break
                    status = "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE"
                    break
                elif phase == "cancel":
                    origin, deadline = _response_phase(response, "cancel-after", self.image_root)
                    if origin != self._origin_ns or deadline != self._deadline_ns:
                        raise Refusal("Fixed CLI changed timing after observed Cancel")
                    status = "CANCELLED"
                    break
        except ChildResponseTimeout as exc:
            status = "STARTUP_TIMEOUT" if self._inputs_forwarded == 0 else "CHILD_RESPONSE_TIMEOUT"
            detail = str(exc)
            self._event("child-response-timeout", inputs_forwarded=self._inputs_forwarded)
        except Exception as exc:
            detail = type(exc).__name__
            self._event("supervisor-refusal", error_type=type(exc).__name__)
        finally:
            try:
                cleanup = self._close_child()
            except Exception as exc:
                cleanup = {"stdin_eof_sent": self._stdin_closed, "child_exit_code":
                           self._child.returncode if self._child is not None else None,
                           "termination": "CLEANUP_ERROR", "release_receipt": None,
                           "cleanup_errors": [{"operation": "close_child", "error_type": type(exc).__name__,
                                               "detail": str(exc)}]}
                self._event("cleanup-error", operation="close_child", error_type=type(exc).__name__)
        return self._save_result(status, detail, cleanup)

def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pinned fixed-phase EFI mailbox supervisor; never reads stdin.")
    parser.add_argument("--attempt-id", required=True, help="Unique lowercase per-attempt mailbox id")
    args = parser.parse_args(argv)
    supervisor = PersistentStdinSupervisor(run_root=RUN_ROOT, attempt_id=args.attempt_id)
    result = supervisor.run()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
    return 0 if result["status"] in {"IDLE_TIMEOUT", "PHASE_DEADLINE_TIMEOUT",
        "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE", "CANCELLED"} else 2

if __name__ == "__main__":
    raise SystemExit(_main())
