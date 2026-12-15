import copy
import hashlib
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from li.capabilities.file_recovery_service import (
    FileRecoveryError,
    FileRecoveryService,
    parse_file_recovery_proposal,
)
from li.capabilities.file_recovery_contracts import (
    file_recovery_record_digest,
    parse_file_recovery_receipt,
    parse_file_recovery_step_receipt,
)
from li.capabilities.file_checkpoint_vault import FileCheckpointVault
from li.capabilities.file_reconciliation_service import FileReconciliationService
from li.capabilities.file_transaction_service import FileTransactionPreparationService
from li.capabilities.windows_bindings import WindowsBindingRegistry
from li.work_store import WorkStore
from server.work_api import work_router


def proposal(**changes):
    value = {
        "schema_version": "herizon.file-recovery-proposal/v1",
        "request_key": "recover-edit-0001",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "task_id": "task:recover-edit-0001",
        "transaction_id": "transaction:recover-edit-0001",
        "intent": "finish",
        "timeout_ms": 10_000,
    }
    value.update(changes)
    return value


def fact(label, *, identity="1", bytes_count=6):
    return {
        "sha256": hashlib.sha256(label.encode("utf-8")).hexdigest(),
        "bytes": bytes_count,
        "mtime_ns": "100",
        "file_identity": f"fs:1:{identity}",
    }


def state(**changes):
    value = {
        "source": None,
        "destination": None,
        "stage": None,
        "backup": None,
        "quarantine": None,
    }
    value.update(changes)
    return value


def test_recovery_proposal_is_semantic_trusted_and_exact():
    parsed = parse_file_recovery_proposal(proposal())
    assert parsed.intent == "finish"
    assert parsed.requester == {"kind": "operator_ui", "id": "desktop-main"}
    for mutation in (
        {"requester": {"kind": "model", "id": "desktop-main"}},
        {"intent": "retry"},
        {"native_path": "C:\\private\\file.txt"},
    ):
        with pytest.raises(FileRecoveryError):
            parse_file_recovery_proposal(proposal(**mutation))


def test_recovery_receipts_require_exact_lineage_and_state_transitions():
    before = state(source=fact("before"), stage=fact("after", identity="2", bytes_count=5))
    after = state(source=fact("before"))
    step = {"kind": "remove_recovery_role", "role": "stage"}
    context = {
        "recovery_id": "recovery:0001",
        "task_id": "task:recover-edit-0001",
        "transaction_id": "transaction:recover-edit-0001",
        "anchor_digest": "a" * 64,
        "recovery_digest": "b" * 64,
        "mode": "apply",
        "intent": "cancel",
        "initial_state": before,
        "target_state": {
            "source": {"kind": "initial", "role": "source"},
            "destination": None,
            "stage": None,
            "backup": None,
            "quarantine": None,
        },
        "steps": [
            {"kind": "validate_recovery_state"},
            step,
            {"kind": "verify_recovery_state"},
        ],
    }
    payload = {
        "schema_version": "herizon.files.recovery-step-receipt/v1",
        "recovery_id": context["recovery_id"],
        "task_id": context["task_id"],
        "transaction_id": context["transaction_id"],
        "anchor_digest": context["anchor_digest"],
        "recovery_digest": context["recovery_digest"],
        "ordinal": 1,
        "step": step,
        "verification": "CONFIRMED",
        "evidence": {"before": before, "after": after},
    }
    parsed = parse_file_recovery_step_receipt(payload, context)
    assert parsed["evidence"]["after"]["stage"] is None
    forged = copy.deepcopy(payload)
    forged["evidence"]["after"]["source"] = fact("hostile", identity="9")
    with pytest.raises(FileRecoveryError):
        parse_file_recovery_step_receipt(forged, context)

    terminal = {
        "schema_version": "herizon.files.recovery-receipt/v1",
        "recovery_id": context["recovery_id"],
        "task_id": context["task_id"],
        "transaction_id": context["transaction_id"],
        "anchor_digest": context["anchor_digest"],
        "recovery_digest": context["recovery_digest"],
        "mode": "apply",
        "intent": "cancel",
        "effect_state": "recovered",
        "final_state": after,
        "verification": "PASS",
        "error_code": None,
    }
    assert parse_file_recovery_receipt(terminal, context)["effect_state"] == "recovered"
    terminal["final_state"] = before
    with pytest.raises(FileRecoveryError):
        parse_file_recovery_receipt(terminal, context)


