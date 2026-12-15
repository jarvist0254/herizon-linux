import json
from pathlib import Path

import pytest


FIXTURES = Path(__file__).parent / "fixtures" / "herizon_actions" / "v1"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_valid_files_open_request_has_stable_digest_and_public_projection():
    from li.capabilities.action_contracts import parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    assert request.capability_id == "files.open"
    assert request.target.document_ref == "approved/proposal.txt"
    assert request.digest == "d774d991a9b1c705a5252eb677934205657fddb2eda475ce851d621ff48f54e1"
    assert request.to_public_dict() == load("valid-files-open.json")
    public_json = json.dumps(request.to_public_dict())
    assert ".exe" not in public_json.lower()
    assert "C:\\" not in public_json


@pytest.mark.parametrize(
    "name",
    ["invalid-extra-executable.json", "invalid-traversal.json"],
)
def test_invalid_request_fixtures_fail_closed(name):
    from li.capabilities.action_contracts import ActionContractError, parse_action_request

    with pytest.raises(ActionContractError):
        parse_action_request(load(name))


def test_wrong_version_and_control_characters_fail_closed():
    from li.capabilities.action_contracts import ActionContractError, parse_action_request

    wrong = load("valid-files-open.json")
    wrong["schema_version"] = "herizon.action/v2"
    with pytest.raises(ActionContractError, match="version"):
        parse_action_request(wrong)

    controlled = load("valid-files-open.json")
    controlled["requester"]["id"] = "desktop\nmain"
    with pytest.raises(ActionContractError):
        parse_action_request(controlled)


def test_valid_observed_receipt_binds_to_request_and_requires_exact_observation():
    from li.capabilities.action_contracts import parse_action_receipt, parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    receipt = parse_action_receipt(load("valid-observed-receipt.json"), request=request)
    assert receipt.verification == "PASS"
    assert receipt.effect_state == "observed"
    assert receipt.observation is not None
    assert receipt.observation.visible is True


def test_forged_or_mismatched_success_receipt_fails_closed():
    from li.capabilities.action_contracts import ActionContractError, parse_action_receipt, parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    with pytest.raises(ActionContractError):
        parse_action_receipt(load("invalid-forged-pass.json"), request=request)

    forged_digest = load("valid-observed-receipt.json")
    forged_digest["request_digest"] = "d" * 64
    with pytest.raises(ActionContractError, match="digest"):
        parse_action_receipt(forged_digest, request=request)

    mismatch = load("valid-observed-receipt.json")
    mismatch["observation"]["app_id"] = "adobe.acrobat"
    with pytest.raises(ActionContractError, match="app"):
        parse_action_receipt(mismatch, request=request)

    wrong_executable = load("valid-observed-receipt.json")
    wrong_executable["observation"]["executable_sha256"] = "e" * 64
    with pytest.raises(ActionContractError, match="executable"):
        parse_action_receipt(wrong_executable, request=request)


def test_uncertain_receipt_is_not_promoted_to_task_success():
    from li.capabilities.action_contracts import parse_action_receipt, parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    payload = load("valid-observed-receipt.json")
    payload.update({
        "effect_state": "uncertain",
        "observation": None,
        "verification": "UNCERTAIN",
        "error_code": "WINDOW_NOT_PROVED",
    })
    receipt = parse_action_receipt(payload, request=request)
    assert receipt.task_phase == "partial"


@pytest.mark.parametrize(
    "document_ref",
    [".", "approved/./proposal.txt", "approved//proposal.txt", "approved/proposal.txt/",
     "approved/proposal.txt:stream", "CON", "folder/CON .txt", "folder/LPT1.txt",
     "folder/trailing. "],
)
def test_noncanonical_or_windows_special_document_refs_fail_closed(document_ref):
    from li.capabilities.action_contracts import ActionContractError, parse_action_request

    payload = load("valid-files-open.json")
    payload["target"]["document_ref"] = document_ref
    with pytest.raises(ActionContractError, match="document_ref"):
        parse_action_request(payload)


def test_lone_unicode_surrogate_fails_as_contract_error_before_digesting():
    from li.capabilities.action_contracts import ActionContractError, parse_action_request

    payload = load("valid-files-open.json")
    payload["target"]["document_ref"] = "approved/bad\ud800.txt"
    with pytest.raises(ActionContractError, match="Unicode"):
        parse_action_request(payload)


