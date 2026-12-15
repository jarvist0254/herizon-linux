from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import sys
import time

mode = os.environ.get("FAKE_CHILD_MODE", "normal")
artifact_root = Path(os.environ["FAKE_CHILD_ARTIFACTS"])
seen_path = Path(os.environ["FAKE_CHILD_SEEN"])
artifact_root.mkdir(parents=True, exist_ok=True)

def frame(label):
    path = artifact_root / f"{label}.png"
    raw = ("fake-png:" + label).encode("utf-8")
    path.write_bytes(raw)
    return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "captured_ns": time.monotonic_ns()}

def emit(value):
    print(json.dumps(value, separators=(",", ":")), flush=True)

if mode == "startup-delay":
    time.sleep(0.3)
initial = frame("initial")
emit({"status": "PREPARED_NO_GUEST_INPUT", "vm_uuid": "3de63cda-1b09-46b6-bd31-2b21bb49cfa3", "initial_frame": initial})
origin = None
for raw in sys.stdin.buffer:
    try:
        message = json.loads(raw)
    except Exception:
        emit({"status": "FAKE_BAD_INPUT"})
        continue
    with seen_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(message, sort_keys=True) + "\n")
    if mode == "refuse":
        emit({"status": "REFUSED_OR_FAILED", "error_type": "Refusal"})
        continue
    if mode == "never-reply":
        continue
    if message.get("phase") == "request":
        origin = time.monotonic_ns()
        artifact = frame("request-result")
        emit({"status": "FRAME_READY_FOR_MANUAL_INSPECTION", "phase": "request-result", **artifact,
              "captured_monotonic_ns": artifact["captured_ns"], "origin_enter_start_monotonic_ns": origin,
              "proposal_deadline_monotonic_ns": origin + 60_000_000_000})
    elif message.get("phase") == "result-attestation":
        artifact = frame("review-dialog")
        emit({"status": "FRAME_READY_FOR_MANUAL_INSPECTION", "phase": "review-dialog", **artifact,
              "captured_monotonic_ns": artifact["captured_ns"], "origin_enter_start_monotonic_ns": origin,
              "proposal_deadline_monotonic_ns": origin + 60_000_000_000})
    elif message.get("phase") == "review-attestation":
        if mode == "bad-completion":
            emit({"status": "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE", "completion_path": str(artifact_root / "outside.json"),
                  "completion_sha256": "0" * 64, "action_effect": "NOT_CHECKED"})
        else:
            completion_path = artifact_root / "consent" / "COMPLETION.json"
            completion_path.parent.mkdir(parents=True, exist_ok=True)
            end = time.monotonic_ns()
            completion = {"schema": "herizon.qa-paired-consent-sequence.v1",
                "status": "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE", "vm_uuid": "3de63cda-1b09-46b6-bd31-2b21bb49cfa3",
                "binding_sha256": "58fa0864536f155b8b45bf322522910c7240a1aab0a0457bf5a5b7e83eae51a6",
                "origin_enter_start_monotonic_ns": origin, "proposal_deadline_ns": origin + 60_000_000_000,
                "checkbox_verified_monotonic_ns": end - 1, "continue_click_end_monotonic_ns": end,
                "elapsed_ns": end - origin, "completion_elapsed_ns": end - origin,
                "action_effect": "NOT_CHECKED", "host_mouse_api_used": False, "machine_settings_changed": False}
            completion_path.write_text(json.dumps(completion), encoding="utf-8")
            emit({"status": "CONSENT_SEQUENCE_COMPLETE_NOT_ACCEPTANCE", "completion_path": str(completion_path),
                  "completion_sha256": hashlib.sha256(completion_path.read_bytes()).hexdigest(),
                  "action_effect": "NOT_CHECKED", "protocol_receipt_path": str(artifact_root / "protocol.json")})
        break
    elif message.get("phase") == "cancel":
        artifact = frame("cancel-after")
        emit({"status": "FRAME_READY_FOR_MANUAL_INSPECTION", "phase": "cancel-after", **artifact,
              "captured_monotonic_ns": artifact["captured_ns"], "origin_enter_start_monotonic_ns": origin,
              "proposal_deadline_monotonic_ns": origin + 60_000_000_000})
        break
emit({"status": "FAKE_EOF", "seen": True})
if mode != "release-missing":
    unlocked = mode != "release-false"
    receipt_path = artifact_root / "release-receipt.json"
    if mode == "release-error":
        receipt_path.write_text("{invalid-json", encoding="utf-8")
    else:
        receipt_path.write_text(
            json.dumps({"status": "SESSION_RELEASED", "session_unlocked": unlocked}), encoding="utf-8")
if mode == "bad-final-image":
    bad_image = artifact_root / "final.png"
    bad_image.write_bytes(b"final-frame")
    emit({"status": "LATE_FRAME", "path": str(bad_image), "sha256": "0" * 64})
if mode == "exit-nonzero":
    sys.exit(7)