class Fact:
    def __init__(self, value): self.value = value
    def to_public_dict(self): return self.value


class PlannerStore:
    def __init__(self, facts, *, move_mode=None):
        evidence = {name: value for name, value in facts.items()}
        receipt = {"evidence": evidence}
        canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
        self.steps = [{
            "kind": "durable", "state": "applied", "receipt": receipt,
            "receipt_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        }]
        self.move_mode = move_mode
    def file_transaction_steps(self, *_): return self.steps
    def file_transaction_undo_steps(self, *_): return self.steps
    def file_transaction_checkpoints(self, *_): return []
    def file_transaction_move_mode(self, *_): return self.move_mode


def planner_request(operation, policy, *, move_mode=None):
    original = fact("original", identity="10")
    preimage = fact("preimage", identity="20")
    destination = None if policy == "none" else SimpleNamespace(
        policy=policy,
        precondition=SimpleNamespace(file=Fact(preimage) if policy == "replace" else None),
    )
    return SimpleNamespace(
        operation=operation, destination=destination,
        source=SimpleNamespace(precondition=Fact(original)), edit=SimpleNamespace(new="after"),
        task_id="task:planner", transaction_id="transaction:planner",
    ), original, preimage


@pytest.mark.parametrize(
    ("operation", "policy", "move_mode", "mode", "roles", "expected"),
    [
        ("copy", "refuse", None, "apply", {"stage": fact("copy-stage", identity="30")}, "stage_to_destination"),
        ("rename", "refuse", None, "apply", {"source": None, "destination": "original"}, "destination_to_source"),
        ("move", "refuse", "saga", "apply", {"source": None, "destination": fact("published", identity="31")}, "stage_recovery_material"),
        ("copy", "refuse", None, "undo", {"source": fact("copy-current", identity="32"), "destination": fact("copy-destination", identity="33")}, "remove_recovery_role"),
        ("copy", "replace", None, "apply", {"destination": fact("published", identity="34"), "backup": "preimage"}, "destination_to_quarantine"),
        ("move", "replace", "saga", "undo", {"source": fact("restored", identity="35"), "destination": "preimage"}, "stage_recovery_material"),
    ],
)
def test_generalized_recovery_plans_cover_safe_refuse_replace_and_saga_rows(
    operation, policy, move_mode, mode, roles, expected
):
    request, original, preimage = planner_request(operation, policy, move_mode=move_mode)
    initial = state(source=original)
    normalized = {
        key: original if value == "original" else preimage if value == "preimage" else value
        for key, value in roles.items()
    }
    initial.update(normalized)
    durable = {f"owned_{index}": value for index, value in enumerate(initial.values()) if value is not None}
    store = PlannerStore(durable, move_mode=move_mode)
    transaction = {"result": {
        "source_postcondition": initial["source"],
        "destination_postcondition": initial["destination"],
    }}
    service = FileRecoveryService(store=store, bindings=None, authority_validator=lambda **_: True)
    plans, reasons = service._plans(transaction, request, mode, initial)
    assert plans["cancel"] is not None
    assert reasons["cancel"] is None
    assert expected in json.dumps(plans)


def uncertain_staged_edit(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    source = root / "proposal.txt"; source.write_text("before", encoding="utf-8")
    bindings = WindowsBindingRegistry()
    bindings.register_root(root_id="project:source", name="Source", native_path=root)
    selection = bindings.select_file(root_id="project:source", document_ref="proposal.txt")
    store = WorkStore(tmp_path / "work.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "recover-edit-apply", "objective": "Edit proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "source": selection.to_public_dict(),
        "operation": "edit", "destination": None,
        "edit": {"encoding": "utf-8", "old": "before", "new": "after"},
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = prepared["transaction"]["request"]
    transaction_id = prepared["transaction"]["transaction_id"]
    task_id = prepared["task"]["id"]
    store.mark_file_transaction_executing(task_id, transaction_id, prepared["transaction"]["request_sha256"])
    token = hashlib.sha256(transaction_id.encode()).hexdigest()[:32]
    stage_path = root / f".herizon-edit-stage-{token}.tmp"
    stage_path.write_text("after", encoding="utf-8")
    from li.capabilities.file_transaction_contracts import parse_file_transaction_request
    parsed_request = parse_file_transaction_request(request)
    observed = bindings.file_recovery_context(
        parsed_request, recovery_id="recovery:fixture", mode="apply"
    )["initial_state"]
    receipt = {
        "schema_version": "herizon.files.step-receipt/v1",
        "transaction_id": transaction_id, "task_id": task_id,
        "request_digest": parsed_request.digest, "ordinal": 2,
        "step_kind": "stage_edit", "verification": "CONFIRMED",
        "evidence": {"source": observed["source"], "staged": observed["stage"], "backup": None},
    }
    receipt_json = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    with store.connect() as db:
        db.execute(
            "UPDATE file_transaction_steps SET state='applied',receipt_json=?,receipt_sha256=? WHERE transaction_id=? AND ordinal=2",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(), transaction_id),
        )
    WorkStore(store.path).recover()
    FileReconciliationService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    ).reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": task_id,
        "transaction_id": transaction_id,
    }, authority_reference="authority:gateway-bearer")
    service = FileRecoveryService(
        store=store, bindings=bindings, authority_validator=lambda **_: True,
    )
    return service, store, task_id, transaction_id


