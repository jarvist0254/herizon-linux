import copy
import hashlib
import json

import pytest

from li.capabilities.file_transaction_contracts import (
    FileTransactionContractError,
    parse_file_undo_receipt,
    parse_file_undo_step_receipt,
    parse_file_transaction_receipt,
    parse_file_transaction_step_receipt,
    parse_file_transaction_request,
    parse_file_undo_request,
)


def precondition(seed="a"):
    return {
        "sha256": seed * 64,
        "bytes": 7,
        "mtime_ns": "1788773340000000000",
        "file_identity": "fs:1:2",
    }


def transaction(operation="edit"):
    destination = None
    edit = {"encoding": "utf-8", "old": "before", "new": "after"}
    if operation != "edit":
        destination_ref = (
            "drafts/renamed.txt" if operation == "rename" else "archive/proposal.txt"
        )
        destination = {
            "root_id": "project:fixture",
            "root_binding_digest": "1" * 64,
            "document_ref": destination_ref,
            "policy": "refuse",
            "precondition": {"kind": "absent"},
        }
        edit = None
    source_precondition = precondition()
    if operation == "edit":
        source_precondition = {
            **source_precondition,
            "sha256": hashlib.sha256(b"before").hexdigest(),
            "bytes": len(b"before"),
        }
    return {
        "schema_version": "herizon.files.transaction/v1",
        "transaction_id": "transaction-0001",
        "task_id": "task-0001",
        "request_key": "file-change-0001",
        "capability_id": "files.transaction",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "authority": {
            "reference": "authority:gateway-bearer",
            "root_ids": ["project:fixture"],
            "effect": "write_files",
        },
        "operation": operation,
        "source": {
            "root_id": "project:fixture",
            "root_binding_digest": "1" * 64,
            "document_ref": "drafts/proposal.txt",
            "selection_id": "selection:fixture-0001",
            "precondition": source_precondition,
        },
        "destination": destination,
        "edit": edit,
        "timeout_ms": 10_000,
    }


def undo():
    return {
        "schema_version": "herizon.files.undo/v1",
        "undo_id": "undo-0001",
        "transaction_id": "transaction-0001",
        "task_id": "task-0001",
        "request_key": "undo-file-change-0001",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "authority": {
            "reference": "authority:gateway-bearer",
            "root_ids": ["project:fixture"],
            "effect": "write_files",
        },
        "timeout_ms": 10_000,
    }


def canonical_digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("operation", ["edit", "copy", "move", "rename"])
def test_transaction_contract_accepts_exact_operation_shapes(operation):
    value = transaction(operation)
    parsed = parse_file_transaction_request(value)
    assert parsed.operation == operation
    assert parsed.digest == canonical_digest(value)
    assert parsed.to_public_dict() == value


def test_edit_requires_one_bounded_change_and_no_destination():
    for changed in (
        {"destination": {"root_id": "project:fixture", "root_binding_digest": "1" * 64,
                         "document_ref": "x.txt", "policy": "refuse", "precondition": {"kind": "absent"}}},
        {"edit": None},
        {"edit": {"encoding": "utf-8", "old": "same", "new": "same"}},
        {"edit": {"encoding": "utf-16", "old": "before", "new": "after"}},
    ):
        payload = {**transaction(), **changed}
        with pytest.raises(FileTransactionContractError):
            parse_file_transaction_request(payload)


def test_edit_accepts_empty_old_or_new_and_binds_old_to_source_bytes():
    payload = transaction()
    payload["edit"] = {"encoding": "utf-8", "old": "", "new": "after"}
    payload["source"]["precondition"].update({
        "sha256": hashlib.sha256(b"").hexdigest(), "bytes": 0,
    })
    assert parse_file_transaction_request(payload).edit.old == ""

    payload = transaction()
    payload["edit"]["new"] = ""
    assert parse_file_transaction_request(payload).edit.new == ""

    payload = transaction()
    payload["source"]["precondition"]["bytes"] = 7
    with pytest.raises(FileTransactionContractError, match="edit.old"):
        parse_file_transaction_request(payload)


