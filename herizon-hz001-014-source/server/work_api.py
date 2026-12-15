"""Goal routes inherit the gateway's bearer authentication policy."""
from __future__ import annotations

import asyncio
import re
from fastapi import APIRouter, HTTPException, Request
from li.capabilities.file_transaction_contracts import FileTransactionContractError

_TASK_ROOT_FIELDS = frozenset(("root", "workspace", "execution_root"))
_REQUEST_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_ROUTES = frozenset(("auto", "local", "factory", "qwen", "gemini"))
_ACCESS_MODES = frozenset(("autonomous", "operator_required", "unavailable"))
_PHASE_MESSAGES = {
    "queued": "Task queued.", "preparing": "Preparing authorized task.",
    "routed": "Task route selected.", "executing": "Authorized task is running.",
    "operator_required": "Operator action is required.", "verifying": "Checking task evidence.",
    "paused": "Task is paused.", "cancel_requested": "Task cancellation is in progress.",
    "completed": "Task completed.", "partial": "Task has partial results.",
    "failed": "Task could not complete.", "cancelled": "Task was cancelled.",
}
_REASON_MESSAGES = {
    "Qwen personal access is operator-mediated; backend CLI, auth-cache, and paid API fallback are prohibited.": "Qwen requires an operator-mediated interactive session.",
    "Gemini personal access is operator-mediated; backend CLI, auth-cache, and paid API fallback are prohibited.": "Gemini requires an operator-mediated interactive session.",
    "Local route selected because personal subscription providers are not autonomous; subscription status remains NOT_CHECKED.": "Local route selected; subscription providers are not autonomous.",
    "Local route selected from the supplied capability snapshot.": "Local route selected from the recorded capability snapshot.",
    "local is explicitly unavailable in the provider snapshot.": "Local route is currently unavailable.",
    "local capability snapshot is malformed.": "Local route capability status is unavailable.",
    "local lacks required task capabilities.": "Local route lacks a required task capability.",
    "Factory route requires the factory capability.": "Factory route requires explicit Factory capability.",
    "Factory route has no configured canonical adapter.": "Factory route is not configured.",
}