def test_cross_root_recovery_revalidates_both_fixture_authorities(tmp_path):
    source_root = tmp_path / "source"; source_root.mkdir()
    destination_root = tmp_path / "destination"; destination_root.mkdir()
    source = source_root / "proposal.bin"; source.write_bytes(b"cross-root")
    bindings = WindowsBindingRegistry()
    bindings.register_root(
        root_id="project:source", name="Source", native_path=source_root
    )
    bindings.register_root(
        root_id="project:destination", name="Destination",
        native_path=destination_root,
    )
    selection = bindings.select_file(
        root_id="project:source", document_ref="proposal.bin"
    )
    calls = []

    def authorize(**context):
        calls.append(context)
        return context["project_id"] in {"project:source", "project:destination"}

    store = WorkStore(tmp_path / "cross-root.sqlite3")
    prepared = FileTransactionPreparationService(
        store=store, bindings=bindings, authority_validator=authorize,
    ).prepare({
        "schema_version": "herizon.file-transaction-proposal/v1",
        "request_key": "recover-cross-root-copy", "objective": "Copy proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "source": selection.to_public_dict(),
        "operation": "copy",
        "destination": {
            "root_id": "project:destination", "document_ref": "proposal.bin",
            "policy": "refuse",
        },
        "timeout_ms": 10_000,
    }, authority_reference="authority:gateway-bearer")
    request = prepared["transaction"]["request"]
    task_id = prepared["task"]["id"]
    transaction_id = prepared["transaction"]["transaction_id"]
    store.mark_file_transaction_executing(
        task_id, transaction_id, prepared["transaction"]["request_sha256"]
    )
    token = hashlib.sha256(transaction_id.encode("utf-8")).hexdigest()[:32]
    stage_path = destination_root / f".herizon-copy-stage-{token}.tmp"
    stage_path.write_bytes(source.read_bytes())
    from li.capabilities.file_transaction_contracts import parse_file_transaction_request
    parsed_request = parse_file_transaction_request(request)
    observed = bindings.file_recovery_context(
        parsed_request, recovery_id="recovery:cross-root-fixture", mode="apply"
    )["initial_state"]
    receipt = {
        "schema_version": "herizon.files.step-receipt/v1",
        "transaction_id": transaction_id, "task_id": task_id,
        "request_digest": parsed_request.digest, "ordinal": 1,
        "step_kind": "copy_stage", "verification": "CONFIRMED",
        "evidence": {"staged": observed["stage"]},
    }
    receipt_json = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    with store.connect() as db:
        db.execute(
            """UPDATE file_transaction_steps SET state='applied',receipt_json=?,
               receipt_sha256=? WHERE transaction_id=? AND ordinal=1""",
            (receipt_json, hashlib.sha256(receipt_json.encode()).hexdigest(), transaction_id),
        )
    WorkStore(store.path).recover()
    reconcile_payload = {
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": task_id,
        "transaction_id": transaction_id,
    }
    FileReconciliationService(
        store=store, bindings=bindings, authority_validator=authorize,
    ).reconcile(reconcile_payload, authority_reference="authority:gateway-bearer")
    calls.clear()
    options = FileRecoveryService(
        store=store, bindings=bindings, authority_validator=authorize,
    ).options({
        **reconcile_payload,
        "schema_version": "herizon.file-recovery-options/v1",
    }, authority_reference="authority:gateway-bearer")
    assert options["choices"]["finish"]["available"] is True
    assert {call["project_id"] for call in calls} == {
        "project:source", "project:destination",
    }