def test_edit_text_limit_is_exactly_one_million_utf8_bytes():
    payload = transaction()
    payload["edit"] = {"encoding": "utf-8", "old": "", "new": "x" * 1_000_000}
    payload["source"]["precondition"].update({
        "sha256": hashlib.sha256(b"").hexdigest(), "bytes": 0,
    })
    assert len(parse_file_transaction_request(payload).edit.new.encode("utf-8")) == 1_000_000
    payload["edit"]["new"] += "x"
    with pytest.raises(FileTransactionContractError, match="1000000"):
        parse_file_transaction_request(payload)


@pytest.mark.parametrize("operation", ["copy", "move", "rename"])
def test_path_operations_require_a_distinct_destination_and_no_edit(operation):
    payload = transaction(operation)
    payload["destination"]["document_ref"] = payload["source"]["document_ref"]
    with pytest.raises(FileTransactionContractError, match="different"):
        parse_file_transaction_request(payload)
    payload = transaction(operation)
    payload["edit"] = {"encoding": "utf-8", "old": "before", "new": "after"}
    with pytest.raises(FileTransactionContractError):
        parse_file_transaction_request(payload)


def test_replace_policy_requires_the_exact_destination_precondition():
    payload = transaction("copy")
    payload["destination"]["policy"] = "replace"
    with pytest.raises(FileTransactionContractError, match="precondition"):
        parse_file_transaction_request(payload)
    payload["destination"]["precondition"] = {"kind": "present", "file": precondition("b")}
    assert parse_file_transaction_request(payload).destination.policy == "replace"


def test_cross_root_transaction_requires_both_unique_authorized_roots():
    payload = transaction("move")
    payload["authority"]["root_ids"] = ["project:fixture", "known-folder:desktop"]
    payload["destination"]["root_id"] = "known-folder:desktop"
    payload["destination"]["root_binding_digest"] = "2" * 64
    parsed = parse_file_transaction_request(payload)
    assert parsed.source.root_id == "project:fixture"
    assert parsed.destination.root_id == "known-folder:desktop"
    for roots in (["project:fixture"], ["project:fixture", "project:fixture"]):
        changed = copy.deepcopy(payload)
        changed["authority"]["root_ids"] = roots
        with pytest.raises(FileTransactionContractError, match="root"):
            parse_file_transaction_request(changed)


def test_rename_is_same_root_and_same_parent_only():
    payload = transaction("rename")
    payload["destination"]["document_ref"] = "drafts/renamed.txt"
    assert parse_file_transaction_request(payload).operation == "rename"
    payload["destination"]["document_ref"] = "other/renamed.txt"
    with pytest.raises(FileTransactionContractError, match="same parent"):
        parse_file_transaction_request(payload)


def test_edit_allows_multiline_utf8_but_rejects_nul_and_byte_overflow():
    payload = transaction("edit")
    payload["edit"] = {"encoding": "utf-8", "old": "before\n\tline", "new": "after\r\nline"}
    payload["source"]["precondition"].update({
        "sha256": hashlib.sha256("before\n\tline".encode("utf-8")).hexdigest(),
        "bytes": len("before\n\tline".encode("utf-8")),
    })
    assert parse_file_transaction_request(payload).edit.old == "before\n\tline"
    payload["edit"]["new"] = "bad\x00text"
    with pytest.raises(FileTransactionContractError):
        parse_file_transaction_request(payload)
    payload["edit"] = {"encoding": "utf-8", "old": "x", "new": "é" * 600_000}
    with pytest.raises(FileTransactionContractError, match="bytes"):
        parse_file_transaction_request(payload)


@pytest.mark.parametrize("bad", [
    "C:drive-relative.txt", "C:/absolute.txt", "C:\\absolute.txt",
    "../escape.txt", "safe/../escape.txt", "/rooted.txt", "//server/share.txt",
    "safe/CON.txt", "safe/trailing. ", "safe//empty.txt",
])
def test_transaction_rejects_native_ambiguous_and_escaping_references(bad):
    payload = transaction()
    payload["source"]["document_ref"] = bad
    with pytest.raises(FileTransactionContractError, match="relative"):
        parse_file_transaction_request(payload)