def work_router(
    engine_provider,
    project_store_provider=None,
    action_service_provider=None,
    file_transaction_service_provider=None,
    file_undo_service_provider=None,
    file_checkpoint_service_provider=None,
    file_reconciliation_service_provider=None,
    file_recovery_service_provider=None,
    action_authority_reference="authority:gateway-bearer",
) -> APIRouter:
    router = APIRouter(prefix="/v1/goals")

    def checked(call):
        try: return call()
        except KeyError as exc: raise HTTPException(404, "Unknown goal") from exc
        except ValueError as exc: raise HTTPException(409, str(exc)) from exc

    def project_for(project_id):
        if not isinstance(project_id, str) or not project_id.strip() or project_store_provider is None:
            raise HTTPException(403, "Authorized tasks require a registered project ID")
        store = project_store_provider()
        try:
            project = store.get(project_id)
            from li.projects import canonical_project_root
            return project, canonical_project_root(project.root)
        except (KeyError, OSError, TypeError, ValueError) as exc:
            raise HTTPException(403, "Authorized task project is not registered and available") from exc
        finally:
            close = getattr(store, "close", None)
            if callable(close): close()

    def public_reason(value):
        return _REASON_MESSAGES.get(value, "Route outcome details are retained locally.")

    def public_route(value):
        return value if isinstance(value, str) and value in _ROUTES else "NOT_CHECKED"

    def public_access_mode(value):
        return value if isinstance(value, str) and value in _ACCESS_MODES else "NOT_CHECKED"

    def event_view(event):
        details = event.get("details") if isinstance(event.get("details"), dict) else {}
        result = {"id": event["id"], "phase": event["phase"],
                  "message": _PHASE_MESSAGES.get(event["phase"], "Task state updated; technical details retained locally."),
                  "created_at": event["created_at"]}
        route, access_mode = public_route(details.get("route")), public_access_mode(details.get("access_mode"))
        if route != "NOT_CHECKED": result["route"] = route
        if access_mode != "NOT_CHECKED": result["access_mode"] = access_mode
        if isinstance(details.get("reason"), str): result["reason"] = public_reason(details["reason"])
        return result

    def task_view(task):
        store = engine_provider().store
        project = {"id": task["project_id"], "name": "Registered project"}
        if project_store_provider is not None:
            projects = project_store_provider()
            try:
                item = projects.get(task["project_id"]); project = {"id": item.id, "name": item.name}
            except (KeyError, OSError, TypeError, ValueError): pass
            finally:
                close = getattr(projects, "close", None)
                if callable(close): close()
        events, attempts = store.events(task["id"]), store.attempts(task["id"])
        routed = next((event for event in reversed(events) if event["phase"] == "routed"), None)
        details, attempt = (routed or {}).get("details", {}), attempts[-1] if attempts else {}
        route = public_route(details.get("route", attempt.get("route", task["route_hint"])))
        access_mode = public_access_mode(details.get("access_mode", attempt.get("access_mode", "NOT_CHECKED")))
        stored_reason = next((event["details"].get("reason") for event in reversed(events)
                              if isinstance(event.get("details"), dict) and isinstance(event["details"].get("reason"), str)), None)
        reason = public_reason(stored_reason)
        result = {key: value for key, value in task.items() if key not in {"root", "request", "request_sha256"}}
        result.update({"kind": "authorized_task", "project": project, "route": route, "access_mode": access_mode, "route_reason": reason,
                       "artifacts": store.artifacts(task["id"]), "checks": [{key: value for key, value in check.items() if key != "output"} for check in store.checks(task["id"])],
                       "actions": [action_view(action) for action in store.actions(task["id"])]})
        return result

    def action_view(action):
        allowed = {
            "action_id", "task_id", "request_key", "capability_id", "request_sha256",
            "state", "request", "receipt", "created_at", "updated_at", "execution_claimed",
        }
        return {key: value for key, value in action.items() if key in allowed}

    def file_transaction_view(transaction):
        allowed = {
            "transaction_id", "task_id", "request_key", "request_sha256", "state",
            "request", "result", "created_at", "updated_at", "execution_claimed",
            "undo_request_sha256", "undo_request", "undo_receipt", "undo_created_at",
        }
        result = {key: value for key, value in transaction.items() if key in allowed}
        request = result.get("request")
        if isinstance(request, dict):
            request = dict(request)
            authority = request.get("authority")
            if isinstance(authority, dict):
                request["authority"] = {
                    key: value for key, value in authority.items() if key != "reference"
                }
            edit = request.get("edit")
            if isinstance(edit, dict):
                old = edit.get("old", "")
                new = edit.get("new", "")
                request["edit"] = {
                    "encoding": edit.get("encoding"),
                    "old_utf8_bytes": len(old.encode("utf-8")) if isinstance(old, str) else None,
                    "new_utf8_bytes": len(new.encode("utf-8")) if isinstance(new, str) else None,
                }
            result["request"] = request
        undo_request = result.get("undo_request")
        if isinstance(undo_request, dict):
            undo_request = dict(undo_request)
            authority = undo_request.get("authority")
            if isinstance(authority, dict):
                undo_request["authority"] = {
                    key: value for key, value in authority.items() if key != "reference"
                }
            result["undo_request"] = undo_request
        undo_receipt = result.get("undo_receipt")
        result["undo_available"] = (
            result.get("state") == "applied" and undo_request is None
        )
        result["undo_unavailable_reason"] = (
            "UNDO_ATTEMPT_CANCELLED"
            if result.get("state") == "applied"
            and undo_request is not None
            and isinstance(undo_receipt, dict)
            and undo_receipt.get("effect_state") == "failed"
            and undo_receipt.get("error_code") == "RECOVERY_CANCELLED"
            else None
        )
        return result

    def file_recovery_view(recovery):
        durable = recovery.get("recovery") if isinstance(recovery.get("recovery"), dict) else {}
        return {
            "recovery_id": recovery["recovery_id"],
            "task_id": recovery["task_id"],
            "transaction_id": recovery["transaction_id"],
            "state": recovery["state"],
            "mode": durable.get("mode"),
            "intent": durable.get("intent"),
            "anchor_digest": recovery["anchor_digest"],
            "created_at": recovery["created_at"],
            "updated_at": recovery["updated_at"],
        }

    def file_recovery_step_view(step):
        return {
            "ordinal": step["ordinal"], "kind": step["kind"], "state": step["state"]
        }

    def record_view(job_id):
        try: return task_view(engine_provider().store.get_task(job_id))
        except KeyError: return engine_provider().store.get(job_id)

    @router.get("")
    async def list_goals():
        store = engine_provider().store
        return {"goals": await asyncio.to_thread(store.list) + [task_view(task) for task in await asyncio.to_thread(store.list_tasks)]}

    @router.post("")
    async def create_goal(request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict): raise ValueError("Expected a goal object")
            engine = engine_provider()
            if body.get("kind") == "authorized_task":
                if _TASK_ROOT_FIELDS & set(body): raise HTTPException(403, "Authorized tasks resolve scope from registered project ID only")
                project, root = project_for(body.get("project_id"))
                checks, capabilities, artifacts = body.get("checks", []), body.get("capabilities", []), body.get("expected_artifacts", [])
                if not all(isinstance(value, list) for value in (checks, capabilities, artifacts)): raise ValueError("Task capabilities, artifacts, and checks must be arrays")
                request_key = body.get("request_key")
                if not isinstance(request_key, str) or _REQUEST_KEY.fullmatch(request_key) is None:
                    raise ValueError("Task request key must match [A-Za-z0-9._:-]{1,128}")
                task, admitted = await asyncio.to_thread(engine.store.create_task_with_admission, request_key=request_key, objective=body.get("objective"), root=root, project_id=project.id, conversation_id=body.get("conversation_id"), route_hint=body.get("route_hint", "auto"), capabilities=tuple(capabilities), expected_artifacts=tuple(artifacts), checks=tuple(checks))
                if admitted:
                    coordinator = getattr(engine, "task_coordinator", None)
                    try:
                        from li.task_routes import choose_route
                        decision = choose_route(route_hint=task["route_hint"], capabilities=task["capabilities"], providers=coordinator._snapshot())
                        await asyncio.to_thread(engine.store.append_event, task["id"], "queued", "Authorized task admitted", {"reason": decision.reason})
                    except (AttributeError, TypeError, ValueError):
                        pass
                    await engine.resume(task["id"])
                return task_view(await asyncio.to_thread(engine.store.get_task, task["id"]))
            goal = await asyncio.to_thread(engine.store.create, body.get("objective"), body.get("root"), body.get("kind", "goal"))
        except (ValueError, TypeError) as exc:
            if "already bound to different work" in str(exc).lower(): raise HTTPException(409, str(exc)) from exc
            raise HTTPException(422, str(exc)) from exc
        return await engine.resume(goal["id"])

    @router.post("/actions/prepare")
    async def prepare_action(request: Request):
        if action_service_provider is None:
            raise HTTPException(503, "Desktop action preparation is unavailable")
        from li.capabilities.action_service import (
            ActionPreparationError,
            parse_action_proposal,
        )
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected an action proposal object")
            parse_action_proposal(body)
        except (ActionPreparationError, TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            result = await asyncio.to_thread(
                action_service_provider().prepare,
                body,
                authority_reference=action_authority_reference,
            )
        except ActionPreparationError as exc:
            status = 409 if "already bound" in str(exc).lower() else 403
            raise HTTPException(status, str(exc)) from exc
        return {
            "allowed": True,
            "admitted": result["admitted"],
            "task": task_view(result["task"]),
            "action": action_view(result["action"]),
            "execution_grant": result["execution_grant"],
        }

    @router.get("/actions/inventory")
    async def action_inventory():
        if action_service_provider is None:
            raise HTTPException(503, "Desktop action inventory is unavailable")
        return await asyncio.to_thread(
            action_service_provider().bindings.public_inventory
        )

    @router.post("/file-transactions/prepare")
    async def prepare_file_transaction(request: Request):
        if file_transaction_service_provider is None:
            raise HTTPException(503, "File transaction preparation is unavailable")
        from li.capabilities.file_transaction_service import FileTransactionPreparationError
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected a file transaction proposal object")
            result = await asyncio.to_thread(
                file_transaction_service_provider().prepare,
                body,
                authority_reference=action_authority_reference,
            )
        except (FileTransactionPreparationError, TypeError, ValueError) as exc:
            status = 409 if "already bound" in str(exc).lower() else 422
            raise HTTPException(status, str(exc)) from exc
        return {
            "allowed": True,
            "admitted": result["admitted"],
            "task": task_view(result["task"]),
            "transaction": file_transaction_view(result["transaction"]),
            "steps": result["steps"],
            "execution_grant": result["execution_grant"],
        }

    @router.post("/file-transactions/undo/prepare")
    async def prepare_file_undo(request: Request):
        if file_undo_service_provider is None:
            raise HTTPException(503, "File undo preparation is unavailable")
        from li.capabilities.file_undo_service import FileUndoPreparationError
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected a file undo proposal object")
            result = await asyncio.to_thread(
                file_undo_service_provider().prepare,
                body,
                authority_reference=action_authority_reference,
            )
        except (FileUndoPreparationError, TypeError, ValueError) as exc:
            status = 409 if "already bound" in str(exc).lower() else 422
            raise HTTPException(status, str(exc)) from exc
        return {
            "allowed": True,
            "admitted": result["admitted"],
            "task": task_view(result["task"]),
            "transaction": file_transaction_view(result["transaction"]),
            "undo": result["undo"],
            "undo_digest": result["undo_digest"],
            "steps": result["steps"],
            "execution_grant": result["execution_grant"],
        }

    @router.post("/file-transactions/reconcile")
    async def reconcile_file_transaction(request: Request):
        if file_reconciliation_service_provider is None:
            raise HTTPException(503, "File transaction reconciliation is unavailable")
        from li.capabilities.file_reconciliation_service import FileReconciliationError
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected a file reconciliation proposal object")
            result = await asyncio.to_thread(
                file_reconciliation_service_provider().reconcile,
                body,
                authority_reference=action_authority_reference,
            )
        except FileReconciliationError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {
            "allowed": True,
            "mode": result["mode"],
            "settled": result["settled"],
            "recorded": result["recorded"],
            "transaction": file_transaction_view(result["transaction"]),
            "observation": result["observation"],
        }

    @router.post("/file-transactions/recovery/options")
    async def file_recovery_options(request: Request):
        if file_recovery_service_provider is None:
            raise HTTPException(503, "File recovery is unavailable")
        from li.capabilities.file_recovery_service import FileRecoveryError
        try:
            body = await request.json()
            result = await asyncio.to_thread(
                file_recovery_service_provider().options, body,
                authority_reference=action_authority_reference,
            )
        except FileRecoveryError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"allowed": True, **result}

    @router.post("/file-transactions/recovery/prepare")
    async def prepare_file_recovery(request: Request):
        if file_recovery_service_provider is None:
            raise HTTPException(503, "File recovery is unavailable")
        from li.capabilities.file_recovery_service import FileRecoveryError
        try:
            body = await request.json()
            result = await asyncio.to_thread(
                file_recovery_service_provider().prepare, body,
                authority_reference=action_authority_reference,
            )
        except FileRecoveryError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {
            "allowed": True, "admitted": result["admitted"],
            "recovery": file_recovery_view(result["recovery"]),
            "steps": [file_recovery_step_view(step) for step in result["steps"]],
            "execution_grant": result["execution_grant"],
        }

    @router.get("/{job_id}/file-transactions")
    async def task_file_transactions(job_id: str):
        try:
            values = await asyncio.to_thread(
                engine_provider().store.file_transactions, job_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown task") from exc
        return {"transactions": [file_transaction_view(value) for value in values]}

    @router.get("/{job_id}/file-transactions/{transaction_id}")
    async def get_file_transaction(job_id: str, transaction_id: str):
        try:
            store = engine_provider().store
            value = await asyncio.to_thread(
                store.get_file_transaction, job_id, transaction_id
            )
            steps = await asyncio.to_thread(
                store.file_transaction_steps, job_id, transaction_id
            )
            checkpoints = await asyncio.to_thread(
                store.file_transaction_checkpoints, job_id, transaction_id
            )
            undo_steps = await asyncio.to_thread(
                store.file_transaction_undo_steps, job_id, transaction_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file transaction") from exc
        return {
            "transaction": file_transaction_view(value),
            "steps": steps,
            "checkpoints": checkpoints,
            "undo_steps": undo_steps,
        }

    @router.post("/{job_id}/file-transactions/{transaction_id}/executing")
    async def file_transaction_executing(
        job_id: str, transaction_id: str, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"request_digest"}:
                raise ValueError("Expected only request_digest")
            digest = body["request_digest"]
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ValueError("request_digest must be a lowercase SHA-256")
            value = await asyncio.to_thread(
                engine_provider().store.mark_file_transaction_executing,
                job_id, transaction_id, digest,
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file transaction") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        result = file_transaction_view(value)
        if value.get("execution_claimed") is True:
            result["execution_session"] = value["execution_session"]
        return result

    @router.post("/{job_id}/file-transactions/{transaction_id}/recoveries/{recovery_id}/executing")
    async def file_recovery_executing(job_id: str, transaction_id: str, recovery_id: str, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"recovery_digest"}:
                raise ValueError("Expected only recovery_digest")
            value = await asyncio.to_thread(
                engine_provider().store.mark_file_recovery_executing,
                job_id, transaction_id, recovery_id, body["recovery_digest"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file recovery") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        result = file_recovery_view(value)
        result["execution_claimed"] = value.get("execution_claimed", False)
        if value.get("execution_claimed"):
            result["execution_session"] = value["execution_session"]
        return result

    @router.post("/{job_id}/file-transactions/{transaction_id}/recoveries/{recovery_id}/steps/{ordinal}/ready")
    async def file_recovery_step_ready(job_id: str, transaction_id: str, recovery_id: str, ordinal: int, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"recovery_digest", "execution_session"}:
                raise ValueError("Expected recovery_digest and execution_session")
            value = await asyncio.to_thread(
                engine_provider().store.mark_file_recovery_step_ready,
                job_id, transaction_id, recovery_id, ordinal,
                body["recovery_digest"], body["execution_session"],
            )
            return value
        except KeyError as exc:
            raise HTTPException(404, "Unknown file recovery step") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/recoveries/{recovery_id}/abort")
    async def file_recovery_abort(job_id: str, transaction_id: str, recovery_id: str, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"recovery_digest", "execution_session"}:
                raise ValueError("Expected recovery_digest and execution_session")
            value = await asyncio.to_thread(
                engine_provider().store.abort_file_recovery,
                job_id, transaction_id, recovery_id,
                body["recovery_digest"], body["execution_session"],
            )
            return {"aborted": True, "recovery": file_recovery_view(value)}
        except KeyError as exc:
            raise HTTPException(404, "Unknown file recovery") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/recoveries/{recovery_id}/steps/{ordinal}/permit")
    async def file_recovery_step_permit(job_id: str, transaction_id: str, recovery_id: str, ordinal: int, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"recovery_digest", "execution_session", "step_token"}:
                raise ValueError("Expected private file recovery permit envelope")
            value = await asyncio.to_thread(
                engine_provider().store.permit_file_recovery_step,
                job_id, transaction_id, recovery_id, ordinal, body["recovery_digest"],
                body["execution_session"], body["step_token"],
            )
            return value
        except KeyError as exc:
            raise HTTPException(404, "Unknown file recovery step") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/recoveries/{recovery_id}/steps/{ordinal}/material")
    async def file_recovery_step_material(job_id: str, transaction_id: str, recovery_id: str, ordinal: int, request: Request):
        if file_recovery_service_provider is None:
            raise HTTPException(503, "File recovery is unavailable")
        from li.capabilities.file_recovery_service import FileRecoveryError
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"recovery_digest", "execution_session", "step_token"}:
                raise ValueError("Expected private file recovery material envelope")
            return await asyncio.to_thread(
                file_recovery_service_provider().material,
                task_id=job_id, transaction_id=transaction_id,
                recovery_id=recovery_id, ordinal=ordinal,
                recovery_digest=body["recovery_digest"],
                execution_session=body["execution_session"], step_token=body["step_token"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file recovery step") from exc
        except (FileRecoveryError, TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/recoveries/{recovery_id}/steps/{ordinal}/receipt")
    async def file_recovery_step_receipt(job_id: str, transaction_id: str, recovery_id: str, ordinal: int, request: Request):
        from li.capabilities.file_recovery_contracts import FileRecoveryError
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"recovery_digest", "execution_session", "step_token", "receipt"}:
                raise ValueError("Expected private file recovery step receipt envelope")
            value, recorded = await asyncio.to_thread(
                engine_provider().store.complete_file_recovery_step,
                job_id, transaction_id, recovery_id, ordinal, body["recovery_digest"],
                body["execution_session"], body["step_token"], body["receipt"],
            )
            return {"recorded": recorded, "step": value}
        except KeyError as exc:
            raise HTTPException(404, "Unknown file recovery step") from exc
        except FileRecoveryError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/recoveries/{recovery_id}/receipt")
    async def file_recovery_receipt(job_id: str, transaction_id: str, recovery_id: str, request: Request):
        from li.capabilities.file_recovery_contracts import FileRecoveryError
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"recovery_digest", "execution_session", "receipt"}:
                raise ValueError("Expected private file recovery receipt envelope")
            value, recorded = await asyncio.to_thread(
                engine_provider().store.record_file_recovery_receipt,
                job_id, transaction_id, recovery_id, body["recovery_digest"],
                body["execution_session"], body["receipt"],
            )
            return {"recorded": recorded, "recovery": file_recovery_view(value)}
        except KeyError as exc:
            raise HTTPException(404, "Unknown file recovery") from exc
        except FileRecoveryError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/steps/{ordinal}/ready")
    async def file_transaction_step_ready(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "request_digest", "execution_session"
            }:
                raise ValueError("Expected only request_digest and execution_session")
            value = await asyncio.to_thread(
                engine_provider().store.mark_file_transaction_step_ready,
                job_id, transaction_id, ordinal,
                body["request_digest"], body["execution_session"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file transaction step") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return value

    @router.post("/{job_id}/file-transactions/{transaction_id}/steps/{ordinal}/permit")
    async def file_transaction_step_permit(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "request_digest", "execution_session", "step_token"
            }:
                raise ValueError(
                    "Expected only request_digest, execution_session, and step_token"
                )
            return await asyncio.to_thread(
                engine_provider().store.permit_file_transaction_step,
                job_id, transaction_id, ordinal, body["request_digest"],
                body["execution_session"], body["step_token"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file transaction step") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/steps/{ordinal}/receipt")
    async def file_transaction_step_receipt(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "request_digest", "execution_session", "step_token", "receipt"
            }:
                raise ValueError("Expected a private file transaction step receipt envelope")
            value, recorded = await asyncio.to_thread(
                engine_provider().store.complete_file_transaction_step,
                job_id, transaction_id, ordinal, body["request_digest"],
                body["execution_session"], body["step_token"], body["receipt"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file transaction step") from exc
        except FileTransactionContractError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"recorded": recorded, "step": value}

    @router.post("/{job_id}/file-transactions/{transaction_id}/steps/{ordinal}/checkpoint")
    async def file_transaction_step_checkpoint(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        if file_checkpoint_service_provider is None:
            raise HTTPException(503, "File checkpoint storage is unavailable")
        from li.capabilities.file_checkpoint_service import FileCheckpointServiceError
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "request_digest", "execution_session", "step_token", "content_base64"
            }:
                raise ValueError("Expected a private file checkpoint envelope")
            return await asyncio.to_thread(
                file_checkpoint_service_provider().record,
                task_id=job_id,
                transaction_id=transaction_id,
                step_ordinal=ordinal,
                request_digest=body["request_digest"],
                execution_session=body["execution_session"],
                step_token=body["step_token"],
                content_base64=body["content_base64"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file transaction checkpoint") from exc
        except FileCheckpointServiceError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/receipt")
    async def file_transaction_receipt(
        job_id: str, transaction_id: str, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"execution_session", "receipt"}:
                raise ValueError("Expected a private file transaction receipt envelope")
            value, recorded = await asyncio.to_thread(
                engine_provider().store.record_file_transaction_receipt,
                job_id, transaction_id, body["execution_session"], body["receipt"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file transaction") from exc
        except FileTransactionContractError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"recorded": recorded, "transaction": file_transaction_view(value)}

    @router.post("/{job_id}/file-transactions/{transaction_id}/undo/executing")
    async def file_undo_executing(
        job_id: str, transaction_id: str, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"undo_digest"}:
                raise ValueError("Expected only undo_digest")
            digest = body["undo_digest"]
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ValueError("undo_digest must be a lowercase SHA-256")
            value = await asyncio.to_thread(
                engine_provider().store.mark_file_undo_executing,
                job_id, transaction_id, digest,
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file undo") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        result = file_transaction_view(value)
        if value.get("execution_claimed") is True:
            result["execution_session"] = value["execution_session"]
        return result

    @router.post("/{job_id}/file-transactions/{transaction_id}/undo/steps/{ordinal}/ready")
    async def file_undo_step_ready(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "undo_digest", "execution_session"
            }:
                raise ValueError("Expected only undo_digest and execution_session")
            value = await asyncio.to_thread(
                engine_provider().store.mark_file_undo_step_ready,
                job_id, transaction_id, ordinal, body["undo_digest"],
                body["execution_session"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file undo step") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return value

    @router.post(
        "/{job_id}/file-transactions/{transaction_id}/undo/steps/"
        "{ordinal}/checkpoint-material"
    )
    async def file_undo_checkpoint_material(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        if file_checkpoint_service_provider is None:
            raise HTTPException(503, "File checkpoint storage is unavailable")
        from li.capabilities.file_checkpoint_service import FileCheckpointServiceError
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "undo_digest", "execution_session", "step_token"
            }:
                raise ValueError("Expected a private undo checkpoint material envelope")
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            return await asyncio.to_thread(
                file_checkpoint_service_provider().read_for_undo,
                task_id=job_id,
                transaction_id=transaction_id,
                step_ordinal=ordinal,
                undo_digest=body["undo_digest"],
                execution_session=body["execution_session"],
                step_token=body["step_token"],
            )
        except FileCheckpointServiceError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/undo/steps/{ordinal}/permit")
    async def file_undo_step_permit(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "undo_digest", "execution_session", "step_token"
            }:
                raise ValueError(
                    "Expected only undo_digest, execution_session, and step_token"
                )
            return await asyncio.to_thread(
                engine_provider().store.permit_file_undo_step,
                job_id, transaction_id, ordinal, body["undo_digest"],
                body["execution_session"], body["step_token"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file undo step") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/file-transactions/{transaction_id}/undo/steps/{ordinal}/receipt")
    async def file_undo_step_receipt(
        job_id: str, transaction_id: str, ordinal: int, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "undo_digest", "execution_session", "step_token", "receipt"
            }:
                raise ValueError("Expected a private file undo step receipt envelope")
            value, recorded = await asyncio.to_thread(
                engine_provider().store.complete_file_undo_step,
                job_id, transaction_id, ordinal, body["undo_digest"],
                body["execution_session"], body["step_token"], body["receipt"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file undo step") from exc
        except FileTransactionContractError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"recorded": recorded, "step": value}

    @router.post("/{job_id}/file-transactions/{transaction_id}/undo/receipt")
    async def file_undo_receipt(
        job_id: str, transaction_id: str, request: Request
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "execution_session", "receipt"
            }:
                raise ValueError("Expected a private file undo receipt envelope")
            value, recorded = await asyncio.to_thread(
                engine_provider().store.record_file_undo_receipt,
                job_id, transaction_id, body["execution_session"], body["receipt"],
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown file undo") from exc
        except FileTransactionContractError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"recorded": recorded, "transaction": file_transaction_view(value)}

    @router.post("/actions/select")
    async def select_action_document(request: Request):
        if action_service_provider is None:
            raise HTTPException(503, "Desktop action selection is unavailable")
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"root_id", "document_ref"}:
                raise ValueError("Expected only root_id and document_ref")
            if not all(isinstance(body[key], str) for key in body):
                raise ValueError("Action selection fields must be strings")
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        from li.capabilities.windows_bindings import BindingError
        service = action_service_provider()
        try:
            selection = await asyncio.to_thread(
                service.bindings.select_file,
                root_id=body["root_id"],
                document_ref=body["document_ref"],
            )
            applications = await asyncio.to_thread(
                service.bindings.compatible_applications,
                selection.selection_id,
            )
        except (BindingError, OSError) as exc:
            raise HTTPException(403, str(exc)) from exc
        return {
            "selection": selection.to_public_dict(),
            "applications": applications,
        }

    @router.post("/actions/read-text")
    async def read_action_text(request: Request):
        if file_transaction_service_provider is None:
            raise HTTPException(503, "File text reading is unavailable")
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {
                "conversation_id", "root_id", "document_ref"
            }:
                raise ValueError(
                    "Expected only conversation_id, root_id, and document_ref"
                )
            if not all(isinstance(body[key], str) for key in body):
                raise ValueError("Text read fields must be strings")
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        from li.capabilities.file_transaction_service import (
            FileTransactionPreparationError,
        )
        try:
            return await asyncio.to_thread(
                file_transaction_service_provider().read_text,
                conversation_id=body["conversation_id"],
                root_id=body["root_id"],
                document_ref=body["document_ref"],
                authority_reference=action_authority_reference,
            )
        except FileTransactionPreparationError as exc:
            raise HTTPException(403, str(exc)) from exc

    @router.get("/{job_id}/actions")
    async def task_actions(job_id: str):
        values = await asyncio.to_thread(
            checked, lambda: engine_provider().store.actions(job_id)
        )
        return {"actions": [action_view(value) for value in values]}

    @router.get("/{job_id}/actions/{action_id}")
    async def get_task_action(job_id: str, action_id: str):
        value = await asyncio.to_thread(
            checked, lambda: engine_provider().store.get_action(job_id, action_id)
        )
        return action_view(value)

    @router.post("/{job_id}/actions/{action_id}/executing")
    async def action_executing(job_id: str, action_id: str, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"request_digest"}:
                raise ValueError("Expected only request_digest")
            digest = body["request_digest"]
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ValueError("request_digest must be a lowercase SHA-256")
            value = await asyncio.to_thread(
                engine_provider().store.mark_action_executing,
                job_id, action_id, digest,
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown task action") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return action_view(value)

    @router.post("/{job_id}/actions/{action_id}/receipt")
    async def action_receipt(job_id: str, action_id: str, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected an action receipt object")
            value = await asyncio.to_thread(
                engine_provider().store.record_action_receipt,
                job_id, action_id, body,
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown task action") from exc
        except (TypeError, ValueError) as exc:
            from li.capabilities.action_contracts import ActionContractError
            status = 422 if isinstance(exc, ActionContractError) else 409
            raise HTTPException(status, str(exc)) from exc
        return action_view(value)

    @router.get("/{job_id}")
    async def get_goal(job_id: str):
        return await asyncio.to_thread(checked, lambda: record_view(job_id))

    @router.get("/{job_id}/events")
    async def events(job_id: str):
        values = await asyncio.to_thread(checked, lambda: engine_provider().store.events(job_id))
        return {"events": [event_view(value) for value in values]}
    @router.get("/{job_id}/artifacts")
    async def artifacts(job_id: str): return {"artifacts": await asyncio.to_thread(checked, lambda: engine_provider().store.artifacts(job_id))}
    @router.get("/{job_id}/checks")
    async def checks(job_id: str):
        values = await asyncio.to_thread(checked, lambda: engine_provider().store.checks(job_id))
        return {"checks": [{key: value for key, value in item.items() if key != "output"} for item in values]}

    @router.get("/{job_id}/entries")
    async def entries(job_id: str, offset: int = 0, limit: int = 100):
        values = await asyncio.to_thread(checked, lambda: engine_provider().store.entries(job_id, offset, limit))
        return {"entries": values, "offset": max(0, offset), "limit": max(1, min(limit, 1000))}

    async def action(job_id, operation):
        try:
            await operation(job_id)
            return await asyncio.to_thread(record_view, job_id)
        except KeyError as exc: raise HTTPException(404, "Unknown goal") from exc
        except ValueError as exc: raise HTTPException(409, str(exc)) from exc

    @router.post("/{job_id}/pause")
    async def pause(job_id: str):
        return await action(job_id, engine_provider().pause)

    @router.post("/{job_id}/resume")
    async def resume(job_id: str):
        return await action(job_id, engine_provider().resume)

    @router.post("/{job_id}/cancel")
    async def cancel(job_id: str):
        return await action(job_id, engine_provider().cancel)

    @router.post("/{job_id}/import")
    async def import_contribution(job_id: str, request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(422, "Expected an import object")
        if _TASK_ROOT_FIELDS & set(body):
            raise HTTPException(403, "Import cannot supply execution roots")
        artifacts = body.get("reported_artifacts")
        digest = body.get("handoff_digest")
        if not isinstance(artifacts, dict):
            raise HTTPException(422, "Import requires reported artifacts")
        if digest is not None and not isinstance(digest, str):
            raise HTTPException(422, "Import handoff digest is invalid")
        try:
            kwargs = {"reported_artifacts": artifacts}
            if digest is not None:
                kwargs["handoff_digest"] = digest
            record = await engine_provider().import_contribution(job_id, **kwargs)
        except KeyError as exc:
            raise HTTPException(404, "Unknown goal") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await asyncio.to_thread(record_view, record["id"] if isinstance(record, dict) else job_id)

    return router