def test_checkpoint_material_requires_exact_active_permit_and_durable_lineage(tmp_path):
    service, store, task_id, transaction_id = uncertain_staged_edit(tmp_path)
    transaction = store.get_file_transaction(task_id, transaction_id)
    from li.capabilities.file_transaction_contracts import parse_file_transaction_request
    request = parse_file_transaction_request(transaction["request"])
    anchor = next(
        event for event in reversed(store.file_transaction_events(task_id, transaction_id))
        if event["kind"] == "reconciliation_observed"
    )
    recovery_id = "recovery:checkpoint-material-0001"
    initial = {
        "source": anchor["payload"]["observation"]["source"],
        "destination": anchor["payload"]["observation"]["destination"],
        "stage": anchor["payload"]["observation"]["staged"],
        "backup": anchor["payload"]["observation"]["backup"],
        "quarantine": anchor["payload"]["observation"]["quarantine"],
    }
    context = service.bindings.file_recovery_context(
        request, recovery_id=recovery_id, mode="apply", expected_state=initial,
    )
    material = {
        "kind": "content", "sha256": request.source.precondition.sha256,
        "bytes": request.source.precondition.bytes,
    }
    steps = [
        {"kind": "validate_recovery_state"},
        {"kind": "remove_recovery_role", "role": "stage"},
        {"kind": "stage_recovery_material", "material": material},
        {"kind": "verify_recovery_state"},
    ]
    recovery = {
        "schema_version": "herizon.files.recovery/v1",
        "recovery_id": recovery_id, "task_id": task_id,
        "transaction_id": transaction_id,
        "request_digest": request.digest, "undo_digest": None,
        "mode": "apply", "intent": "finish", "operation": "edit",
        "destination_policy": "none", "move_mode": None,
        "anchor_digest": anchor["payload_sha256"], "roots": context["roots"],
        "bindings": context["bindings"], "initial_state": initial,
        "target_state": {
            "source": {"kind": "initial", "role": "source"},
            "destination": None, "stage": {"kind": "created_stage"},
            "backup": None, "quarantine": None,
        },
        "steps": steps,
    }
    recovery_digest = file_recovery_record_digest(recovery)
    store.prepare_file_recovery(
        proposal(
            task_id=task_id, transaction_id=transaction_id,
            request_key="checkpoint-material-recovery",
        ),
        recovery, recovery_digest,
    )

    content = b"before"
    vault = FileCheckpointVault((tmp_path / "vault").resolve())
    checkpoint_id = "checkpoint:" + hashlib.sha256(
        f"{transaction_id}:source_preimage".encode()
    ).hexdigest()[:32]
    storage_ref, storage_sha256 = vault.store(
        transaction_id=transaction_id, checkpoint_id=checkpoint_id,
        content=content, expected_sha256=request.source.precondition.sha256,
        expected_bytes=len(content),
    )
    checkpoint_metadata = {
        "schema_version": "herizon.files.checkpoint/v1",
        "transaction_id": transaction_id, "task_id": task_id,
        "request_digest": request.digest, "step_ordinal": 1,
        "role": "source_preimage", "root_id": request.source.root_id,
        "document_ref": request.source.document_ref,
        "file": request.source.precondition.to_public_dict(),
        "storage_sha256": storage_sha256,
    }
    checkpoint_receipt = {
        "evidence": {"source": request.source.precondition.to_public_dict()}
    }
    checkpoint_metadata_json = json.dumps(
        checkpoint_metadata, sort_keys=True, separators=(",", ":")
    )
    checkpoint_receipt_json = json.dumps(
        checkpoint_receipt, sort_keys=True, separators=(",", ":")
    )
    with store.connect() as db:
        db.execute(
            """UPDATE file_transaction_steps SET state='applied',receipt_json=?,
               receipt_sha256=? WHERE transaction_id=? AND ordinal=1""",
            (checkpoint_receipt_json,
             hashlib.sha256(checkpoint_receipt_json.encode()).hexdigest(), transaction_id),
        )
        db.execute(
            """INSERT INTO file_transaction_checkpoints(
               checkpoint_id,transaction_id,task_id,step_ordinal,role,state,
               metadata_json,metadata_sha256,storage_ref,created_at)
               VALUES(?,?,?,?,?,'verified',?,?,?,?)""",
            (checkpoint_id, transaction_id, task_id, 1, "source_preimage",
             checkpoint_metadata_json,
             hashlib.sha256(checkpoint_metadata_json.encode()).hexdigest(),
             storage_ref, time.time()),
        )

    claimed = store.mark_file_recovery_executing(
        task_id, transaction_id, recovery_id, recovery_digest
    )
    durable_state = initial
    for ordinal in (0, 1):
        ready = store.mark_file_recovery_step_ready(
            task_id, transaction_id, recovery_id, ordinal, recovery_digest,
            claimed["execution_session"],
        )
        store.permit_file_recovery_step(
            task_id, transaction_id, recovery_id, ordinal, recovery_digest,
            claimed["execution_session"], ready["step_token"],
        )
        after = copy.deepcopy(durable_state)
        if ordinal == 1:
            after["stage"] = None
        receipt = {
            "schema_version": "herizon.files.recovery-step-receipt/v1",
            "recovery_id": recovery_id, "task_id": task_id,
            "transaction_id": transaction_id, "anchor_digest": recovery["anchor_digest"],
            "recovery_digest": recovery_digest, "ordinal": ordinal,
            "step": steps[ordinal], "verification": "CONFIRMED",
            "evidence": {"before": durable_state, "after": after},
        }
        store.complete_file_recovery_step(
            task_id, transaction_id, recovery_id, ordinal, recovery_digest,
            claimed["execution_session"], ready["step_token"], receipt,
        )
        durable_state = after
    ready = store.mark_file_recovery_step_ready(
        task_id, transaction_id, recovery_id, 2, recovery_digest,
        claimed["execution_session"],
    )
    material_service = FileRecoveryService(
        store=store, bindings=service.bindings,
        authority_validator=lambda **_: True,
        checkpoint_service=SimpleNamespace(vault=vault),
    )
    arguments = {
        "task_id": task_id, "transaction_id": transaction_id,
        "recovery_id": recovery_id, "ordinal": 2,
        "recovery_digest": recovery_digest,
        "execution_session": claimed["execution_session"],
        "step_token": ready["step_token"],
    }
    with pytest.raises(FileRecoveryError, match="unavailable"):
        material_service.material(**{**arguments, "step_token": "x" * 43})
    result = material_service.material(**arguments)
    assert result == {
        "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
        "content_base64": "YmVmb3Jl",
    }