def test_transaction_rejects_extra_fields_and_boolean_timeout():
    payload = transaction()
    payload["native_path"] = "E:\\secret.txt"
    with pytest.raises(FileTransactionContractError, match="fields"):
        parse_file_transaction_request(payload)
    payload = transaction()
    payload["timeout_ms"] = True
    with pytest.raises(FileTransactionContractError, match="timeout"):
        parse_file_transaction_request(payload)


def test_undo_contract_contains_only_durable_identity_and_authority():
    value = undo()
    parsed = parse_file_undo_request(value)
    assert parsed.to_public_dict() == value
    assert parsed.digest == canonical_digest(value)
    for field in ("source", "destination", "checkpoint_path", "expected_postimage"):
        payload = {**value, field: "forged"}
        with pytest.raises(FileTransactionContractError, match="fields"):
            parse_file_undo_request(payload)


def test_undo_rejects_wrong_effect_requester_and_changed_schema():
    mutations = []
    payload = undo(); payload["authority"]["effect"] = "read_open"; mutations.append(payload)
    payload = undo(); payload["requester"]["kind"] = "plugin"; mutations.append(payload)
    payload = undo(); payload["schema_version"] = "herizon.files.undo/v2"; mutations.append(payload)
    for payload in mutations:
        with pytest.raises(FileTransactionContractError):
            parse_file_undo_request(payload)


def test_undo_receipt_is_lineage_bound_and_operation_specific():
    transaction_request = parse_file_transaction_request(transaction("copy"))
    undo_request = parse_file_undo_request(undo())
    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo_request.undo_id,
        "transaction_id": transaction_request.transaction_id,
        "task_id": transaction_request.task_id,
        "undo_digest": undo_request.digest,
        "effect_state": "undone",
        "source_postcondition": transaction_request.source.precondition.to_public_dict(),
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    assert parse_file_undo_receipt(
        receipt, undo_request, transaction_request
    ).to_public_dict() == receipt
    for field, changed in (
        ("undo_digest", "f" * 64),
        ("destination_postcondition", transaction_request.source.precondition.to_public_dict()),
        ("verification", "CONFLICT"),
    ):
        forged = copy.deepcopy(receipt)
        forged[field] = changed
        with pytest.raises(FileTransactionContractError):
            parse_file_undo_receipt(forged, undo_request, transaction_request)

    conflict = copy.deepcopy(receipt)
    conflict.update({
        "effect_state": "undo_conflict",
        "source_postcondition": None,
        "destination_postcondition": transaction_request.source.precondition.to_public_dict(),
        "verification": "CONFLICT",
        "error_code": "POSTIMAGE_CHANGED",
    })
    assert parse_file_undo_receipt(
        conflict, undo_request, transaction_request
    ).task_phase == "partial"


@pytest.mark.parametrize("operation", ["copy", "move", "rename"])
def test_replace_undo_receipt_requires_exact_source_and_destination_preimages(operation):
    payload = transaction(operation)
    payload["destination"]["policy"] = "replace"
    payload["destination"]["precondition"] = {
        "kind": "present", "file": precondition("d"),
    }
    request = parse_file_transaction_request(payload)
    undo_request = parse_file_undo_request(undo())
    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo_request.undo_id,
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "undo_digest": undo_request.digest,
        "effect_state": "undone",
        "source_postcondition": request.source.precondition.to_public_dict(),
        "destination_postcondition": request.destination.precondition.file.to_public_dict(),
        "verification": "PASS",
        "error_code": None,
    }
    assert parse_file_undo_receipt(
        receipt, undo_request, request
    ).to_public_dict() == receipt

    for destination in (None, precondition("e")):
        forged = {**receipt, "destination_postcondition": destination}
        with pytest.raises(FileTransactionContractError, match="preimage"):
            parse_file_undo_receipt(forged, undo_request, request)


