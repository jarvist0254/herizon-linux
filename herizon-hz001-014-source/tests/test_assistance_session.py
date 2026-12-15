import json
import hashlib
import os
import re
import socket
import subprocess
import threading
from pathlib import Path

import pytest

from li.assistance_session import (SessionOwner, decode_owner_record, encode_owner_record,
                                   expected_session_token_from_env, service_matches_session, session_token)
from li.os_assistance_client import AssistanceClient
from li.os_assistance_protocol import ResponseEnvelope, encode_response


def _session_wrapper_functions(*names: str) -> str:
    source = (Path(__file__).resolve().parents[1] / "os_image/installed/herizon-assistance-session.sh").read_text()
    functions = []
    for name in names:
        match = re.search(rf"(?ms)^{re.escape(name)}\(\) \{{\n.*?^\}}$", source)
        if match:
            functions.append(match.group(0))
    # The real lifecycle functions run in Bash; only proc/systemd observations are
    # replaced below. The wrapper's normal entrypoint is never invoked.
    return "\n\n".join(functions)


@pytest.mark.skipif(os.name != "posix", reason="runs the real Bash lifecycle functions on Linux")
def test_dead_owner_stop_failure_preserves_marker_and_retries_until_inactive(tmp_path):
    owner_path = tmp_path / "core-owner"
    shell = _session_wrapper_functions("stop_core_for_owner", "unit_is_observed_inactive", "reap_dead_owner") + r'''
OWNER_PATH=$1
OWNER_TOKEN=$(printf 'a%.0s' {1..64})
OWNER_PID=1234
OWNER_START=5678
OWNER_INVOCATION=$(printf 'b%.0s' {1..32})
ACTIVE_STATE=active
STOP_CALLS=0
session_alive() { return 1; }
unit_is_active() { [[ $ACTIVE_STATE == active ]]; }
unit_active_state() { printf '%s\n' "$ACTIVE_STATE"; }
unit_instance_id() { printf '%s\n' "$OWNER_INVOCATION"; }
stop_core_if_owned() {
    [[ $1 == "$OWNER_INVOCATION" ]] || return 77
    ((STOP_CALLS += 1))
    if ((STOP_CALLS == 1)); then return 1; fi
    ACTIVE_STATE=inactive
    return 0
}
printf 'fixture-owner\n' > "$OWNER_PATH"
reap_dead_owner; first=$?
[[ $first -eq 1 && -e $OWNER_PATH && $ACTIVE_STATE == active && $STOP_CALLS -eq 1 ]] || exit 31
reap_dead_owner; second=$?
[[ $second -eq 0 && ! -e $OWNER_PATH && $ACTIVE_STATE == inactive && $STOP_CALLS -eq 2 ]] || exit 32
'''
    result = subprocess.run(["bash", "-c", shell, "bash", str(owner_path)], text=True, capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.mark.skipif(os.name != "posix", reason="runs the real Bash lifecycle functions on Linux")
def test_dead_owner_never_stops_an_unrelated_active_invocation(tmp_path):
    owner_path = tmp_path / "core-owner"
    shell = _session_wrapper_functions("stop_core_for_owner", "unit_is_observed_inactive", "reap_dead_owner") + r'''
OWNER_PATH=$1
OWNER_TOKEN=$(printf 'a%.0s' {1..64})
OWNER_PID=1234
OWNER_START=5678
OWNER_INVOCATION=$(printf 'b%.0s' {1..32})
ACTIVE_STATE=active
CURRENT_INVOCATION=$(printf 'c%.0s' {1..32})
STOP_CALLS=0
session_alive() { return 1; }
unit_is_active() { [[ $ACTIVE_STATE == active ]]; }
unit_active_state() { printf '%s\n' "$ACTIVE_STATE"; }
unit_instance_id() { printf '%s\n' "$CURRENT_INVOCATION"; }
running_core_matches_owner() { return 1; }
stop_core_if_owned() { ((STOP_CALLS += 1)); return 0; }
printf 'fixture-owner\n' > "$OWNER_PATH"
reap_dead_owner; result=$?
[[ $result -eq 1 && -e $OWNER_PATH && $ACTIVE_STATE == active && $STOP_CALLS -eq 0 ]] || exit 41
'''
    result = subprocess.run(["bash", "-c", shell, "bash", str(owner_path)], text=True, capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.mark.skipif(os.name != "posix", reason="runs the real Bash lifecycle functions on Linux")
def test_dead_owner_marker_is_kept_when_systemd_state_is_unknown(tmp_path):
    owner_path = tmp_path / "core-owner"
    shell = _session_wrapper_functions("unit_is_observed_inactive", "reap_dead_owner") + r'''
OWNER_PATH=$1
OWNER_PID=1234
OWNER_START=5678
OWNER_TOKEN=$(printf 'a%.0s' {1..64})
OWNER_INVOCATION=$(printf 'b%.0s' {1..32})
session_alive() { return 1; }
unit_is_active() { return 1; }
unit_active_state() { printf 'unknown\n'; return 1; }
printf 'fixture-owner\n' > "$OWNER_PATH"
reap_dead_owner; result=$?
[[ $result -eq 1 && -e $OWNER_PATH ]] || exit 51
'''
    result = subprocess.run(["bash", "-c", shell, "bash", str(owner_path)], text=True, capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr or result.stdout


def test_session_token_is_stable_opaque_and_bound_to_validated_session_and_display():
    token = session_token("c2", ":0.0")
    assert token == session_token("c2", ":0.0")
    assert len(token) == 64 and all(char in "0123456789abcdef" for char in token)
    assert "c2" not in token and ":0.0" not in token
    assert token != session_token("c3", ":0.0")
    assert token != session_token("c2", ":1.0")


def test_missing_or_invalid_default_environment_fails_closed_without_raising():
    unavailable = "0" * 64
    assert expected_session_token_from_env({}) == unavailable
    assert expected_session_token_from_env({"XDG_SESSION_ID": "c2"}) == unavailable
    assert expected_session_token_from_env({"XDG_SESSION_ID": "../bad", "DISPLAY": ":0"}) == unavailable
    assert expected_session_token_from_env({"XDG_SESSION_ID": "c2", "DISPLAY": "not-a-display"}) == unavailable
    assert expected_session_token_from_env({"XDG_SESSION_ID": "c2", "DISPLAY": ":0"}) == session_token("c2", ":0")


@pytest.mark.parametrize("session_id,display", [
    ("", ":0"), ("../c2", ":0"), ("c2\n", ":0"), ("x" * 65, ":0"),
    ("c2", ""), ("c2", ":0\n"), ("c2", "not-a-display"), ("c2", ":" + "9" * 40),
    ("c2", ":99999"),
])
def test_session_token_refuses_unbounded_or_malformed_identity(session_id, display):
    with pytest.raises(ValueError):
        session_token(session_id, display)


def test_owner_record_binds_session_identity_and_service_invocation():
    owner = SessionOwner(session_token("c2", ":0.0"), 481, 91342, "a" * 32)
    raw = encode_owner_record(owner)
    assert raw == f"v1 {owner.session_token} 481 91342 {'a' * 32}\n"
    assert decode_owner_record(raw) == owner
    with pytest.raises(ValueError):
        decode_owner_record(raw.replace("91342", "../91342"))
    with pytest.raises(ValueError):
        decode_owner_record(raw.replace("a" * 32, "b" * 31))


def _serve(runtime, payloads, *, accept_timeout=None):
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(runtime / "assistance.sock"))
    (runtime / "assistance.sock").chmod(0o600)
    server.listen(len(payloads))
    if accept_timeout is not None:
        server.settimeout(accept_timeout)
    received = []

    def worker():
        try:
            for payload in payloads:
                try:
                    connection, _ = server.accept()
                except socket.timeout:
                    return
                with connection:
                    line = bytearray()
                    while not line.endswith(b"\n"):
                        line.extend(connection.recv(8192))
                    request = json.loads(bytes(line))
                    received.append(request)
                    state = "complete" if request["operation"] in {"status", "cancel"} else "accepted"
                    response_payload = dict(payload)
                    if state == "accepted":
                        response_payload.update(accepted_at_monotonic_ms=1, deadline_ms=1000)
                    response = ResponseEnvelope(1, request["request_id"], state, response_payload, None)
                    connection.sendall(encode_response(response))
        finally:
            server.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return received, thread


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_affinity_mismatch_on_preflight_refuses_without_sending_requested_operation(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    received, thread = _serve(runtime, [{"session_token": "b" * 64}])

    result = AssistanceClient(runtime, expected_session_token="a" * 64).request(
        "explain", {"query": "status"}, {"client": "bubble", "root_ids": [], "shell": "none"},
    )

    thread.join(2)
    assert result["state"] == "unavailable"
    assert result["error"]["code"] == "session_affinity_unavailable"
    assert [request["operation"] for request in received] == ["status"]
    expected_probe = "s-" + "a" * 16 + "-" + hashlib.sha256(("affinity-probe-" + "a" * 32).encode("ascii")).hexdigest()[:40]
    assert received[0]["request_id"] == expected_probe


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_expected_affinity_requires_metadata_on_status_before_work(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    received, thread = _serve(runtime, [{}])

    result = AssistanceClient(runtime, expected_session_token="a" * 64).request(
        "explain", {"query": "status"}, {"client": "bubble", "root_ids": [], "shell": "none"},
    )

    thread.join(2)
    assert result["state"] == "unavailable"
    assert [request["operation"] for request in received] == ["status"]


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_owner_recovery_probe_confirms_current_running_core_token(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    service_runtime = runtime / "herizon"
    service_runtime.mkdir(mode=0o700)
    token = "a" * 64
    received, thread = _serve(service_runtime, [{"session_token": token}])

    assert service_matches_session(runtime, token)

    thread.join(2)
    assert [request["operation"] for request in received] == ["status"]


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_owner_recovery_probe_fails_closed_on_foreign_core_token(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    service_runtime = runtime / "herizon"
    service_runtime.mkdir(mode=0o700)
    received, thread = _serve(service_runtime, [{"session_token": "b" * 64}])

    assert not service_matches_session(runtime, "a" * 64)

    thread.join(2)
    assert [request["operation"] for request in received] == ["status"]


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_owner_recovery_probe_uses_service_socket_below_runtime_herizon_directory(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    (runtime / "herizon").mkdir(mode=0o700)
    token = "a" * 64
    received, thread = _serve(runtime / "herizon", [{"session_token": token}], accept_timeout=1.0)

    try:
        assert service_matches_session(runtime, token)
    finally:
        thread.join(2)
    assert not thread.is_alive()
    assert [request["operation"] for request in received] == ["status"]


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_owner_recovery_probe_refuses_socket_only_at_runtime_root(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    (runtime / "herizon").mkdir(mode=0o700)
    token = "a" * 64
    received, thread = _serve(runtime, [{"session_token": token}], accept_timeout=1.0)

    try:
        assert not service_matches_session(runtime, token)
    finally:
        thread.join(2)
    assert not thread.is_alive()
    assert received == []


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_matching_affinity_checks_status_then_work_response(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    token = "a" * 64
    received, thread = _serve(runtime, [{"session_token": token}, {"session_token": token}])

    result = AssistanceClient(runtime, expected_session_token=token).request(
        "explain", {"query": "status"}, {"client": "bubble", "root_ids": [], "shell": "none"},
    )

    thread.join(2)
    assert result["state"] == "accepted"
    assert [request["operation"] for request in received] == ["status", "explain"]


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_affinity_change_between_preflight_and_work_response_refuses_result(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(runtime / "assistance.sock"))
    (runtime / "assistance.sock").chmod(0o600)
    server.listen(2)
    owner_token = "a" * 64
    replacement_token = "b" * 64
    received = []
    effects = []

    def worker():
        try:
            for index in range(2):
                connection, _ = server.accept()
                with connection:
                    raw = bytearray()
                    while not raw.endswith(b"\n"):
                        raw.extend(connection.recv(8192))
                    request = json.loads(bytes(raw))
                    received.append(request)
                    if index == 0:
                        response = ResponseEnvelope(1, request["request_id"], "complete",
                                                    {"session_token": owner_token}, None)
                    elif request["request_id"].startswith("s-" + replacement_token[:16] + "-"):
                        effects.append("dispatched")
                        response = ResponseEnvelope(1, request["request_id"], "accepted",
                                                    {"session_token": replacement_token,
                                                     "accepted_at_monotonic_ms": 1, "deadline_ms": 1000}, None)
                    else:
                        # A replacement core refuses a work ID bound to the old session
                        # before any broker dispatch or action side effect.
                        response = ResponseEnvelope(1, request["request_id"], "refused",
                                                    {"session_token": replacement_token},
                                                    {"code": "session_affinity_unavailable", "message": "Session affinity changed"})
                    connection.sendall(encode_response(response))
        finally:
            server.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    result = AssistanceClient(runtime, expected_session_token=owner_token).request(
        "explain", {"query": "status"}, {"client": "bubble", "root_ids": [], "shell": "none"},
    )

    thread.join(2)
    assert result["state"] == "unavailable"
    assert result["error"]["code"] == "session_affinity_unavailable"
    assert [request["operation"] for request in received] == ["status", "explain"]
    assert not effects


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_repeated_affinity_preflights_reuse_one_bounded_status_request_id(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    token = "a" * 64
    received, thread = _serve(runtime, [
        {"session_token": token}, {"session_token": token},
        {"session_token": token}, {"session_token": token},
    ])
    client = AssistanceClient(runtime, expected_session_token=token)
    context = {"client": "bubble", "root_ids": [], "shell": "none"}

    first = client.request("explain", {"query": "first"}, context)
    second = client.request("explain", {"query": "second"}, context)

    thread.join(2)
    probes = [request for request in received if request["operation"] == "status"]
    assert first["state"] == second["state"] == "accepted"
    expected_probe = "s-" + token[:16] + "-" + hashlib.sha256(("affinity-probe-" + token[:32]).encode("ascii")).hexdigest()[:40]
    assert len(probes) == 2 and {request["request_id"] for request in probes} == {expected_probe}


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_bound_request_ids_are_deterministic_idempotent_and_bind_control_targets(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    token = "a" * 64
    original = "work-17"
    bound = "s-" + token[:16] + "-f5c5feb71356b7a9219be1459374e6f26f8cdb5b"
    received, thread = _serve(runtime, [{"session_token": token}, {"session_token": token}])

    result = AssistanceClient(runtime, expected_session_token=token).request(
        "cancel", {"target_request_id": original}, {"client": "bubble", "root_ids": [], "shell": "none"},
        request_id=bound,
    )

    thread.join(2)
    assert result["state"] == "complete"
    assert received[1]["request_id"] == bound
    assert received[1]["payload"]["target_request_id"] == bound


def test_other_session_bound_work_id_is_refused_without_connecting(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    foreign_id = "s-" + "b" * 16 + "-" + "c" * 40

    result = AssistanceClient(runtime, expected_session_token="a" * 64).request(
        "cancel", {"target_request_id": foreign_id}, {"client": "bubble", "root_ids": [], "shell": "none"},
    )

    assert result["state"] == "unavailable"
    assert result["error"]["code"] == "session_affinity_unavailable"
    assert not (runtime / "assistance.sock").exists()


def test_wait_refuses_other_session_bound_work_id_without_connecting(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    foreign_id = "s-" + "b" * 16 + "-" + "c" * 40

    result = AssistanceClient(runtime, expected_session_token="a" * 64).wait(foreign_id, timeout=1)

    assert result["state"] == "unavailable"
    assert result["error"]["code"] == "session_affinity_unavailable"
    assert not (runtime / "assistance.sock").exists()


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_wait_accepts_original_id_and_targets_its_deterministic_bound_id(tmp_path):
    from dataclasses import asdict

    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(runtime / "assistance.sock"))
    (runtime / "assistance.sock").chmod(0o600)
    server.listen(1)
    token = "a" * 64
    bound = "s-" + token[:16] + "-f5c5feb71356b7a9219be1459374e6f26f8cdb5b"
    requests = []

    def worker():
        try:
            for index in range(1):
                connection, _ = server.accept()
                with connection:
                    raw = bytearray()
                    while not raw.endswith(b"\n"):
                        raw.extend(connection.recv(8192))
                    request = json.loads(bytes(raw))
                    requests.append(request)
                    payload = {"session_token": token}
                    nested = ResponseEnvelope(1, bound, "complete", {"session_token": token}, None)
                    payload.update(request_state="complete", response=asdict(nested))
                    response = ResponseEnvelope(1, request["request_id"], "complete", payload, None)
                    connection.sendall(encode_response(response))
        finally:
            server.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    result = AssistanceClient(runtime, expected_session_token=token).wait("work-17", timeout=2)
    thread.join(2)

    assert result["request_id"] == bound
    assert requests[0]["payload"]["target_request_id"] == bound


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux peer-checked transport")
def test_injected_client_without_expected_affinity_keeps_existing_single_request_behavior(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    received, thread = _serve(runtime, [{}])

    result = AssistanceClient(runtime).request(
        "status", {}, {"client": "bubble", "root_ids": [], "shell": "none"},
    )

    thread.join(2)
    assert result["state"] == "complete"
    assert [request["operation"] for request in received] == ["status"]