def test_prepare_recovery_is_anchor_unique_replay_safe_and_publicly_redacted(tmp_path):
    service, store, task_id, transaction_id = uncertain_staged_edit(tmp_path)
    options = service.options({
        "schema_version": "herizon.file-recovery-options/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": task_id,
        "transaction_id": transaction_id,
    }, authority_reference="authority:gateway-bearer")
    assert options["choices"] == {
        "finish": {"available": True, "reason": None},
        "cancel": {"available": True, "reason": None},
    }
    payload = proposal(task_id=task_id, transaction_id=transaction_id)
    first = service.prepare(payload, authority_reference="authority:gateway-bearer")
    replay = service.prepare(payload, authority_reference="authority:gateway-bearer")
    assert first["admitted"] is True and replay["admitted"] is False
    assert first["execution_grant"]["recovery_digest"] == replay["execution_grant"]["recovery_digest"]
    with pytest.raises(FileRecoveryError, match="different work"):
        service.prepare(proposal(
            task_id=task_id, transaction_id=transaction_id,
            request_key="recover-edit-conflict", intent="cancel",
        ), authority_reference="authority:gateway-bearer")

    app = FastAPI()
    app.include_router(work_router(
        lambda: SimpleNamespace(store=store),
        file_recovery_service_provider=lambda: service,
    ))
    response = TestClient(app).post("/v1/goals/file-transactions/recovery/prepare", json=payload)
    assert response.status_code == 200
    public = response.json()["recovery"]
    assert set(public) == {
        "recovery_id", "task_id", "transaction_id", "state", "mode", "intent",
        "anchor_digest", "created_at", "updated_at",
    }
    assert all(secret not in json.dumps(public).lower() for secret in (
        "native_path", "bindings", "initial_state", "session", "token",
    ))


