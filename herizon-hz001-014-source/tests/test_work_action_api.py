import asyncio
import hashlib
import json
from pathlib import Path

import httpx

from li.capabilities.action_service import ActionPreparationService
from li.capabilities.file_transaction_service import FileTransactionPreparationService
from li.capabilities.windows_bindings import WindowsBindingRegistry
from li.work_store import WorkStore
from server.work_api import work_router


FIXTURES = Path(__file__).parent / "fixtures" / "herizon_actions" / "v1"


def build_api(tmp_path):
    from fastapi import FastAPI

    root = tmp_path / "root"
    root.mkdir()
    document = root / "proposal.txt"
    document.write_text("proposal", encoding="utf-8")
    executable = tmp_path / "Editor.exe"
    executable.write_bytes(b"editor")
    bindings = WindowsBindingRegistry(
        signature_verifier=lambda path: {
            "status": "valid", "signer": "Fixture", "source": "fixture"
        }
    )
    bindings.register_root(
        root_id="project:fixture", name="Fixture", native_path=root
    )
    bindings.register_application(
        app_id="windows.fixture-editor",
        name="Fixture Editor",
        executable_path=executable,
        supported_extensions=(".txt",),
        expected_process_names=("Editor.exe",),
        installed="OBSERVED",
        callable="OBSERVED",
        tested="NOT_CHECKED",
        provenance="fixture.explicit",
    )
    selection = bindings.select_file(
        root_id="project:fixture", document_ref="proposal.txt"
    )
    store = WorkStore(tmp_path / "work.sqlite3")

    class Engine:
        def __init__(self):
            self.store = store
            self.resumes = 0

        async def resume(self, task_id):
            self.resumes += 1
            return self.store.get_task(task_id)

    engine = Engine()
    service = ActionPreparationService(
        store=store,
        bindings=bindings,
        authority_validator=lambda **context: context["reference"] == "authority:gateway-bearer",
    )
    file_service = FileTransactionPreparationService(
        store=store,
        bindings=bindings,
        authority_validator=lambda **context: (
            context["reference"] == "authority:gateway-bearer"
            and context["conversation_id"] == "conversation-0001"
            and context["project_id"] == "project:fixture"
        ),
    )
    app = FastAPI()
    app.include_router(
        work_router(
            lambda: engine,
            action_service_provider=lambda: service,
            file_transaction_service_provider=lambda: file_service,
        )
    )
    return app, engine, store, selection, document, executable


def proposal(selection_id):
    return {
        "schema_version": "herizon.action-proposal/v1",
        "request_key": "open-proposal-0001",
        "objective": "Open the selected proposal",
        "requester": {"kind": "operator_ui", "id": "desktop-main"},
        "conversation_id": "conversation-0001",
        "project_id": "project:fixture",
        "selection_id": selection_id,
        "app_id": "windows.fixture-editor",
        "timeout_ms": 5000,
    }


def receipt_for(action):
    payload = json.loads(
        (FIXTURES / "valid-observed-receipt.json").read_text(encoding="utf-8")
    )
    request = action["request"]
    payload["task_id"] = request["task_id"]
    payload["action_id"] = request["action_id"]
    payload["request_digest"] = action["request_sha256"]
    payload["observation"]["app_id"] = request["target"]["app_id"]
    payload["observation"]["executable_sha256"] = request["target"]["executable_sha256"]
    payload["observation"]["document_ref"] = request["target"]["document_ref"]
    return payload


def test_prepare_execute_receipt_and_reopen_round_trip_without_coordinator_resume(tmp_path):
    app, engine, store, selection, document, executable = build_api(tmp_path)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            prepared = await client.post(
                "/v1/goals/actions/prepare", json=proposal(selection.selection_id)
            )
            assert prepared.status_code == 200, prepared.text
            body = prepared.json()
            assert body["admitted"] is True
            assert "root" not in body["task"]
            assert body["execution_grant"]["document_path"] == str(document.resolve())
            assert body["execution_grant"]["executable_path"] == str(executable.resolve())
            task_id = body["task"]["id"]
            action_id = body["action"]["action_id"]
            digest = body["action"]["request_sha256"]
            assert engine.resumes == 0

            replay = await client.post(
                "/v1/goals/actions/prepare", json=proposal(selection.selection_id)
            )
            assert replay.status_code == 200
            assert replay.json()["admitted"] is False
            assert replay.json()["action"]["action_id"] == action_id

            executing = await client.post(
                f"/v1/goals/{task_id}/actions/{action_id}/executing",
                json={"request_digest": digest},
            )
            assert executing.status_code == 200
            assert executing.json()["state"] == "executing"

            observed = await client.post(
                f"/v1/goals/{task_id}/actions/{action_id}/receipt",
                json=receipt_for(executing.json()),
            )
            assert observed.status_code == 200, observed.text
            assert observed.json()["state"] == "observed"
            assert observed.json()["receipt"]["verification"] == "PASS"

            task_view = await client.get(f"/v1/goals/{task_id}")
            assert task_view.status_code == 200
            assert task_view.json()["actions"][0]["state"] == "observed"
            assert task_view.json()["actions"][0]["receipt"]["verification"] == "PASS"

            listed = await client.get(f"/v1/goals/{task_id}/actions")
            fetched = await client.get(f"/v1/goals/{task_id}/actions/{action_id}")
            assert listed.json()["actions"] == [fetched.json()]
            assert store.get_task(task_id)["phase"] == "completed"
            return task_id, action_id

    task_id, action_id = asyncio.run(run())
    reopened = WorkStore(store.path)
    assert reopened.get_action(task_id, action_id)["state"] == "observed"


