import json
from dataclasses import FrozenInstanceError, fields, is_dataclass

import pytest

from li.os_assistance_protocol import (
    MAX_PAYLOAD_BYTES,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    Citation,
    CurrentRead,
    DeviceView,
    Explanation,
    InsertText,
    Proposal,
    ProtocolError,
    Receipt,
    RequestEnvelope,
    ResponseEnvelope,
    RootRecord,
    SearchHit,
    SearchPage,
    ShellState,
    Suggestion,
    SuggestionSet,
    TargetIdentity,
    decode_request,
    decode_response,
    encode_response,
    validate_request,
)


def _context(client="bubble", shell="none"):
    return {"client": client, "root_ids": [], "shell": shell}


def _request(operation, payload, *, request_id="req-1", context=None):
    return {
        "protocol_version": 1,
        "request_id": request_id,
        "operation": operation,
        "payload": payload,
        "context": context if context is not None else _context(),
    }


def _json_line(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"


@pytest.mark.parametrize(
    ("operation", "payload", "client", "shell"),
    [
        ("status", {}, "settings", "none"),
        ("status", {"target_request_id": "work-17"}, "bubble", "none"),
        ("explain", {"query": "What does ls -la show?", "source_ids": ["man:ls"]}, "bubble", "none"),
        (
            "suggest",
            {
                "line": "ls -",
                "cursor": 4,
                "shell_state": {"cwd": "/home/tester", "aliases": {}, "functions": {}, "current_shell": "bash"},
            },
            "bash",
            "bash",
        ),
        ("retrieve", {"query": "budget notes", "root_ids": ["root-1"], "cursor": "page-2"}, "search", "none"),
        (
            "propose",
            {"capability_id": "files.root.add", "target_id": "dir-1", "arguments": {"scope": "documents"}},
            "settings",
            "none",
        ),
        ("confirm", {"proposal_id": "proposal-1"}, "device", "none"),
        ("cancel", {"target_request_id": "work-17"}, "bubble", "none"),
    ],
)
def test_each_supported_operation_accepts_its_exact_payload(operation, payload, client, shell):
    parsed = validate_request(_request(operation, payload, context=_context(client, shell)))

    assert isinstance(parsed, RequestEnvelope)
    assert parsed.operation == operation
    assert parsed.payload == payload
    assert parsed.context == _context(client, shell)


def test_valid_request_line_decodes_to_the_same_envelope():
    expected = _request("suggest", {
        "line": "df -h",
        "cursor": 5,
        "shell_state": {"cwd": None, "aliases": {"ll": "ls -l"}, "functions": {}, "current_shell": "bash"},
    }, request_id="shell:42", context=_context("bash", "bash"))

    assert decode_request(_json_line(expected)) == validate_request(expected)


def test_request_rejects_unknown_top_level_key():
    value = _request("status", {})
    value["execute"] = "rm -rf /"

    with pytest.raises(ProtocolError) as error:
        validate_request(value)

    assert error.value.code == "invalid_request"


def test_request_rejects_unknown_operation():
    with pytest.raises(ProtocolError) as error:
        validate_request(_request("run_shell", {"command": "id"}))

    assert error.value.code == "invalid_request"


def test_request_rejects_unknown_operation_payload_key():
    with pytest.raises(ProtocolError, match="payload"):
        validate_request(_request("status", {"target_request_id": "work-17", "path": "/"}))


@pytest.mark.parametrize("request_id", ["bad id", "x\nY", "x\x00y", "", "a" * 65, "../../etc/passwd"])
def test_request_rejects_unsafe_request_id(request_id):
    with pytest.raises(ProtocolError) as error:
        validate_request(_request("status", {}, request_id=request_id))

    assert error.value.code == "invalid_request"


def test_request_rejects_duplicate_json_keys():
    line = b'{"protocol_version":1,"request_id":"first","request_id":"second","operation":"status","payload":{},"context":{"client":"bubble","root_ids":[],"shell":"none"}}\n'

    with pytest.raises(ProtocolError) as error:
        decode_request(line)

    assert error.value.code == "duplicate_key"
    assert "first" not in str(error.value) and "second" not in str(error.value)


def test_suggest_cursor_rejects_bool_even_though_bool_is_an_int_subclass():
    payload = {
        "line": "ls",
        "cursor": True,
        "shell_state": {"cwd": None, "aliases": {}, "functions": {}, "current_shell": "bash"},
    }

    with pytest.raises(ProtocolError, match="cursor"):
        validate_request(_request("suggest", payload, context=_context("bash", "bash")))


def test_suggest_cursor_rejects_negative_and_past_end_positions():
    shell_state = {"cwd": None, "aliases": {}, "functions": {}, "current_shell": "bash"}
    for cursor in (-1, 3):
        with pytest.raises(ProtocolError):
            validate_request(_request("suggest", {"line": "ls", "cursor": cursor, "shell_state": shell_state}, context=_context("bash", "bash")))


def test_request_decoder_rejects_invalid_utf8_without_echoing_input():
    with pytest.raises(ProtocolError) as error:
        decode_request(b'{"secret":"\xff"}\n')

    assert error.value.code == "invalid_utf8"
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("line", [b"{\n", b"[]\n", b"NaN\n", b"{}\n{}\n"])
def test_request_decoder_rejects_malformed_non_object_or_nonfinite_json(line):
    with pytest.raises(ProtocolError):
        decode_request(line)


def test_request_rejects_extra_context_key():
    context = {**_context(), "uid": 1000}

    with pytest.raises(ProtocolError):
        validate_request(_request("status", {}, context=context))


def test_request_rejects_invalid_nested_types_with_protocol_error():
    payload = {
        "line": "ls",
        "cursor": 2,
        "shell_state": {"cwd": None, "aliases": {"x": ["not", "text"]}, "functions": {}, "current_shell": "bash"},
    }

    with pytest.raises(ProtocolError):
        validate_request(_request("suggest", payload, context=_context("bash", "bash")))


def test_proposal_arguments_reject_float_when_contract_type_is_json_integer_or_text():
    payload = {"capability_id": "files.root.add", "target_id": "dir-1", "arguments": {"size": 1.5}}

    with pytest.raises(ProtocolError):
        validate_request(_request("propose", payload, context=_context("device", "none")))


def test_request_payload_exact_byte_limit_is_accepted():
    payload = {"capability_id": "files.root.add", "target_id": "dir-1", "arguments": {"padding": ""}}
    encoded_size = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8"))
    payload["arguments"]["padding"] = "x" * (MAX_PAYLOAD_BYTES - encoded_size)
    assert len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")) == MAX_PAYLOAD_BYTES

    parsed = validate_request(_request("propose", payload, context=_context("device", "none")))

    assert len(parsed.payload["arguments"]["padding"]) > 0


def test_request_payload_one_byte_over_limit_is_refused():
    payload = {"capability_id": "files.root.add", "target_id": "dir-1", "arguments": {"padding": ""}}
    encoded_size = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8"))
    payload["arguments"]["padding"] = "x" * (MAX_PAYLOAD_BYTES + 1 - encoded_size)

    with pytest.raises(ProtocolError) as error:
        validate_request(_request("propose", payload, context=_context("device", "none")))

    assert error.value.code == "payload_too_large"


def test_request_line_exact_byte_limit_is_accepted_and_one_over_is_refused():
    base = _json_line(_request("status", {}))[:-1]
    exact_line = base + b" " * (MAX_REQUEST_BYTES - len(base) - 1) + b"\n"
    assert len(exact_line) == MAX_REQUEST_BYTES
    assert decode_request(exact_line).operation == "status"

    with pytest.raises(ProtocolError) as error:
        decode_request(base + b" " * (MAX_REQUEST_BYTES - len(base)) + b"\n")

    assert error.value.code == "request_too_large"


def test_response_round_trip_has_one_json_line_and_matching_request_id():
    response = ResponseEnvelope(1, "work-17", "accepted", {"accepted_at_monotonic_ms": 1200, "deadline_ms": 61200}, None)

    line = encode_response(response)

    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert decode_response(line) == response


def test_response_requires_valid_error_shape_for_refusal():
    response = ResponseEnvelope(1, "work-17", "refused", {}, {"code": "system_target", "message": "This is a protected system device."})

    assert decode_response(encode_response(response)) == response


def test_accepted_response_deadline_cannot_exceed_sixty_seconds():
    exact_limit = ResponseEnvelope(
        1,
        "work-17",
        "accepted",
        {"accepted_at_monotonic_ms": 1000, "deadline_ms": 61000},
        None,
    )
    assert decode_response(encode_response(exact_limit)) == exact_limit

    too_late = ResponseEnvelope(
        1,
        "work-17",
        "accepted",
        {"accepted_at_monotonic_ms": 1000, "deadline_ms": 61001},
        None,
    )
    with pytest.raises(ProtocolError):
        encode_response(too_late)


def test_response_rejects_non_json_payload_as_protocol_error():
    response = ResponseEnvelope(1, "work-17", "complete", {"result": object()}, None)

    with pytest.raises(ProtocolError) as error:
        encode_response(response)

    assert error.value.code == "invalid_response"


def test_response_rejects_nested_value_beyond_safe_depth_as_protocol_error():
    deeply_nested = "leaf"
    for _ in range(128):
        deeply_nested = [deeply_nested]
    response = ResponseEnvelope(1, "work-17", "complete", {"result": deeply_nested}, None)

    with pytest.raises(ProtocolError) as error:
        encode_response(response)

    assert error.value.code == "invalid_response"


def test_response_exact_byte_limit_is_accepted_and_one_over_is_refused():
    empty = ResponseEnvelope(1, "work-17", "complete", {"padding": ""}, None)
    empty_wire_size = len(encode_response(empty))
    exact = ResponseEnvelope(1, "work-17", "complete", {"padding": "x" * (MAX_RESPONSE_BYTES - empty_wire_size)}, None)
    exact_line = encode_response(exact)
    assert len(exact_line) == MAX_RESPONSE_BYTES
    assert decode_response(exact_line) == exact

    one_over = ResponseEnvelope(1, "work-17", "complete", {"padding": "x" * (MAX_RESPONSE_BYTES - empty_wire_size + 1)}, None)
    with pytest.raises(ProtocolError) as error:
        encode_response(one_over)
    assert error.value.code == "response_too_large"


def test_response_decoder_rejects_duplicate_and_unknown_fields():
    duplicate = b'{"protocol_version":1,"request_id":"a","state":"complete","payload":{},"payload":{},"error":null}\n'
    with pytest.raises(ProtocolError) as duplicate_error:
        decode_response(duplicate)
    assert duplicate_error.value.code == "duplicate_key"

    unknown = _json_line({"protocol_version": 1, "request_id": "a", "state": "complete", "payload": {}, "error": None, "command": "id"})
    with pytest.raises(ProtocolError):
        decode_response(unknown)


def test_protocol_dataclasses_freeze_the_shared_field_contract():
    expected_fields = {
        RequestEnvelope: ("protocol_version", "request_id", "operation", "payload", "context"),
        ResponseEnvelope: ("protocol_version", "request_id", "state", "payload", "error"),
        ShellState: ("cwd", "aliases", "functions", "current_shell"),
        Suggestion: ("suggestion_id", "text", "executable", "arguments", "installed_version", "documentation", "effects", "privilege", "risk", "uncertainty"),
        SuggestionSet: ("state", "suggestions", "inventory_generation", "uncertainty"),
        InsertText: ("text", "cursor"),
        TargetIdentity: ("kind", "stable_id", "display_name", "identity_digest"),
        DeviceView: ("device_id", "identity", "label", "filesystem", "uuid", "removable", "mount_points", "system_or_boot"),
        Proposal: ("proposal_id", "capability_id", "target", "arguments", "precondition_digest", "effect_summary", "privilege", "expires_at_utc"),
        Receipt: ("capability_id", "target", "before", "after", "state", "uncertainty", "recovery_options"),
        RootRecord: ("root_id", "canonical_identity", "display_path", "generation"),
        Citation: ("root_id", "relative_path", "generation", "size", "mtime_ns", "digest", "source_kind"),
        SearchHit: ("citation", "display_name", "excerpt"),
        SearchPage: ("results", "next_cursor", "complete", "stale_reason"),
        CurrentRead: ("citation", "text", "digest"),
        Explanation: ("state", "text", "sources", "warnings", "uncertainty"),
    }

    for model, names in expected_fields.items():
        assert is_dataclass(model)
        assert tuple(field.name for field in fields(model)) == names


def test_request_envelope_is_immutable():
    envelope = validate_request(_request("status", {}))

    with pytest.raises(FrozenInstanceError):
        envelope.request_id = "changed"