def test_recovery_routes_reject_wrong_transaction_before_any_state_change(tmp_path):
    service, store, task_id, transaction_id, prepared = prepared_recovery(tmp_path)
    grant = prepared["execution_grant"]
    recovery_id = grant["recovery_id"]
    wrong_transaction = "transaction:wrong-lineage-0001"
    app = FastAPI()
    app.include_router(work_router(
        lambda: SimpleNamespace(store=store),
        file_recovery_service_provider=lambda: service,
    ))
    client = TestClient(app)
    base = f"/v1/goals/{task_id}/file-transactions"
    wrong = f"{base}/{wrong_transaction}/recoveries/{recovery_id}"
    correct = f"{base}/{transaction_id}/recoveries/{recovery_id}"
    digest_body = {"recovery_digest": grant["recovery_digest"]}

    assert client.post(f"{wrong}/executing", json=digest_body).status_code == 404
    assert store.get_file_recovery(task_id, recovery_id)["state"] == "prepared"
    claim = client.post(f"{correct}/executing", json=digest_body)
    assert claim.status_code == 200
    session = claim.json()["execution_session"]
    session_body = {**digest_body, "execution_session": session}

    assert client.post(f"{wrong}/abort", json=session_body).status_code == 404
    assert store.get_file_recovery(task_id, recovery_id)["state"] == "recovering"
    assert client.post(f"{wrong}/steps/0/ready", json=session_body).status_code == 404
    assert store.file_recovery_steps(task_id, recovery_id)[0]["state"] == "planned"

    ready = client.post(f"{correct}/steps/0/ready", json=session_body)
    assert ready.status_code == 200
    token = ready.json()["step_token"]
    permit_body = {**session_body, "step_token": token}
    assert client.post(f"{wrong}/steps/0/material", json=permit_body).status_code == 409
    assert client.post(f"{wrong}/steps/0/permit", json=permit_body).status_code == 404
    assert store.file_recovery_steps(task_id, recovery_id)[0]["state"] == "ready"

    assert client.post(f"{correct}/steps/0/permit", json=permit_body).status_code == 200
    step_receipt = {
        "schema_version": "herizon.files.recovery-step-receipt/v1",
        "recovery_id": recovery_id, "task_id": task_id,
        "transaction_id": transaction_id,
        "anchor_digest": grant["anchor_digest"],
        "recovery_digest": grant["recovery_digest"], "ordinal": 0,
        "step": grant["steps"][0], "verification": "CONFIRMED",
        "evidence": {"before": grant["initial_state"], "after": grant["initial_state"]},
    }
    assert client.post(
        f"{wrong}/steps/0/receipt",
        json={**permit_body, "receipt": step_receipt},
    ).status_code == 404
    assert store.file_recovery_steps(task_id, recovery_id)[0]["receipt"] is None

    terminal = {
        "schema_version": "herizon.files.recovery-receipt/v1",
        "recovery_id": recovery_id, "task_id": task_id,
        "transaction_id": transaction_id,
        "anchor_digest": grant["anchor_digest"],
        "recovery_digest": grant["recovery_digest"],
        "mode": grant["mode"], "intent": grant["intent"],
        "effect_state": "uncertain", "final_state": grant["initial_state"],
        "verification": "UNCERTAIN", "error_code": "NATIVE_RECOVERY_UNCERTAIN",
    }
    assert client.post(
        f"{wrong}/receipt",
        json={**session_body, "receipt": terminal},
    ).status_code == 404
    assert store.get_file_recovery(task_id, recovery_id)["receipt"] is None