@pytest.mark.parametrize("operation", ["copy", "move", "rename"])
def test_restore_destination_step_requires_both_exact_preimages(operation):
    payload = transaction(operation)
    payload["destination"]["policy"] = "replace"
    payload["destination"]["precondition"] = {
        "kind": "present", "file": precondition("d"),
    }
    request = parse_file_transaction_request(payload)
    undo_request = parse_file_undo_request(undo())
    applied = parse_file_transaction_receipt(applied_receipt(request), request)
    value = {
        "schema_version": "herizon.files.undo-step-receipt/v1",
        "undo_id": undo_request.undo_id,
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "undo_digest": undo_request.digest,
        "ordinal": 2,
        "step_kind": "restore_destination",
        "verification": "CONFIRMED",
        "evidence": {
            "source": request.source.precondition.to_public_dict(),
            "destination": request.destination.precondition.file.to_public_dict(),
            "backup": None,
            "quarantine": (
                applied.destination_postcondition.to_public_dict()
                if operation == "copy" else None
            ),
        },
    }
    assert parse_file_undo_step_receipt(
        value, undo_request, request, applied,
        ordinal=2, step_kind="restore_destination",
    ) == value

    value["evidence"]["destination"] = precondition("e")
    with pytest.raises(FileTransactionContractError, match="destination preimage"):
        parse_file_undo_step_receipt(
            value, undo_request, request, applied,
            ordinal=2, step_kind="restore_destination",
        )


def test_undo_ownership_step_accepts_exact_match_or_proved_conflict_only():
    request = parse_file_transaction_request(transaction("copy"))
    undo_request = parse_file_undo_request(undo())
    applied = parse_file_transaction_receipt(applied_receipt(request), request)
    base = {
        "schema_version": "herizon.files.undo-step-receipt/v1",
        "undo_id": undo_request.undo_id,
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "undo_digest": undo_request.digest,
        "ordinal": 0,
        "step_kind": "validate_owned_postimage",
        "verification": "CONFIRMED",
        "evidence": {
            "source": applied.source_postcondition.to_public_dict(),
            "destination": applied.destination_postcondition.to_public_dict(),
        },
    }
    assert parse_file_undo_step_receipt(
        base, undo_request, request, applied,
        ordinal=0, step_kind="validate_owned_postimage",
    ) == base

    changed_source = copy.deepcopy(base)
    changed_source["evidence"]["source"] = precondition("c")
    assert parse_file_undo_step_receipt(
        changed_source, undo_request, request, applied,
        ordinal=0, step_kind="validate_owned_postimage",
    ) == changed_source
    removed = {
        **changed_source,
        "ordinal": 1,
        "step_kind": "remove_destination",
        "evidence": {"source": precondition("c"), "destination": None},
    }
    assert parse_file_undo_step_receipt(
        removed, undo_request, request, applied,
        ordinal=1, step_kind="remove_destination",
    ) == removed
    changed_source_receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo_request.undo_id,
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "undo_digest": undo_request.digest,
        "effect_state": "undone",
        "source_postcondition": precondition("c"),
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    assert parse_file_undo_receipt(
        changed_source_receipt, undo_request, request
    ).to_public_dict() == changed_source_receipt

    conflict = copy.deepcopy(base)
    conflict["verification"] = "CONFLICT"
    conflict["evidence"]["destination"]["sha256"] = "f" * 64
    assert parse_file_undo_step_receipt(
        conflict, undo_request, request, applied,
        ordinal=0, step_kind="validate_owned_postimage",
    ) == conflict

    unchanged_conflict = copy.deepcopy(base)
    unchanged_conflict["verification"] = "CONFLICT"
    with pytest.raises(FileTransactionContractError, match="still matches"):
        parse_file_undo_step_receipt(
            unchanged_conflict, undo_request, request, applied,
            ordinal=0, step_kind="validate_owned_postimage",
        )

    changed_confirmed = copy.deepcopy(base)
    changed_confirmed["evidence"]["destination"]["sha256"] = "f" * 64
    with pytest.raises(FileTransactionContractError, match="does not match"):
        parse_file_undo_step_receipt(
            changed_confirmed, undo_request, request, applied,
            ordinal=0, step_kind="validate_owned_postimage",
        )


