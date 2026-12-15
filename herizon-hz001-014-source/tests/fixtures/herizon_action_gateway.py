"""Isolated real-loopback fixture for the Windows action acceptance test."""
from __future__ import annotations

import os
from pathlib import Path
import re
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn

from li.capabilities.action_runtime import (
    AUTHORITY_REFERENCE,
    WindowsActionRuntime,
    build_windows_binding_registry,
)
from li.capabilities.file_reconciliation_service import FileReconciliationService
from li.capabilities.file_recovery_service import FileRecoveryService
from li.capabilities.file_transaction_service import FileTransactionPreparationService
from li.capabilities.file_undo_service import FileUndoPreparationService
from li.work_store import WorkStore
from server.work_api import work_router


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


root = Path(required("HERIZON_ACTION_ROOT")).resolve(strict=True)
root_id = required("HERIZON_ACTION_ROOT_ID")
if not root.is_dir() or root_id != "project:observer-fixture":
    raise RuntimeError("Primary action root must be the explicit observer fixture")
secondary_root_value = os.environ.get("HERIZON_ACTION_SECONDARY_ROOT")
secondary_root_id = os.environ.get("HERIZON_ACTION_SECONDARY_ROOT_ID")
if (secondary_root_value is None) != (secondary_root_id is None):
    raise RuntimeError("Secondary action root and ID must be provided together")
projects = [SimpleNamespace(id=root_id, name="Observer fixture", root=str(root))]
if secondary_root_value is not None and secondary_root_id is not None:
    secondary_root = Path(secondary_root_value).resolve(strict=True)
    if (
        not secondary_root.is_dir()
        or secondary_root_id != "project:cross-volume-fixture"
        or secondary_root == root
    ):
        raise RuntimeError("Secondary action root must be the distinct cross-volume fixture")
    projects.append(SimpleNamespace(
        id=secondary_root_id,
        name="Cross-volume fixture",
        root=str(secondary_root),
    ))
token = required("HERIZON_ACTION_TOKEN")
if re.fullmatch(r"[0-9a-f]{64}", token) is None:
    raise RuntimeError("Action gateway token must be a fresh 256-bit hexadecimal value")
database = Path(required("HERIZON_ACTION_DB")).resolve(strict=False)
if database.resolve(strict=False).parent != root.parent:
    raise RuntimeError("Action database must be a sibling of the primary fixture root")
port = int(required("HERIZON_ACTION_PORT"))
if not 1 <= port <= 65535 or port == 8077:
    raise RuntimeError("Action gateway port must be isolated and valid")
store = WorkStore(database)
enable_notepad = os.environ.get("HERIZON_ACTION_ENABLE_NOTEPAD")
if enable_notepad not in {None, "1"}:
    raise RuntimeError("HERIZON_ACTION_ENABLE_NOTEPAD must be absent or exactly 1")
if enable_notepad == "1":
    bindings = build_windows_binding_registry(
        projects=projects,
        desktop_resolver=lambda: root / ".fixture-desktop-disabled",
    )
else:
    bindings = build_windows_binding_registry(
        projects=projects,
        signature_verifier=lambda _path: {"status": "invalid"},
        environment={},
        packaged_notepad_resolver=lambda _environment: None,
        desktop_resolver=lambda: root / ".fixture-desktop-disabled",
    )
fixture_root_ids = frozenset(project.id for project in projects)


def fixture_file_authority_validator(
    *,
    reference: str,
    requester_kind: str,
    requester_id: str,
    conversation_id: str,
    project_id: str,
) -> bool:
    """Authorize only this process's explicit file-transaction fixture roots."""
    return (
        reference == AUTHORITY_REFERENCE
        and requester_kind == "operator_ui"
        and requester_id == "desktop-main"
        and conversation_id == "conversation-loopback-file-transaction"
        and project_id in fixture_root_ids
        and bindings.has_root(project_id)
    )


runtime = WindowsActionRuntime(
    store=store,
    bindings=bindings,
    conversation_project_lookup=lambda conversation_id: (
        conversation_id in {
            "conversation-loopback-0001",
            "conversation-loopback-stale",
            "conversation-loopback-wrong-app",
            "conversation-loopback-file-transaction",
        },
        "project:observer-fixture",
    ),
)
# The production runtime deliberately binds a conversation to one project. This
# isolated fixture must exercise an explicitly selected second root, so only its
# file transaction services receive the fixture-scoped multi-root authority.
runtime.file_transactions = FileTransactionPreparationService(
    store=store,
    bindings=bindings,
    authority_validator=fixture_file_authority_validator,
)
runtime.file_undos = FileUndoPreparationService(
    store=store,
    bindings=bindings,
    authority_validator=fixture_file_authority_validator,
)
runtime.file_reconciliation = FileReconciliationService(
    store=store,
    bindings=bindings,
    authority_validator=fixture_file_authority_validator,
)
runtime.file_recovery = FileRecoveryService(
    store=store,
    bindings=bindings,
    authority_validator=fixture_file_authority_validator,
    checkpoint_service=runtime.file_checkpoints,
)