def prepared_recovery(tmp_path):
    service, store, task_id, transaction_id = uncertain_staged_edit(tmp_path)
    result = service.prepare(
        proposal(task_id=task_id, transaction_id=transaction_id),
        authority_reference="authority:gateway-bearer",
    )
    return service, store, task_id, transaction_id, result


def test_premutation_abort_releases_same_recovery_for_fresh_claim(tmp_path):
    service, store, task_id, _, prepared = prepared_recovery(tmp_path)
    grant = prepared["execution_grant"]
    recovery_id = grant["recovery_id"]
    claimed = store.mark_file_recovery_executing(
        task_id, grant["transaction_id"], recovery_id, grant["recovery_digest"]
    )
    ready = store.mark_file_recovery_step_ready(
        task_id, grant["transaction_id"], recovery_id, 0,
        grant["recovery_digest"], claimed["execution_session"]
    )
    store.permit_file_recovery_step(
        task_id, grant["transaction_id"], recovery_id, 0, grant["recovery_digest"],
        claimed["execution_session"], ready["step_token"],
    )
    aborted = store.abort_file_recovery(
        task_id, grant["transaction_id"], recovery_id,
        grant["recovery_digest"], claimed["execution_session"]
    )
    assert aborted["state"] == "prepared"
    replay = service.prepare(
        proposal(task_id=task_id, transaction_id=grant["transaction_id"]),
        authority_reference="authority:gateway-bearer",
    )
    assert replay["admitted"] is False
    claimed_again = store.mark_file_recovery_executing(
        task_id, grant["transaction_id"], recovery_id, grant["recovery_digest"]
    )
    assert claimed_again["execution_claimed"] is True
    assert claimed_again["execution_session"] != claimed["execution_session"]


def test_prepared_replay_renews_deadline_through_actual_step_permit(tmp_path, monkeypatch):
    service, store, task_id, transaction_id, prepared = prepared_recovery(tmp_path)
    grant = prepared["execution_grant"]
    delayed_now = time.time() + 20
    monkeypatch.setattr("li.work_store.time.time", lambda: delayed_now)

    replay = service.prepare(
        proposal(task_id=task_id, transaction_id=transaction_id),
        authority_reference="authority:gateway-bearer",
    )
    assert replay["admitted"] is False
    claimed = store.mark_file_recovery_executing(
        task_id, grant["transaction_id"], grant["recovery_id"], grant["recovery_digest"]
    )
    ready = store.mark_file_recovery_step_ready(
        task_id, grant["transaction_id"], grant["recovery_id"], 0,
        grant["recovery_digest"],
        claimed["execution_session"],
    )
    permitted = store.permit_file_recovery_step(
        task_id, grant["transaction_id"], grant["recovery_id"], 0,
        grant["recovery_digest"],
        claimed["execution_session"], ready["step_token"],
    )
    assert permitted["state"] == "running"


def test_restart_marks_recovery_uncertain_and_revokes_one_use_authority(tmp_path):
    _, store, task_id, _, prepared = prepared_recovery(tmp_path)
    grant = prepared["execution_grant"]
    claimed = store.mark_file_recovery_executing(
        task_id, grant["transaction_id"], grant["recovery_id"], grant["recovery_digest"]
    )
    ready = store.mark_file_recovery_step_ready(
        task_id, grant["transaction_id"], grant["recovery_id"], 0,
        grant["recovery_digest"],
        claimed["execution_session"],
    )
    store.permit_file_recovery_step(
        task_id, grant["transaction_id"], grant["recovery_id"], 0,
        grant["recovery_digest"],
        claimed["execution_session"], ready["step_token"],
    )
    restarted = WorkStore(store.path)
    restarted.recover()
    assert restarted.get_file_recovery(task_id, grant["recovery_id"])["state"] == "uncertain"
    with pytest.raises(ValueError, match="not active"):
        restarted.mark_file_recovery_step_ready(
            task_id, grant["transaction_id"], grant["recovery_id"], 0,
            grant["recovery_digest"],
            claimed["execution_session"],
        )