def test_move_undo_steps_bind_new_restored_identity_at_publish():
    request = parse_file_transaction_request(transaction("move"))
    undo_request = parse_file_undo_request(undo())
    applied = parse_file_transaction_receipt(applied_receipt(request), request)
    restored = {
        **request.source.precondition.to_public_dict(),
        "mtime_ns": "1788773340000000099",
        "file_identity": "fs:9:42",
    }
    staged = {**restored, "file_identity": "fs:9:41"}
    cases = (
        (1, "stage_source_restore", {
            "source": None,
            "destination": applied.destination_postcondition.to_public_dict(),
            "staged": staged,
        }),
        (2, "publish_source_restore", {
            "source": restored,
            "destination": applied.destination_postcondition.to_public_dict(),
        }),
        (3, "remove_owned_destination", {
            "source": restored,
            "destination": None,
        }),
        (4, "verify_restored", {
            "source": restored,
            "destination": None,
        }),
    )
    for ordinal, kind, evidence in cases:
        value = {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo_request.undo_id,
            "transaction_id": request.transaction_id,
            "task_id": request.task_id,
            "undo_digest": undo_request.digest,
            "ordinal": ordinal,
            "step_kind": kind,
            "verification": "CONFIRMED",
            "evidence": evidence,
        }
        assert parse_file_undo_step_receipt(
            value, undo_request, request, applied,
            ordinal=ordinal, step_kind=kind,
        ) == value

    receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo_request.undo_id,
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "undo_digest": undo_request.digest,
        "effect_state": "undone",
        "source_postcondition": restored,
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    assert parse_file_undo_receipt(
        receipt, undo_request, request
    ).to_public_dict() == receipt

    changed = copy.deepcopy(cases[2][2])
    changed["source"]["sha256"] = "f" * 64
    with pytest.raises(FileTransactionContractError, match="content"):
        parse_file_undo_step_receipt({
            **value,
            "ordinal": 3,
            "step_kind": "remove_owned_destination",
            "evidence": changed,
        }, undo_request, request, applied,
            ordinal=3, step_kind="remove_owned_destination")