def test_receipt_requires_request_binding_even_with_complete_observation():
    from li.capabilities.action_contracts import ActionContractError, parse_action_receipt

    with pytest.raises(ActionContractError, match="authorized request"):
        parse_action_receipt(load("valid-observed-receipt.json"))


def test_receipt_timestamp_is_strict_rfc3339_and_accepts_windows_precision():
    from li.capabilities.action_contracts import ActionContractError, parse_action_receipt, parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    accepted = load("valid-observed-receipt.json")
    accepted["observation"]["observed_at"] = "2026-09-07T09:30:00.1234567Z"
    assert parse_action_receipt(accepted, request=request).observation is not None

    for invalid in (
        "September 7, 2026 09:30:00Z", "2026/09/07 09:30:00Z",
        "2026-02-30T09:30:00Z", "0099-09-07T09:30:00Z",
    ):
        rejected = load("valid-observed-receipt.json")
        rejected["observation"]["observed_at"] = invalid
        with pytest.raises(ActionContractError, match="RFC-3339"):
            parse_action_receipt(rejected, request=request)

    reversed_times = load("valid-observed-receipt.json")
    reversed_times["observation"]["observed_at"] = "2026-09-07T09:29:58.000Z"
    with pytest.raises(ActionContractError, match="out of order"):
        parse_action_receipt(reversed_times, request=request)


def test_binding_or_file_identity_change_alters_the_request_digest():
    from li.capabilities.action_contracts import parse_action_request

    original = parse_action_request(load("valid-files-open.json"))
    for section, field, replacement in (
        ("target", "root_binding_digest", "5" * 64),
        ("target", "app_binding_digest", "6" * 64),
        ("target", "executable_sha256", "7" * 64),
        ("precondition", "file_identity", "ntfs:00000001:0000000000000003"),
    ):
        changed = load("valid-files-open.json")
        changed[section][field] = replacement
        assert parse_action_request(changed).digest != original.digest


def test_already_present_requires_matching_baseline_and_no_launch():
    from li.capabilities.action_contracts import ActionContractError, parse_action_receipt, parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    payload = load("valid-observed-receipt.json")
    payload["effect_state"] = "already_present"
    payload["observation"]["launch_attempted_at"] = None
    payload["observation"]["window_change"] = "already_present"
    payload["observation"]["baseline_window_fingerprint"] = payload["observation"]["window_fingerprint"]
    assert parse_action_receipt(payload, request=request).verification == "PASS"

    payload["observation"]["baseline_window_fingerprint"] = "8" * 64
    with pytest.raises(ActionContractError, match="fingerprint"):
        parse_action_receipt(payload, request=request)


def test_observed_window_change_must_match_baseline_evidence():
    from li.capabilities.action_contracts import ActionContractError, parse_action_receipt, parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    new_with_baseline = load("valid-observed-receipt.json")
    new_with_baseline["observation"]["baseline_window_fingerprint"] = "8" * 64
    with pytest.raises(ActionContractError, match="new_window"):
        parse_action_receipt(new_with_baseline, request=request)

    changed_without_baseline = load("valid-observed-receipt.json")
    changed_without_baseline["observation"]["window_change"] = "changed_window"
    with pytest.raises(ActionContractError, match="changed_window"):
        parse_action_receipt(changed_without_baseline, request=request)

    changed = load("valid-observed-receipt.json")
    changed["observation"]["window_change"] = "changed_window"
    changed["observation"]["baseline_window_fingerprint"] = "8" * 64
    assert parse_action_receipt(changed, request=request).verification == "PASS"


def test_cancelled_action_maps_to_cancelled_parent_phase():
    from li.capabilities.action_contracts import parse_action_receipt, parse_action_request

    request = parse_action_request(load("valid-files-open.json"))
    payload = load("valid-observed-receipt.json")
    payload.update({
        "effect_state": "cancelled",
        "observation": None,
        "verification": "FAIL",
        "error_code": "OPERATOR_CANCELLED",
    })
    assert parse_action_receipt(payload, request=request).task_phase == "cancelled"


def test_parser_copies_input_instead_of_retaining_mutable_payload():
    from li.capabilities.action_contracts import parse_action_request

    payload = load("valid-files-open.json")
    request = parse_action_request(payload)
    payload["target"]["document_ref"] = "changed.txt"
    assert request.target.document_ref == "approved/proposal.txt"