def test_uncertain_recovery_receipt_requires_mutation_and_last_durable_state(tmp_path):
    service, store, task_id, transaction_id, prepared = prepared_recovery(tmp_path)
    grant = prepared["execution_grant"]
    recovery_id = grant["recovery_id"]
    claimed = store.mark_file_recovery_executing(
        task_id, grant["transaction_id"], recovery_id, grant["recovery_digest"]
    )
    terminal = {
        "schema_version": "herizon.files.recovery-receipt/v1",
        "recovery_id": recovery_id, "task_id": task_id,
        "transaction_id": grant["transaction_id"],
        "anchor_digest": grant["anchor_digest"],
        "recovery_digest": grant["recovery_digest"],
        "mode": grant["mode"], "intent": grant["intent"],
        "effect_state": "uncertain", "final_state": grant["initial_state"],
        "verification": "UNCERTAIN", "error_code": "NATIVE_RECOVERY_UNCERTAIN",
    }
    with pytest.raises(ValueError, match="before a mutation"):
        store.record_file_recovery_receipt(
            task_id, grant["transaction_id"], recovery_id, grant["recovery_digest"],
            claimed["execution_session"], terminal,
        )
    for ordinal in (0, 1):
        ready = store.mark_file_recovery_step_ready(
            task_id, grant["transaction_id"], recovery_id, ordinal,
            grant["recovery_digest"],
            claimed["execution_session"],
        )
        store.permit_file_recovery_step(
            task_id, grant["transaction_id"], recovery_id, ordinal,
            grant["recovery_digest"],
            claimed["execution_session"], ready["step_token"],
        )
        if ordinal == 0:
            receipt = {
                "schema_version": "herizon.files.recovery-step-receipt/v1",
                "recovery_id": recovery_id, "task_id": task_id,
                "transaction_id": grant["transaction_id"],
                "anchor_digest": grant["anchor_digest"],
                "recovery_digest": grant["recovery_digest"], "ordinal": 0,
                "step": grant["steps"][0], "verification": "CONFIRMED",
                "evidence": {"before": grant["initial_state"], "after": grant["initial_state"]},
            }
            store.complete_file_recovery_step(
                task_id, grant["transaction_id"], recovery_id, 0,
                grant["recovery_digest"],
                claimed["execution_session"], ready["step_token"], receipt,
            )
    forged = copy.deepcopy(terminal)
    forged["final_state"]["source"] = fact("forged", identity="99")
    with pytest.raises(ValueError, match="last durable"):
        store.record_file_recovery_receipt(
            task_id, grant["transaction_id"], recovery_id, grant["recovery_digest"],
            claimed["execution_session"], forged,
        )
    recorded, created = store.record_file_recovery_receipt(
        task_id, grant["transaction_id"], recovery_id, grant["recovery_digest"],
        claimed["execution_session"], terminal,
    )
    assert created is True and recorded["state"] == "uncertain"
    options_payload = {
        "schema_version": "herizon.file-recovery-options/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": task_id,
        "transaction_id": transaction_id,
    }
    with pytest.raises(FileRecoveryError, match="fresh reconciliation"):
        service.options(
            options_payload, authority_reference="authority:gateway-bearer"
        )
    reconciled = FileReconciliationService(
        store=store, bindings=service.bindings,
        authority_validator=lambda **_: True,
    ).reconcile({
        "schema_version": "herizon.file-transaction-reconciliation/v1",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001", "task_id": task_id,
        "transaction_id": transaction_id,
    }, authority_reference="authority:gateway-bearer")
    assert reconciled["recorded"] is True
    refreshed = service.options(
        options_payload, authority_reference="authority:gateway-bearer"
    )
    assert refreshed["anchor_digest"] != grant["anchor_digest"]