class Engine:
    def __init__(self):
        self.store = store


engine = Engine()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
server: uvicorn.Server | None = None
conversation = {
    "id": "conversation-loopback-file-transaction",
    "title": "File transaction acceptance",
    "created_at": "2026-09-07T12:00:00Z",
    "updated_at": "2026-09-07T12:00:00Z",
    "pinned": False,
    "archived_at": None,
    "active_branch_id": None,
}


@app.on_event("startup")
async def ready_marker():
    print("HERIZON_ACTION_GATEWAY_READY", flush=True)


@app.middleware("http")
async def bearer_only(request: Request, call_next):
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        return JSONResponse({"detail": "loopback required"}, status_code=400)
    if request.headers.get("authorization") != f"Bearer {token}":
        return JSONResponse({"detail": "authentication required"}, status_code=401)
    return await call_next(request)


@app.get("/health")
async def health():
    return {
        "ok": True,
        "loaded": ["e2e-local"],
        "vram": {"used_mib": 0, "free_mib": 16300, "util_pct": 0, "total_mib": 16300},
    }


@app.get("/v1/desktop/catalog")
async def catalog():
    names = [
        (1, "farm/current:e2e-local", "Isolated E2E local model"),
        (2, "farm/current:qwen36-q3-16k", "Qwen 3.6 27B, 16K"),
        (3, "farm/arm:arm25", "Qwen 3.5 4B test and fix"),
        (4, "farm/arm:arm12", "Qwen 3.5 4B + Polaris 4B + Coder 3B"),
        (5, "farm/arm:arm06", "Polaris 4B + Qwen 3.5 4B"),
        (6, "farm/current:qwen38-q2-16k", "Qwen 3.8 27B, 16K"),
        (7, "farm/experimental:qwen35_2x9b", "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (sequential, 32K each)"),
        (8, "farm/experimental:business_crew", "Work crew - 7B manager, three coder/reviewer pairs"),
        (9, "farm/experimental:qwen35_9b_q5", "Qwen 3.5 9B Q5 + Qwen 3.5 4B"),
        (10, "farm/experimental:coder14_4b", "Qwen 2.5 Coder 14B Q4 + Qwen 3.5 4B"),
        (11, "farm/experimental:qwen3_14b_q5", "Qwen 3 14B Q5 + Qwen 3.5 4B"),
        (12, "farm/experimental:qwen35_dual9b", "Dual 9B - Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4"),
    ]
    return {"data": [{
        "number": number,
        "group": "primary" if number <= 5 else "experimental",
        "route": route,
        "display_name": display_name,
        "available": True,
        "loaded": number == 1,
        "reason": None if number <= 5 else "Manual fixture route",
        "manual_only": number > 5,
        "capabilities": ["completion", "read", "write"],
    } for number, route, display_name in names]}


@app.get("/v1/desktop/status")
async def desktop_status():
    return {
        "selection": {"route": "farm/current:e2e-local"},
        "managed": {"kind": "missing"},
        "residency": ["e2e-local"],
        "tournament": {"running": False},
        "project": {"id": root_id, "name": "Observer fixture"},
        "discovery": {
            "status": "complete",
            "truth": "COMPLETE",
            "mode": "isolated_fixture",
            "bounds": {"retrieval_count": 0, "complete": True},
        },
    }


@app.get("/v1/settings")
async def settings():
    return {
        "default_model": "farm/current:e2e-local",
        "default_context": 16384,
        "temperature": 0.2,
        "notifications": False,
    }


@app.get("/v1/projects")
async def projects():
    return {
        "data": [{"id": project.id, "name": project.name} for project in projects],
        "current_id": root_id,
    }


@app.get("/v1/projects/current")
async def current_project():
    return {"id": root_id, "name": "Observer fixture"}


@app.get("/v1/conversations")
async def conversations():
    return {"data": [conversation]}


@app.post("/__fixture/shutdown")
async def fixture_shutdown():
    if server is None:
        return JSONResponse({"detail": "fixture server unavailable"}, status_code=503)
    server.should_exit = True
    return {"closing": True}


@app.post("/v1/conversations/{conversation_id}/resume")
async def resume_conversation(conversation_id: str):
    if conversation_id != conversation["id"]:
        return JSONResponse({"detail": "missing conversation"}, status_code=404)
    return {"conversation": conversation, "messages": []}


app.include_router(work_router(
    lambda: engine,
    action_service_provider=lambda: runtime.service,
    file_transaction_service_provider=lambda: runtime.file_transactions,
    file_undo_service_provider=lambda: runtime.file_undos,
    file_checkpoint_service_provider=lambda: runtime.file_checkpoints,
    file_reconciliation_service_provider=lambda: runtime.file_reconciliation,
    file_recovery_service_provider=lambda: runtime.file_recovery,
    action_authority_reference=AUTHORITY_REFERENCE,
))


if __name__ == "__main__":
    server = uvicorn.Server(uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
    ))
    server.run()