def test_api_statuses_and_redaction_fail_closed(tmp_path):
    app, _, store, selection, _, _ = build_api(tmp_path)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            malformed = proposal(selection.selection_id)
            malformed["executable"] = r"C:\Windows\System32\cmd.exe"
            assert (await client.post("/v1/goals/actions/prepare", json=malformed)).status_code == 422
            assert store.list_tasks() == []

            prepared = (
                await client.post(
                    "/v1/goals/actions/prepare", json=proposal(selection.selection_id)
                )
            ).json()
            task_id = prepared["task"]["id"]
            action_id = prepared["action"]["action_id"]
            digest = prepared["action"]["request_sha256"]
            assert "executable_path" not in json.dumps(prepared["action"])
            assert str(tmp_path) not in json.dumps(prepared["action"])

            wrong_task = await client.get(
                f"/v1/goals/not-the-task/actions/{action_id}"
            )
            assert wrong_task.status_code == 404
            extra = await client.post(
                f"/v1/goals/{task_id}/actions/{action_id}/executing",
                json={"request_digest": digest, "command": "cmd.exe"},
            )
            assert extra.status_code in {409, 422}

            await client.post(
                f"/v1/goals/{task_id}/actions/{action_id}/executing",
                json={"request_digest": digest},
            )
            forged = receipt_for(prepared["action"])
            forged["request_digest"] = "9" * 64
            response = await client.post(
                f"/v1/goals/{task_id}/actions/{action_id}/receipt", json=forged
            )
            assert response.status_code == 422

            conflict = proposal(selection.selection_id)
            conflict["objective"] = "Different work under the same key"
            assert (
                await client.post("/v1/goals/actions/prepare", json=conflict)
            ).status_code == 409

    asyncio.run(run())


def test_inventory_and_selection_are_registered_root_relative_and_redacted(tmp_path):
    app, _, _, selection, _, _ = build_api(tmp_path)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            inventory = await client.get("/v1/goals/actions/inventory")
            assert inventory.status_code == 200
            assert inventory.json()["coverage"] == "explicit_bindings_only"
            assert str(tmp_path) not in inventory.text

            selected = await client.post(
                "/v1/goals/actions/select",
                json={"root_id": "project:fixture", "document_ref": "proposal.txt"},
            )
            assert selected.status_code == 200, selected.text
            assert selected.json()["selection"]["selection_id"] == selection.selection_id
            assert selected.json()["applications"][0]["app_id"] == "windows.fixture-editor"
            assert str(tmp_path) not in selected.text

            escaped = await client.post(
                "/v1/goals/actions/select",
                json={"root_id": "project:fixture", "document_ref": "../outside.txt"},
            )
            assert escaped.status_code == 403
            extra = await client.post(
                "/v1/goals/actions/select",
                json={"root_id": "project:fixture", "document_ref": "proposal.txt", "path": "C:/secret"},
            )
            assert extra.status_code == 422

    asyncio.run(run())


def test_read_text_returns_exact_public_selection_without_native_path(tmp_path):
    app, _, _, _, document, _ = build_api(tmp_path)
    document.write_bytes(b"current text\n")

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/goals/actions/read-text",
                json={
                    "conversation_id": "conversation-0001",
                    "root_id": "project:fixture",
                    "document_ref": "proposal.txt",
                },
            )
            assert response.status_code == 200, response.text
            body = response.json()
            encoded = b"current text\n"
            assert body["text"] == encoded.decode("utf-8")
            assert body["utf8_bytes"] == len(encoded)
            assert body["sha256"] == hashlib.sha256(encoded).hexdigest()
            assert body["selection"]["precondition"]["sha256"] == body["sha256"]
            assert str(tmp_path) not in response.text

            extra = await client.post(
                "/v1/goals/actions/read-text",
                json={
                    "conversation_id": "conversation-0001",
                    "root_id": "project:fixture",
                    "document_ref": "proposal.txt",
                    "path": str(document),
                },
            )
            assert extra.status_code == 422

            denied = await client.post(
                "/v1/goals/actions/read-text",
                json={
                    "conversation_id": "conversation-other",
                    "root_id": "project:fixture",
                    "document_ref": "proposal.txt",
                },
            )
            assert denied.status_code == 403

    asyncio.run(run())