def test_edit_receipts_bind_new_content_and_restore_original_content_with_new_identity():
    request = parse_file_transaction_request(transaction("edit"))
    new_bytes = request.edit.new.encode("utf-8")
    applied_fact = {
        "sha256": hashlib.sha256(new_bytes).hexdigest(),
        "bytes": len(new_bytes),
        "mtime_ns": "1788773340000000042",
        "file_identity": "fs:9:42",
    }
    receipt = {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": "edit",
        "source_postcondition": applied_fact,
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    applied = parse_file_transaction_receipt(receipt, request)
    undo_request = parse_file_undo_request(undo())
    restored = {
        **request.source.precondition.to_public_dict(),
        "mtime_ns": "1788773340000000099",
        "file_identity": "fs:10:77",
    }
    cases = (
        (1, "stage_checkpoint_restore", {
            "source": applied_fact, "staged": restored, "backup": None,
        }),
        (2, "park_edit_postimage", {
            "source": None, "staged": restored, "backup": applied_fact,
        }),
        (3, "publish_checkpoint_restore", {
            "source": restored, "staged": None, "backup": applied_fact,
        }),
        (4, "remove_undo_backup", {
            "source": restored, "staged": None, "backup": None,
        }),
        (5, "verify_restored", {
            "source": restored, "staged": None, "backup": None,
        }),
    )
    for ordinal, kind, evidence in cases:
        value = {
            "schema_version": "herizon.files.undo-step-receipt/v1",
            "undo_id": undo_request.undo_id,
            "transaction_id": request.transaction_id,
            "task_id": request.task_id,
            "undo_digest": undo_request.digest,
            "ordinal": ordinal,
            "step_kind": kind,
            "verification": "CONFIRMED",
            "evidence": evidence,
        }
        assert parse_file_undo_step_receipt(
            value, undo_request, request, applied, ordinal=ordinal, step_kind=kind,
        ) == value
    undo_receipt = {
        "schema_version": "herizon.files.undo-receipt/v1",
        "undo_id": undo_request.undo_id,
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "undo_digest": undo_request.digest,
        "effect_state": "undone",
        "source_postcondition": restored,
        "destination_postcondition": None,
        "verification": "PASS",
        "error_code": None,
    }
    assert parse_file_undo_receipt(undo_receipt, undo_request, request).to_public_dict() == undo_receipt

    wrong_new = copy.deepcopy(receipt)
    wrong_new["source_postcondition"]["sha256"] = "f" * 64
    with pytest.raises(FileTransactionContractError, match="new edit content"):
        parse_file_transaction_receipt(wrong_new, request)
    wrong_restore = copy.deepcopy(undo_receipt)
    wrong_restore["source_postcondition"]["bytes"] += 1
    with pytest.raises(FileTransactionContractError, match="preimages"):
        parse_file_undo_receipt(wrong_restore, undo_request, request)


def test_parsers_copy_nested_input_instead_of_retaining_mutable_payload():
    value = transaction("copy")
    parsed = parse_file_transaction_request(value)
    original = copy.deepcopy(parsed.to_public_dict())
    value["source"]["precondition"]["sha256"] = "f" * 64
    value["destination"]["document_ref"] = "changed.txt"
    assert parsed.to_public_dict() == original


def applied_receipt(request):
    post = {
        "sha256": request.source.precondition.sha256,
        "bytes": request.source.precondition.bytes,
        "mtime_ns": request.source.precondition.mtime_ns,
        "file_identity": (
            request.source.precondition.file_identity
            if request.operation == "rename" else "fs:1:9"
        ),
    }
    return {
        "schema_version": "herizon.files.receipt/v1",
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "capability_id": "files.transaction",
        "effect_state": "applied",
        "operation": request.operation,
        "source_postcondition": (
            request.source.precondition.to_public_dict() if request.operation == "copy" else None
        ),
        "destination_postcondition": post,
        "verification": "PASS",
        "error_code": None,
    }


@pytest.mark.parametrize("operation", ["copy", "move", "rename"])
def test_applied_path_receipt_proves_exact_postimages(operation):
    request = parse_file_transaction_request(transaction(operation))
    value = applied_receipt(request)
    parsed = parse_file_transaction_receipt(value, request)
    assert parsed.to_public_dict() == value
    assert parsed.task_phase == "completed"


def test_receipt_rejects_wrong_lineage_or_unproved_success():
    request = parse_file_transaction_request(transaction("copy"))
    for field, changed in (
        ("request_digest", "f" * 64),
        ("transaction_id", "transaction-other"),
        ("operation", "move"),
        ("verification", "UNCERTAIN"),
        ("destination_postcondition", None),
    ):
        value = applied_receipt(request)
        value[field] = changed
        with pytest.raises(FileTransactionContractError):
            parse_file_transaction_receipt(value, request)


@pytest.mark.parametrize("state,verification", [("failed", "FAIL"), ("uncertain", "UNCERTAIN")])
def test_non_applied_receipt_cannot_include_postimage_claims(state, verification):
    request = parse_file_transaction_request(transaction("copy"))
    value = applied_receipt(request)
    value.update({
        "effect_state": state,
        "source_postcondition": None,
        "destination_postcondition": None,
        "verification": verification,
        "error_code": "NATIVE_HELPER_FAILED",
    })
    assert parse_file_transaction_receipt(value, request).task_phase == (
        "partial" if state == "uncertain" else "failed"
    )
    value["destination_postcondition"] = request.source.precondition.to_public_dict()
    with pytest.raises(FileTransactionContractError):
        parse_file_transaction_receipt(value, request)


def test_step_receipt_is_lineage_bound_and_contains_no_native_paths():
    request = parse_file_transaction_request(transaction("copy"))
    value = {
        "schema_version": "herizon.files.step-receipt/v1",
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "ordinal": 0,
        "step_kind": "validate_source",
        "verification": "CONFIRMED",
        "evidence": {"source": request.source.precondition.to_public_dict()},
    }
    assert parse_file_transaction_step_receipt(
        value, request, ordinal=0, step_kind="validate_source"
    ) == value
    for field, changed in (
        ("ordinal", 1),
        ("step_kind", "copy_stage"),
        ("request_digest", "f" * 64),
    ):
        forged = copy.deepcopy(value); forged[field] = changed
        with pytest.raises(FileTransactionContractError):
            parse_file_transaction_step_receipt(
                forged, request, ordinal=0, step_kind="validate_source"
            )
    forged = copy.deepcopy(value); forged["evidence"]["native_path"] = "E:\\secret"
    with pytest.raises(FileTransactionContractError, match="fields"):
        parse_file_transaction_step_receipt(
            forged, request, ordinal=0, step_kind="validate_source"
        )


@pytest.mark.parametrize(
    "operation,step_kind,evidence",
    [
        ("edit", "checkpoint_source", {"source": precondition()}),
        ("edit", "stage_edit", None),
        ("edit", "park_source", None),
        ("edit", "publish_edit", None),
        ("edit", "remove_edit_backup", None),
        ("edit", "verify_postimage", None),
        ("move", "checkpoint_source", {"source": precondition()}),
        ("move", "remove_source", {"source": None}),
    ],
)
def test_step_receipt_supports_full_edit_and_move_plans(
    operation, step_kind, evidence
):
    request = parse_file_transaction_request(transaction(operation))
    if operation == "edit":
        if step_kind == "checkpoint_source":
            evidence = {"source": request.source.precondition.to_public_dict()}
        else:
            new = request.edit.new.encode("utf-8")
            fact = {
                "sha256": hashlib.sha256(new).hexdigest(),
                "bytes": len(new),
                "mtime_ns": "1788773340000000001",
                "file_identity": "fs:1:9",
            }
            original = request.source.precondition.to_public_dict()
            evidence = {
                "stage_edit": {"source": original, "staged": fact, "backup": None},
                "park_source": {"source": None, "staged": fact, "backup": original},
                "publish_edit": {"source": fact, "staged": None, "backup": original},
                "remove_edit_backup": {"source": fact, "staged": None, "backup": None},
                "verify_postimage": {"source": fact, "staged": None, "backup": None},
            }[step_kind]
    value = {
        "schema_version": "herizon.files.step-receipt/v1",
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "ordinal": 1,
        "step_kind": step_kind,
        "verification": "CONFIRMED",
        "evidence": evidence,
    }

    assert parse_file_transaction_step_receipt(
        value, request, ordinal=1, step_kind=step_kind
    ) == value


@pytest.mark.parametrize("step_kind", ["validate_destination", "checkpoint_destination"])
def test_replace_step_receipt_is_bound_to_exact_destination_preimage(step_kind):
    payload = transaction("copy")
    payload["destination"]["policy"] = "replace"
    payload["destination"]["precondition"] = {
        "kind": "present", "file": precondition("d"),
    }
    request = parse_file_transaction_request(payload)
    value = {
        "schema_version": "herizon.files.step-receipt/v1",
        "transaction_id": request.transaction_id,
        "task_id": request.task_id,
        "request_digest": request.digest,
        "ordinal": 2,
        "step_kind": step_kind,
        "verification": "CONFIRMED",
        "evidence": {"destination": precondition("d")},
    }
    assert parse_file_transaction_step_receipt(
        value, request, ordinal=2, step_kind=step_kind
    ) == value

    value["evidence"] = {"destination": precondition("e")}
    with pytest.raises(FileTransactionContractError, match="destination precondition"):
        parse_file_transaction_step_receipt(
            value, request, ordinal=2, step_kind=step_kind
        )
