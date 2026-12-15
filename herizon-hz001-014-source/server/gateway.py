"""OpenAI-compatible gateway -- the seam between PyCharm and the agent farm.

The whole point: **PyCharm picks a model name, and thereby picks an
architecture.**  `farm/hierarchy`, `farm/builder-critic`, `farm/tdr` and
`farm/auto` appear in any OpenAI-compatible client's model dropdown.  When the
tournament crowns a different topology tomorrow, nothing changes on the IDE
side -- the orchestration layer owns that decision, not the editor.

Everything the SPEC's safety envelope requires happens here, not in the recipes:
workspace-root jail, a git checkpoint before any mutating batch, an append-only
tool-call audit trail, and explicit -- never implicit -- cloud escalation.

CPU/GPU division of labour (SPEC section 10.1): this process, the tool
execution, the test runs and the grading all live on the Ryzen's cores so the
full 16 GiB of VRAM stays dedicated to weights.
"""
from __future__ import annotations

import asyncio
from time import monotonic as _generation_clock
from contextlib import contextmanager
import hashlib
import json
import logging
import re
import secrets
import subprocess
import os
import sqlite3
import threading
import time
import uuid
import secrets
from types import SimpleNamespace
from pathlib import Path
from typing import Any

import sys

# SPEC 517: the shared-card warning needs somewhere to go.
log = logging.getLogger("farm.gateway")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from farm import config, runtime  # noqa: E402
from farm.runtime import VRAMError  # noqa: E402
from li.local_retrieval import ManifestCatalog  # noqa: E402
from li import qrag_client  # noqa: E402
from server.chat_stream import event_frame, openai_delta  # noqa: E402
from server.generation_jobs import GenerationRegistry, RouteFailure, run_with_one_auto_fallback  # noqa: E402
from server.local_auth import BEARER, BROWSER, PUBLIC, LocalAuth, route_policy  # noqa: E402
from server.settings import SettingsStore  # noqa: E402

try:
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
except ImportError as e:  # pragma: no cover
    raise SystemExit(
        "gateway needs fastapi+uvicorn:  pip3 install --break-system-packages fastapi uvicorn"
    ) from e

app = FastAPI(title="Local AI Farm Gateway", version="1.0", docs_url=None, redoc_url=None, openapi_url=None)

CONSOLE_PAGE = Path(__file__).with_name("console.html")

AUTH = LocalAuth(Path(os.environ.get("LOCAL_AI_FARM_GATEWAY_TOKEN_PATH",
                                    config.ROOT / "state" / "gateway.token")))


def _auth_error() -> JSONResponse:
    return JSONResponse({"detail": "authentication required"}, status_code=401,
                        headers={"WWW-Authenticate": "Bearer"})


@app.middleware("http")
async def _local_security(request: Request, call_next):
    """Reject non-loopback or cross-origin access before any route side effect."""
    host = request.headers.get("host")
    if not AUTH.loopback_host(host):
        return JSONResponse({"detail": "loopback host required"}, status_code=400)
    origin = request.headers.get("origin")
    if not AUTH.same_origin(origin, host):
        return JSONResponse({"detail": "same-origin request required"}, status_code=403)
    if request.method == "OPTIONS":
        requested_method = request.headers.get("access-control-request-method", "").upper()
        requested_headers = request.headers.get("access-control-request-headers", "").lower()
        allowed_headers = {"authorization", "content-type"}
        if (not origin or requested_method not in {"GET", "POST", "PATCH", "DELETE"}
                or any(item.strip() not in allowed_headers for item in requested_headers.split(",") if item.strip())):
            return JSONResponse({"detail": "CORS request refused"}, status_code=403)
        return Response(status_code=204, headers={
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Allow-Methods": requested_method,
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Vary": "Origin",
        })
    policy = route_policy(request.method, request.url.path)
    authorization = request.headers.get("authorization", "")
    bearer = authorization[7:] if authorization.startswith("Bearer ") else None
    allowed = AUTH.bearer_matches(bearer)
    if not allowed and policy == BROWSER:
        allowed = AUTH.browser_session_matches(request.cookies.get(AUTH.cookie_name))
    if policy != PUBLIC and not allowed:
        return _auth_error()
    response = await call_next(request)
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Vary"] = "Origin"
    return response


@app.get("/", include_in_schema=False)
def console_page() -> HTMLResponse:
    """Serve the local graphical console from the same audited gateway."""
    session, max_age = AUTH.issue_browser_session()
    nonce = secrets.token_urlsafe(24)
    html = CONSOLE_PAGE.read_text(encoding="utf-8").replace("<style>", f'<style nonce="{nonce}">', 1).replace("<script>", f'<script nonce="{nonce}">', 1)
    response = HTMLResponse(html, headers={
        "Content-Security-Policy": f"default-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'",
        "Referrer-Policy": "no-referrer",
    })
    response.set_cookie(AUTH.cookie_name, session, max_age=max_age, httponly=True,
                        samesite="strict", secure=False, path="/v1")
    return response

AUDIT = config.LOG_DIR / "gateway_audit.jsonl"
METRICS = config.LOG_DIR / "gateway_metrics.jsonl"
GENERATIONS = GenerationRegistry()
RUNTIME_STATE_PATH = config.ROOT / "state" / "active_model_set.json"
CONVERSATIONS_PATH = config.ROOT / "state" / "conversations.sqlite3"
ATTACHMENTS_ROOT = config.ROOT / "state" / "attachments"
SETTINGS = SettingsStore(config.ROOT / "state" / "client_settings.json",
                         retrieval_root=config.WORKSPACE_DIR)
LOCAL_RETRIEVAL_PATH = config.ROOT / "state" / "local_retrieval.sqlite3"
LOCAL_RETRIEVAL_REFRESH_LOCK = threading.Lock()
from li.context_policy import MODEL_CONFIGURATION_LOCK as CURRENT_CONFIGURATION_LOCK
_WORK_ENGINE = None
_WORK_ENGINE_LOCK = threading.Lock()
_WINDOWS_ACTION_RUNTIME = None
_WINDOWS_ACTION_RUNTIME_LOCK = threading.Lock()


def authorized_task_provider_snapshot():
    """Capability snapshot advertised to the durable task coordinator.

    Factory remains unavailable until the isolated verifier authority is
    accepted and provisioned. Advertising it as available made the local
    coordinator look ready to dispatch.
    """
    return {
        "local": {
            "status": "available",
            "model": "farm/current:qwen38-q2-16k",
            "capabilities": ("discover", "read", "write", "test", "retrieve"),
        },
        "factory": {
            "status": "unavailable",
            "model": "NOT_CHECKED",
            "capabilities": ("factory",),
        },
    }


def _work_engine():
    global _WORK_ENGINE
    with _WORK_ENGINE_LOCK:
        if _WORK_ENGINE is None:
            from li.work_store import WorkStore
            from li.work_engine import WorkEngine
            from li.task_coordinator import TaskCoordinator
            store = WorkStore(config.ROOT / "state" / "goals.sqlite3")
            store.recover()
            providers = authorized_task_provider_snapshot()
            _WORK_ENGINE = WorkEngine(store, task_coordinator=TaskCoordinator(store, state_root=config.ROOT / "state" / "authorized_tasks", providers=providers))
    return _WORK_ENGINE


def _windows_action_runtime():
    """Return one process-local registry while admitting newly added projects."""
    global _WINDOWS_ACTION_RUNTIME
    projects = _project_store()
    try:
        current_projects = projects.list()
    finally:
        projects.close()
    with _WINDOWS_ACTION_RUNTIME_LOCK:
        if _WINDOWS_ACTION_RUNTIME is None:
            from li.capabilities.action_runtime import (
                WindowsActionRuntime,
                build_windows_binding_registry,
            )
            bindings = build_windows_binding_registry(projects=current_projects)
            def conversation_project_lookup(conversation_id: str):
                conversations = _conversation_store()
                try:
                    return True, conversations.project_id(conversation_id)
                except KeyError:
                    return False, None
                finally:
                    _close_conversation_store(conversations)
            _WINDOWS_ACTION_RUNTIME = WindowsActionRuntime(
                store=_work_engine().store,
                bindings=bindings,
                conversation_project_lookup=conversation_project_lookup,
            )
        else:
            for project in current_projects:
                if _WINDOWS_ACTION_RUNTIME.bindings.has_root(project.id):
                    continue
                try:
                    _WINDOWS_ACTION_RUNTIME.bindings.register_root(
                        root_id=project.id,
                        name=project.name,
                        native_path=Path(project.root),
                    )
                except (OSError, ValueError):
                    continue
    return _WINDOWS_ACTION_RUNTIME


from li.capabilities.action_runtime import AUTHORITY_REFERENCE
from server.work_api import work_router
app.include_router(work_router(
    _work_engine,
    lambda: _project_store(),
    action_service_provider=lambda: _windows_action_runtime().service,
    file_transaction_service_provider=lambda: _windows_action_runtime().file_transactions,
    file_undo_service_provider=lambda: _windows_action_runtime().file_undos,
    file_checkpoint_service_provider=lambda: _windows_action_runtime().file_checkpoints,
    file_reconciliation_service_provider=lambda: _windows_action_runtime().file_reconciliation,
    file_recovery_service_provider=lambda: _windows_action_runtime().file_recovery,
    action_authority_reference=AUTHORITY_REFERENCE,
))

# E: contains the active local-farm/workspace corpus; C: is still indexed after
# it, but should not delay useful project retrieval behind system-profile paths.
LOCAL_MANIFEST_NOTES = (Path("/mnt/e/.MANIFEST.md"), Path("/mnt/c/.MANIFEST.md"))
_LOCAL_RETRIEVAL_CATALOG_CACHE: tuple[tuple[tuple[str, int, int], ...], ManifestCatalog] | None = None


def _cached_manifest_catalog() -> ManifestCatalog:
    """Reuse the large manifest catalog until either source manifest changes."""
    global _LOCAL_RETRIEVAL_CATALOG_CACHE
    sources = tuple(source for note in LOCAL_MANIFEST_NOTES
                    for source in (note, note.with_name(".MANIFEST.paths.txt")))
    signature = tuple((str(source), source.stat().st_mtime_ns, source.stat().st_size) if source.exists() else (str(source), 0, 0)
                      for source in sources)
    if _LOCAL_RETRIEVAL_CATALOG_CACHE is not None and _LOCAL_RETRIEVAL_CATALOG_CACHE[0] == signature:
        return _LOCAL_RETRIEVAL_CATALOG_CACHE[1]
    from datetime import datetime, timezone
    catalog = ManifestCatalog.from_drive_notes(list(LOCAL_MANIFEST_NOTES), now=datetime.now(timezone.utc),
                                               max_age_days=7)
    _LOCAL_RETRIEVAL_CATALOG_CACHE = (signature, catalog)
    return catalog


# --------------------------------------------------------------------------
# Recipe exposure
# --------------------------------------------------------------------------
def _recipes() -> dict[str, Any]:
    """Late import: the tournament arms are still being written, and the
    gateway must start (and serve /v1/models) before they all land."""
    try:
        from farm.recipes.registry import RECIPES
        return RECIPES
    except Exception:
        return {}


@contextmanager
def _temporary_current_configuration(options: dict[str, Any]):
    """Resolve a manual current profile without leaking its process-global state."""
    path = options.get("current_config_path")
    if not isinstance(path, str):
        yield
        return
    from farm.bench.current_tournament import CURRENT_CONFIG_ENV
    from farm.bench.runner import ARMS

    with CURRENT_CONFIGURATION_LOCK:
        previous_env = os.environ.get(CURRENT_CONFIG_ENV)
        previous_models = dict(config.MODELS)
        previous_arms = dict(ARMS)
        os.environ[CURRENT_CONFIG_ENV] = path
        try:
            yield
        finally:
            config.MODELS.clear()
            config.MODELS.update(previous_models)
            ARMS.clear()
            ARMS.update(previous_arms)
            if previous_env is None:
                os.environ.pop(CURRENT_CONFIG_ENV, None)
            else:
                os.environ[CURRENT_CONFIG_ENV] = previous_env


def _resolve_recipe_for_request(arm: str, options: dict[str, Any]):
    recipe = _resolve_legacy_recipe_for_request(arm, options)
    profile_id = options.get("operating_profile_id")
    if profile_id is None:
        return recipe
    from li import power
    from li.operating_registry import load_operating_profile, validate_operating_residency
    from li.operating_profiles import bind_measured_profile
    profile = load_operating_profile(profile_id)

    def live_admission():
        # Loading/switching must be performed by the shared lifecycle owner.
        # Never reinterpret the legacy certificate as a larger allocation.
        return validate_operating_residency(profile, power._api("/api/ps", timeout=5)["models"], power._gpu_once())

    return bind_measured_profile(recipe, profile, live_admission=live_admission)


def _resolve_legacy_recipe_for_request(arm: str, options: dict[str, Any]):
    """Build a concrete recipe with request-stable model specs.

    Current-profile configs reuse short process-global aliases (``current_0``,
    ``current_1``, ...).  Restoring that global registry immediately after
    resolution leaves the returned recipe pointing at missing aliases; leaving
    it mutated lets concurrent manual routes overwrite each other.  Materialize
    the recipe's required specs under a content-addressed namespace so execution
    remains isolated after the temporary resolver state is restored.
    """
    from farm.bench.runner import resolve_recipe

    path = options.get("current_config_path")
    if not isinstance(path, str):
        return resolve_recipe(arm)

    with CURRENT_CONFIGURATION_LOCK:
        with _temporary_current_configuration(options):
            recipe = resolve_recipe(arm)
            digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]
            aliases: dict[str, str] = {}
            specs: dict[str, Any] = {}
            for key in recipe.models:
                spec = config.MODELS.get(key)
                if spec is None:
                    raise RuntimeError(f"manual recipe model spec {key!r} is missing")
                stable = f"manual_{digest}_{key}"
                aliases[key] = stable
                specs[stable] = spec

        for stable, spec in specs.items():
            existing = config.MODELS.get(stable)
            if existing is not None and existing != spec:
                raise RuntimeError(f"manual recipe namespace collision for {stable!r}")
            if existing is None:
                config.MODELS[stable] = spec
        recipe.slots = {role: aliases.get(key, key) for role, key in recipe.slots.items()}
        recipe.ctx_override = {aliases.get(key, key): value
                               for key, value in (getattr(recipe, "ctx_override", None) or {}).items()}
        return recipe


def _exposed() -> list[dict]:
    """The OpenAI-compatible picker projects the shared operator catalog."""
    from li.operator_catalog import operator_choices

    return [{
        "id": choice.route,
        "object": "model",
        "owned_by": "local-ai-farm",
        "created": 1756000000,
        "selection_number": choice.number,
        "group": choice.group,
        "recommended": choice.recommended,
        "manual_only": choice.manual_only,
        "available": choice.available,
        "resolver_valid": choice.resolver_valid,
        "status": choice.status,
        "reason": choice.reason,
        "description": f"{choice.number} - {choice.display_name}. {choice.reason or ''}".strip(),
    } for choice in operator_choices(config.RESULTS_DIR)]


def _desktop_catalog() -> list[dict[str, Any]]:
    """Project the shared catalog with exact runtime availability and residency."""
    from li.operator_catalog import operator_choices, operating_choices, required_resident_tags
    from server.ollama_catalog import model_by_id

    loaded = {str(item.get("name")): item for item in runtime.loaded_models()
              if isinstance(item, dict) and item.get("name")}
    entries = []
    numbered = operator_choices(config.RESULTS_DIR)
    variants = operating_choices(config.RESULTS_DIR, base_choices=numbered)
    for choice in (*numbered, *variants):
        missing = [tag for tag in choice.tags if model_by_id(tag) is None]
        entries.append({
            "number": choice.number,
            "group": choice.group,
            "route": choice.route,
            "tag": choice.tags[0] if len(choice.tags) == 1 else None,
            "tags": list(choice.tags),
            "display_name": choice.display_name,
            "context": choice.num_ctx,
            "modalities": {"vision": "unknown"},
            "tool_support": "unknown",
            "measured_vram_mib": None,
            "status": choice.status,
            "roles": list(choice.roles),
            "evidence_level": choice.evidence_level,
            "recommended": choice.recommended,
            "manual_only": choice.manual_only,
            "capabilities": list(choice.capabilities),
            "resolver_valid": choice.resolver_valid,
            "loaded": bool(pin := required_resident_tags(choice)) and all(tag in loaded and
                (choice.num_ctx is None or loaded[tag].get("context_length") == choice.num_ctx)
                for tag in pin),
            "available": choice.available and not missing,
            "reason": (choice.reason if not choice.available else
                       "missing_required_model:" + ",".join(missing) if missing else choice.reason),
        })
    entries = [_checked_catalog_entry(entry) for entry in entries]
    modes = entries[len(numbered):]
    entries = entries[:len(numbered)]
    for entry in entries:
        matched = [mode for mode in modes if mode["number"] == entry["number"]]
        if matched:
            entry["operating_modes"] = matched
    return sorted(entries, key=lambda item: item["number"])


def _model_set_catalog_entry(model_set, loaded_tags: set[str]) -> dict[str, Any]:
    """Project a model-set without turning partial residency into a loaded set."""
    admitted = model_set.status == "admitted"
    tags = list(model_set.tags)
    return {
        "group": "admitted" if admitted else "experimental",
        "route": "farm/current:" + model_set.id,
        "tag": tags[0] if len(tags) == 1 else None,
        "tags": tags,
        "display_name": model_set.id,
        "context": model_set.num_ctx,
        "modalities": {"vision": "unknown"},
        "tool_support": "unknown",
        "measured_vram_mib": None,
        "status": model_set.status,
        "loaded": bool(tags) and all(tag in loaded_tags for tag in tags),
        "available": admitted,
        "reason": None if admitted else "not_admitted_by_validated_selection",
    }


def _checked_catalog_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Prevent the desktop catalog from advertising an undeliverable farm route."""
    checked = dict(entry)
    route = checked.get("route")
    needs_dispatch_check = (isinstance(route, str)
                            and route.startswith(("farm/current:", "farm/arm:", "farm/experimental:", "farm/operating:")))
    if checked.get("available") is not True or not needs_dispatch_check:
        return checked
    try:
        arm, options = _resolve(route)
        if not arm.startswith("direct::"):
            _resolve_recipe_for_request(arm, options)
    except HTTPException as exc:
        checked.update(available=False, reason=f"gateway_refused_{exc.status_code}")
    except Exception as exc:  # noqa: BLE001 - the catalog must degrade safely
        checked.update(available=False, reason=f"recipe_dispatch_failed_{type(exc).__name__}")
    return checked


def _validate_exposed() -> list[str]:
    """Every advertised model must resolve to a real recipe, checked at startup.

    `/v1/models` populates the IDE dropdown. Nothing verified that the names in
    it could actually be dispatched, so a renamed arm would advertise fine and
    503 only when a user picked it -- the failure landing on the operator mid-task
    instead of on the process that introduced it. Checked through
    `resolve_recipe`, the function the request path really calls, rather than
    through `ARMS` membership: those two disagree on the "arm25" spelling and
    only the first one is authoritative.

    Returns the broken names; the caller decides whether to warn or refuse.
    """
    from farm.bench.runner import resolve_recipe
    bad = []
    for m in _exposed():
        mid = m["id"]
        # SPEC 427: `farm/cloud` used to be SKIPPED here, on the stated reason
        # "escalates outward, no local arm". Both halves were false -- it mapped
        # to `arm24` and it escalated nowhere -- and the exemption is precisely
        # why the mismatch survived the one guard that checks every advertised
        # model dispatches. An exemption standing in for a proof.
        # Every advertised model must now either RESOLVE to a runnable arm or
        # REFUSE with a stated reason. Both are acceptable; silence is not.
        try:
            arm, options = _resolve(mid)
            if not arm.startswith("direct::"):
                _resolve_recipe_for_request(arm, options)
        except HTTPException as exc:
            if exc.status_code != 503 or "§97" not in str(exc.detail):
                bad.append(f"{mid}: HTTP {exc.status_code}")
        except Exception as exc:
            bad.append(f"{mid}: {type(exc).__name__}")
    return bad


@app.on_event("startup")
async def _check_models_resolve() -> None:
    bad = _validate_exposed()
    if bad:
        # Loud, not fatal: a partially-broken dropdown is still more useful than
        # no gateway, but it must not be silent.
        print(f"WARNING: {len(bad)} advertised model(s) do not resolve: "
              + ", ".join(bad), flush=True)


@app.get("/v1/models")
async def list_models() -> dict:
    return {"object": "list", "data": _exposed()}


@app.get("/v1/local-profiles")
async def list_current_profiles() -> dict:
    """Measured current profiles, explicitly labelled until final admission."""
    from server.current_profiles import load_catalog
    return {"object": "list", "data": load_catalog(config.RESULTS_DIR)}


@app.get("/v1/local-models")
async def list_direct_models() -> dict:
    """Installed direct Ollama models with only daemon-advertised capabilities."""
    from server.ollama_catalog import installed_models
    return {"object": "list", "data": installed_models()}


@app.get("/v1/model-sets")
async def list_model_sets() -> dict:
    """Exact measured sets; final admission is encoded separately from availability."""
    from li.model_sets import load_catalog
    catalog = load_catalog(config.RESULTS_DIR)
    return {"object": "list", "data": [
        {"id": item.id, "tags": list(item.tags), "num_ctx": item.num_ctx,
         "status": item.status}
        for item in catalog.values()
    ]}


@app.post("/v1/model-sets/{set_id}/load")
async def load_model_set(set_id: str, request: Request) -> JSONResponse:
    """Load a named set only through the same tournament guard as `li load`."""
    body = await request.json()
    if bool(body.get("force")):
        raise HTTPException(422, "gateway model-set loads never accept force")
    from li import cli
    try:
        receipt = cli._model_set_controller().load(set_id, force=False)
        cli._write_active_model_set(receipt.set_id, receipt.loaded)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return JSONResponse({"set_id": receipt.set_id, "loaded": list(receipt.loaded)})


@app.post("/v1/local-inference/stop")
async def stop_local_inference(request: Request) -> JSONResponse:
    """Emergency-release all local models, never external worker processes."""
    await request.json()  # validates the same JSON request shape as the other lifecycle controls
    from li import cli
    status = cli.cmd_kill(SimpleNamespace(force=False))
    if status == 2:
        raise HTTPException(409, "local release refused while a tournament is live")
    if status != 0:
        raise HTTPException(503, "local model release did not complete")
    return JSONResponse({"stopped": [], "scope": "all_local_models"})


_DESKTOP_TAG = re.compile(r"[A-Za-z0-9_./:@+\-]{1,240}\Z")
_DESKTOP_ROUTE = re.compile(r"(?:farm/[A-Za-z0-9_.:@+\-]{1,160}|ollama:[A-Za-z0-9_./:@+\-]{1,300})\Z")


def _desktop_route_valid(route):
    return (isinstance(route, str) and bool(_DESKTOP_ROUTE.fullmatch(route))
            and all(part not in {"", ".", ".."} for part in route.removeprefix("ollama:").split("/")))
_UNSAFE_FRIENDLY_LABEL = re.compile(r"\b(?:token|secret|password|credential|api[_ -]?key|private[_ -]?key)\b", re.I)


def _safe_friendly_label(value: object) -> str | None:
    """A stored project name is untrusted until it is safe for a UI receipt."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,159}", value):
        return None
    if _UNSAFE_FRIENDLY_LABEL.search(value) or any(ord(character) < 32 for character in value):
        return None
    return value


def _desktop_tags(value: object) -> list[str]:
    """Bound operator receipts to technical tag facts, never diagnostics."""
    if not isinstance(value, (tuple, list)):
        return []
    return [item for item in value[:16] if isinstance(item, str) and _DESKTOP_TAG.fullmatch(item)]


def _desktop_receipt(receipt, *, route: str, display_name: str) -> dict[str, object]:
    status = getattr(receipt, "status", None)
    status = status if status in {"loaded", "deferred", "unloaded", "already-absent", "no-managed", "partial", "corrupt", "stale", "refused"} else "partial"
    error = getattr(receipt, "error", None)
    safe_error = error if error is None or (isinstance(error, str) and re.fullmatch(r"[A-Za-z_]{1,64}", error)) else "operation_failed"
    if isinstance(error, str) and len(error) < 256:
        match = re.fullmatch(r"insufficient live operating GPU headroom: ([0-9]{1,7}) MiB free; requires ([0-9]{1,7}) MiB\. Free GPU memory or explicitly select the smaller-context mode\.", error)
        if match:
            available, required = map(int, match.groups())
            if 0 <= available < required <= 1048576:
                from li.operating_registry import OperatingHeadroomError
                safe_error = str(OperatingHeadroomError(available, required))
    return {"status": status, "route": route, "display_name": display_name[:160],
            "tags": _desktop_tags(getattr(receipt, "tags", ())),
            "attempted": _desktop_tags(getattr(receipt, "attempted", ())),
            "cleanup_failed": _desktop_tags(getattr(receipt, "cleanup_failed", ())),
            "error": safe_error}


def _desktop_lifecycle_action(body: dict, action: str, *, service=None, controller=None) -> dict[str, object]:
    """One authenticated desktop adapter; literal confirmation and no force."""
    if not isinstance(body, dict) or action not in {"load-selected", "unload-selected", "unload-all"}:
        raise HTTPException(422, "invalid desktop lifecycle request")
    expected = {"confirm"} if action == "unload-all" else {"route", "confirm"}
    if set(body) != expected or body.get("confirm") is not True:
        raise HTTPException(422, "confirm must be literal true")
    if service is None or controller is None:
        from li import cli
        service = service or cli._operator_service()
        controller = controller or cli._lifecycle_controller()
    if action == "unload-all":
        return _desktop_receipt(controller.unload(all=True, force=False), route="all", display_name="All local models")
    route = body.get("route")
    if not _desktop_route_valid(route):
        raise HTTPException(422, "route must be an exact catalog route")
    outcome = service.resolve_result(route)
    choice = getattr(outcome, "choice", None)
    if getattr(outcome, "kind", None) != "ok" or choice is None:
        raise HTTPException(422, "route is not an available catalog entry")
    if getattr(choice, "available", False) is not True:
        raise HTTPException(409, "selected catalog route is unavailable")
    if action == "unload-selected":
        managed = controller.read_managed()
        if getattr(managed, "kind", None) != "valid" or getattr(managed, "route", None) != choice.route:
            raise HTTPException(409, "selected route does not match the managed entry")
        return _desktop_receipt(controller.unload(all=False, force=False), route=choice.route, display_name=choice.display_name)
    def commit() -> None:
        if service.select(choice.route) is None:
            raise RuntimeError("selection_refused")
    return _desktop_receipt(controller.switch(choice, force=False, commit=commit), route=choice.route, display_name=choice.display_name)


def _desktop_status_payload(*, service=None, controller=None, project_store=None, residency=None, tournament=None) -> dict[str, object]:
    """Path-free status projection for Desktop; missing facts never imply health."""
    if service is None or controller is None or residency is None or tournament is None:
        from li import cli
        service = service or cli._operator_service()
        controller = controller or cli._lifecycle_controller()
        residency = residency or (lambda: tuple(str(item.get("name", "")) for item in runtime.loaded_models() if isinstance(item, dict)))
        tournament = tournament or cli._runner_pids
    project_store = project_store or _project_store
    selection: object = "NOT_CHECKED"
    try:
        choice = service.current()
        if isinstance(getattr(choice, "route", None), str) and isinstance(getattr(choice, "display_name", None), str):
            selection = {"route": choice.route, "display_name": choice.display_name[:160]}
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    managed: object = {"kind": "NOT_CHECKED", "tags": []}
    try:
        state = controller.read_managed()
        kind = getattr(state, "kind", None)
        if kind in {"missing", "corrupt", "stale", "valid"}:
            managed = {"kind": kind, "route": getattr(state, "route", None) if isinstance(getattr(state, "route", None), str) and _DESKTOP_ROUTE.fullmatch(getattr(state, "route")) else None,
                       "tags": _desktop_tags(getattr(state, "tags", ()))}
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    project: object = "NOT_CHECKED"
    discovery: dict[str, object] = {"status": "NOT_CHECKED", "truth": "NOT_CHECKED", "bounds": "NOT_CHECKED"}
    store = None
    try:
        store = project_store()
        active = store.current()
        label = _safe_friendly_label(getattr(active, "name", None))
        if isinstance(getattr(active, "id", None), str) and re.fullmatch(r"[0-9a-f]{32}", active.id):
            if label is not None:
                project = {"id": active.id, "name": label}
            rows = store.refreshes(active.id)
            latest = rows[-1] if rows else None
            if isinstance(latest, dict) and latest.get("status") in {"complete", "incomplete", "unavailable", "no_match"} and latest.get("truth") in {"CONFIRMED", "PARTIAL", "NOT_CHECKED", "NO_MATCH"}:
                mode = latest.get("mode")
                discovery = {"status": latest["status"], "truth": latest["truth"],
                             "bounds": {"retrieval_count": min(len(store.retrievals(active.id)), 64), "complete": bool(latest.get("complete"))}}
                if mode in {"qrag_current", "manifest_then_live", "manifest_current", "live_current"}:
                    discovery["mode"] = mode
    except (KeyError, OSError, RuntimeError, ValueError, TypeError):
        pass
    finally:
        if store is not None:
            try: store.close()
            except (OSError, RuntimeError, ValueError, TypeError): pass
    residents: object = "NOT_CHECKED"
    try: residents = _desktop_tags(tuple(residency()))
    except (OSError, RuntimeError, ValueError, TypeError): pass
    tournament_status: object = "NOT_CHECKED"
    try:
        pids = tournament()
        tournament_status = {"running": bool(pids), "count": min(len(pids), 64)} if isinstance(pids, (tuple, list, set)) else "NOT_CHECKED"
    except (OSError, RuntimeError, ValueError, TypeError): pass
    return {"selection": selection, "managed": managed, "residency": residents, "tournament": tournament_status,
            "project": project, "discovery": discovery}


@app.post("/v1/desktop/operator/load-selected")
async def desktop_load_selected(request: Request) -> JSONResponse:
    body = await _json_object(request)
    return JSONResponse(await asyncio.to_thread(_desktop_lifecycle_action, body, "load-selected"))


@app.post("/v1/desktop/operator/unload-selected")
async def desktop_unload_selected(request: Request) -> JSONResponse:
    body = await _json_object(request)
    return JSONResponse(await asyncio.to_thread(_desktop_lifecycle_action, body, "unload-selected"))


@app.post("/v1/desktop/operator/unload-all")
async def desktop_unload_all(request: Request) -> JSONResponse:
    body = await _json_object(request)
    return JSONResponse(await asyncio.to_thread(_desktop_lifecycle_action, body, "unload-all"))


@app.get("/v1/desktop/status")
async def desktop_status() -> JSONResponse:
    return JSONResponse(await asyncio.to_thread(_desktop_status_payload))


def _conversation_payload(conversation) -> dict[str, object]:
    return {"id": conversation.id, "title": conversation.title,
            "created_at": conversation.created_at, "updated_at": conversation.updated_at,
            "pinned": conversation.pinned, "archived_at": conversation.archived_at,
            "active_branch_id": conversation.active_branch_id, "project_id": conversation.project_id}


def _message_payload(message) -> dict[str, object]:
    return {"id": message.id, "role": message.role, "content": message.content,
            "model": message.model, "created_at": message.created_at}


@app.get("/v1/conversations")
async def list_conversations(q: str = "", archived: bool = False, limit: int = 50,
                             offset: int = 0) -> dict:
    """List a paginated active or archived journal without message bodies."""
    try:
        conversations = _conversation_store().search(
            q, archived=archived, limit=limit, offset=offset)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"object": "list", "data": [_conversation_payload(item) for item in conversations],
            "pagination": {"q": q, "archived": archived, "limit": limit, "offset": offset}}


@app.post("/v1/conversations")
async def create_conversation(request: Request) -> JSONResponse:
    body = await _json_object(request)
    title = body.get("title")
    if not isinstance(title, str):
        raise HTTPException(422, "title must be a string")
    store = _conversation_store()
    try:
        conversation = store.create(title)
        projects = _project_store()
        try:
            try:
                project = projects.current()
            except KeyError:
                project = None
            if project is not None:
                conversation = store.associate_project(conversation.id, project.id)
        finally:
            projects.close()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        _close_conversation_store(store)
    return JSONResponse({"conversation": _conversation_payload(conversation)})


@app.patch("/v1/conversations/{conversation_id}")
async def update_conversation(conversation_id: str, request: Request) -> JSONResponse:
    body = await _json_object(request)
    title = body.get("title")
    if not isinstance(title, str):
        raise HTTPException(422, "title must be a string")
    try:
        conversation = _conversation_store().rename(conversation_id, title)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse({"conversation": _conversation_payload(conversation)})


@app.post("/v1/conversations/{conversation_id}/archive")
async def archive_conversation(conversation_id: str, request: Request) -> JSONResponse:
    body = await _json_object(request)
    archived = body.get("archived")
    if not isinstance(archived, bool):
        raise HTTPException(422, "archived must be a boolean")
    try:
        conversation = _conversation_store().set_archived(conversation_id, archived)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse({"conversation": _conversation_payload(conversation)})


@app.post("/v1/conversations/{conversation_id}/pin")
async def pin_conversation(conversation_id: str, request: Request) -> JSONResponse:
    body = await _json_object(request)
    pinned = body.get("pinned")
    if not isinstance(pinned, bool):
        raise HTTPException(422, "pinned must be a boolean")
    try:
        conversation = _conversation_store().set_pinned(conversation_id, pinned)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse({"conversation": _conversation_payload(conversation)})


@app.post("/v1/conversations/{conversation_id}/resume")
async def resume_conversation(conversation_id: str) -> JSONResponse:
    """Return a bounded visible transcript; raw conversation rows remain intact."""
    store = _conversation_store()
    try:
        conversation = next(item for item in store.list() if item.id == conversation_id)
        messages = store.recent(conversation_id, 100)
    except (KeyError, StopIteration) as exc:
        raise HTTPException(404, f"unknown conversation: {conversation_id}") from exc
    return JSONResponse({"conversation": _conversation_payload(conversation),
                         "messages": [_message_payload(message) for message in messages]})


@app.get("/v1/conversations/{conversation_id}/export")
async def export_conversation(conversation_id: str) -> JSONResponse:
    """Return the deterministic, append-only conversation export."""
    try:
        payload = _conversation_store().export(conversation_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return JSONResponse(payload)


def _attachment_payload(attachment) -> dict[str, object]:
    return {"id": attachment.id, "conversation_id": attachment.conversation_id,
            "message_id": attachment.message_id, "original_name": attachment.original_name,
            "mime_type": attachment.mime_type, "size_bytes": attachment.size_bytes,
            "sha256": attachment.sha256, "relative_path": attachment.relative_path,
            "kind": attachment.kind, "extraction_status": attachment.extraction_status,
            "created_at": attachment.created_at}


@app.post("/v1/conversations/{conversation_id}/attachments")
async def create_attachment(conversation_id: str, request: Request) -> JSONResponse:
    body = await _json_object(request)
    name, mime_type, data_base64 = body.get("name"), body.get("mime_type"), body.get("data_base64")
    if not isinstance(name, str) or not isinstance(mime_type, str) or not isinstance(data_base64, str):
        raise HTTPException(422, "name, mime_type, and data_base64 must be strings")
    try:
        attachment = _attachment_store().create_draft_base64(
            conversation_id, name=name, mime_type=mime_type, data_base64=data_base64)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse({"attachment": _attachment_payload(attachment)})


@app.get("/v1/attachments/{attachment_id}")
async def get_attachment(attachment_id: str) -> JSONResponse:
    attachment = _attachment_store().get(attachment_id)
    if attachment is None:
        raise HTTPException(404, f"unknown attachment: {attachment_id}")
    return JSONResponse({"attachment": _attachment_payload(attachment)})


@app.delete("/v1/attachments/{attachment_id}")
async def delete_attachment(attachment_id: str) -> JSONResponse:
    try:
        _attachment_store().delete_draft(attachment_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse({"deleted": attachment_id})


def _local_retriever():
    """A separate, loopback gateway index; never Factory Q-RAG."""
    from li.local_retrieval import LocalRetriever
    return LocalRetriever(LOCAL_RETRIEVAL_PATH)


def _retrieval_hit_payload(hit) -> dict[str, object]:
    return {"path": hit.path, "line_start": hit.line_start, "line_end": hit.line_end,
            "excerpt": hit.excerpt, "content_hash": hit.content_hash,
            "generation": hit.generation}


@app.post("/v1/local-retrieval/search")
async def search_local_retrieval(request: Request) -> JSONResponse:
    """Search only the operator-refreshed manifest-backed local text index."""
    body = await request.json()
    query = body.get("query")
    limit = body.get("limit", 5)
    if not isinstance(query, str) or not query.strip():
        raise HTTPException(422, "query must be non-empty text")
    if not isinstance(limit, int) or not 1 <= limit <= 10:
        raise HTTPException(422, "limit must be an integer between 1 and 10")
    return JSONResponse({"data": [_retrieval_hit_payload(hit)
                                   for hit in _local_retriever().search(query, limit)]})


@app.post("/v1/local-retrieval/refresh")
async def refresh_local_retrieval(request: Request) -> JSONResponse:
    """Explicit bounded rebuild from fresh C/E manifests, never a drive crawl."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(422, "refresh body must be an object")
    offset = body.get("offset", 0)
    if not isinstance(offset, int) or offset < 0:
        raise HTTPException(422, "offset must be a non-negative integer")
    max_paths = body.get("max_paths", 5000)
    if not isinstance(max_paths, int) or not 1 <= max_paths <= 25000:
        raise HTTPException(422, "max_paths must be an integer between 1 and 25000")
    def _refresh_slice():
        # A timed-out HTTP client does not stop its worker thread.  Serialize
        # this mutable SQLite operation so a retry waits instead of competing
        # with that prior thread and producing "database is locked".
        with LOCAL_RETRIEVAL_REFRESH_LOCK:
            catalog = _cached_manifest_catalog()
            return _local_retriever().refresh(catalog, offset=offset, max_paths=max_paths)
    try:
        # Parsing a multi-million-entry manifest and extracting a slice is I/O
        # work.  Keep it off the event loop so chat and stop controls remain
        # responsive while the operator-owned indexer is running.
        receipt = await asyncio.to_thread(_refresh_slice)
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(503, f"local retrieval refresh unavailable: {exc}") from exc
    return JSONResponse({"indexed": receipt.indexed, "denied": receipt.denied,
                         "generation": receipt.generation, "next_offset": receipt.next_offset})


@app.get("/v1/rolling-context/latest")
async def get_latest_rolling_context() -> JSONResponse:
    from li.rolling_context import get_latest_rolling_work_path, read_latest_rolling_work
    path = get_latest_rolling_work_path()
    if path is None or not path.exists():
        return JSONResponse({"found": False, "content": None, "path": None})
    content = read_latest_rolling_work()
    return JSONResponse({"found": True, "path": str(path), "content": content})


@app.get("/v1/rolling-context/sessions")
async def get_rolling_context_sessions() -> JSONResponse:
    from li.rolling_context import list_rolling_sessions
    return JSONResponse({"sessions": list_rolling_sessions()})


@app.get("/v1/rolling-context/{session_id}")
async def get_session_rolling_context(session_id: str) -> JSONResponse:
    from li.rolling_context import RollingContextSession
    session = RollingContextSession(session_id=session_id)
    if not session.session_file.exists():
        raise HTTPException(404, f"rolling context session {session_id} not found")
    content = session.session_file.read_text(encoding="utf-8")
    summary = session.summary_file.read_text(encoding="utf-8") if session.summary_file.exists() else None
    return JSONResponse({"session_id": session_id, "path": str(session.session_file),
                         "content": content, "summary": summary})


@app.get("/health")
async def health() -> dict:
    from farm.telemetry import gpu_sample
    used, free, util = gpu_sample()
    return {
        "ok": runtime.server_up(),
        "ollama_host": config.OLLAMA_HOST,
        "vram": {"used_mib": used, "free_mib": free, "util_pct": util,
                 "total_mib": config.GPU_TOTAL_MIB},
        "loaded": [m["name"] for m in runtime.loaded_models()],
        "recipes_available": len(_recipes()),
    }


@app.get("/v1/desktop/bootstrap")
async def desktop_bootstrap() -> dict[str, object]:
    """Public renderer bootstrap deliberately contains capabilities, never credentials."""
    return AUTH.bootstrap_payload()


@app.get("/v1/capabilities")
async def capabilities() -> dict[str, object]:
    """Bearer-only, token-free contract advertised to local audit clients."""
    return {"version": 1, "reviewed_read_only": {"version": 1, "schema": "reviewed_read_only_v1"}}


@app.get("/v1/desktop/catalog")
async def desktop_catalog() -> dict[str, object]:
    return {"data": _desktop_catalog()}


def _desktop_available_routes():
    entries = _desktop_catalog()
    return {item["route"] for entry in entries for item in (entry, *entry.get("operating_modes", []))
            if item.get("available") is True}


@app.get("/v1/settings")
async def get_settings() -> dict[str, object]:
    available_routes = _desktop_available_routes()
    try:
        return SETTINGS.read(available_routes=available_routes)
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.patch("/v1/settings")
async def patch_settings(request: Request) -> JSONResponse:
    body = await _json_object(request)
    available_routes = _desktop_available_routes()
    try:
        settings = SETTINGS.patch(body, available_routes=available_routes)
    except ValueError as exc:
        raise HTTPException(503 if str(exc) == "no available models" else 422, str(exc)) from exc
    return JSONResponse(settings)


# --------------------------------------------------------------------------
# Safety envelope
# --------------------------------------------------------------------------
def _workspace_root(req_body: dict) -> Path:
    """The jail root.  A client may name a workspace, but never escape the
    configured roots -- an IDE plugin is not a trusted caller."""
    allowed = [Path(p).resolve() for p in json.loads(
        (config.ROOT / "allowed_roots.json").read_text()
    )] if (config.ROOT / "allowed_roots.json").exists() else [config.WORKSPACE_DIR.resolve()]

    want = req_body.get("workspace") or req_body.get("metadata", {}).get("workspace")
    if not want and isinstance(req_body.get("conversation_id"), str):
        conversations = _conversation_store()
        try:
            project_id = conversations.project_id(req_body["conversation_id"])
        except KeyError:
            project_id = None  # The conversation validator reports unknown IDs.
        finally:
            _close_conversation_store(conversations)
        if project_id:
            projects = _project_store()
            try:
                want = projects.get(project_id).root
            except KeyError as exc:
                raise HTTPException(403, "conversation project is no longer registered") from exc
            finally:
                projects.close()
    if not want:
        return allowed[0]
    if not isinstance(want, str) or not want.strip() or any(ord(char) < 32 for char in want):
        raise HTTPException(403, "workspace is not approved")
    try:
        from li.projects import canonical_project_root, is_windows_protected_or_broad
        if is_windows_protected_or_broad(want):
            raise ValueError("workspace is protected or too broad")
    except (OSError, RuntimeError, ValueError, TypeError):
        raise HTTPException(403, "workspace is not approved")
    native_wsl = os.name != "nt" and re.fullmatch(r"([A-Za-z]):[\\/](.*)", want)
    raw = (Path("/mnt") / native_wsl.group(1).lower() / native_wsl.group(2).replace("\\", "/")) if native_wsl else Path(want)
    # `resolve()` hides an input symlink.  Registered rows permit a vetted
    # directory, never a caller-controlled alias into it (including a parent
    # component which would otherwise disappear during resolve()).
    probe = Path(raw.anchor) if raw.is_absolute() else Path.cwd()
    try:
        has_link_component = False
        for component in raw.parts[1 if raw.is_absolute() else 0:]:
            probe /= component
            if probe.is_symlink():
                has_link_component = True
                break
    except OSError:
        has_link_component = True
    if raw.is_symlink() or has_link_component:
        raise HTTPException(403, "workspace symlink is not allowed")
    p = raw.resolve()
    for root in allowed:
        try:
            p.relative_to(root)
            return p
        except ValueError:
            continue
    # A registered project may be used exactly at or below its vetted root.
    # Revalidate both sides: a durable row is a claim, never an escape permit.
    try:
        candidate = Path(canonical_project_root(want))
        store = _project_store()
        try:
            registered = []
            for item in store.list():
                try:
                    registered.append(Path(canonical_project_root(item.root)))
                except (OSError, RuntimeError, ValueError, TypeError):
                    continue
        finally:
            store.close()
        for registered_root in registered:
            try:
                candidate.relative_to(registered_root)
                return candidate
            except ValueError:
                continue
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    raise HTTPException(403, "workspace is not approved")


def _audit(**fields) -> None:
    fields["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with AUDIT.open("a") as f:
        f.write(json.dumps(fields, default=str) + "\n")
        f.flush()


def _conversation_store():
    """The one journal shared by the terminal and desktop gateway."""
    from li.conversations import ConversationStore
    return ConversationStore(CONVERSATIONS_PATH)


def _close_conversation_store(store) -> None:
    if store is not None:
        store.close()


def _attachment_store():
    from server.attachments import AttachmentStore
    return AttachmentStore(ATTACHMENTS_ROOT, _conversation_store())


async def _json_object(request: Request) -> dict:
    """Decode one mutation body and keep malformed JSON on the 422 contract."""
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(422, "request body must be valid JSON object") from exc
    if not isinstance(body, dict):
        raise HTTPException(422, "request body must be a JSON object")
    return body


def _project_store():
    from li.projects import ProjectStore
    return ProjectStore(config.ROOT / "state" / "projects.sqlite3")


def _file_service(*, desktop: bool = False):
    from li.file_operations import FileOperationService
    store = _project_store()
    try:
        try:
            roots = [store.current().root]
        except KeyError:
            if not desktop:
                raise
            workspace = Path(config.WORKSPACE_DIR)
            workspace.mkdir(parents=True, exist_ok=True)
            roots = [workspace]
    finally:
        store.close()
    return FileOperationService(roots, state_root=config.ROOT / "state" / "file_operations")


@app.get("/v1/projects")
async def projects_list() -> dict[str, object]:
    store = _project_store()
    try:
        try: current = store.current().id
        except KeyError: current = None
        return {"data": [project.__dict__ for project in store.list()], "current_id": current}
    finally:
        store.close()


@app.get("/v1/projects/current")
async def projects_current() -> dict[str, object]:
    store = _project_store()
    try:
        return store.current().__dict__
    except KeyError as exc:
        raise HTTPException(404, "no active project") from exc
    finally:
        store.close()


@app.post("/v1/projects/select")
async def projects_select(request: Request) -> dict[str, object]:
    body = await _json_object(request)
    known = ({"project_id"}, {"root", "name"})
    if set(body) not in known or ("project_id" in body and not isinstance(body["project_id"], str)) or ("root" in body and (not isinstance(body["root"], str) or not isinstance(body["name"], str))):
        raise HTTPException(422, "project_id or root and name are required")
    store = _project_store()
    try:
        if "project_id" in body: return store.select(body["project_id"]).__dict__
        return store.add_project(body["root"], body["name"], active=True).__dict__
    except KeyError as exc: raise HTTPException(404, "project not found") from exc
    except ValueError as exc: raise HTTPException(422, "project refused") from exc
    finally: store.close()


async def _file_request(request: Request, operation: str) -> JSONResponse:
    body = await _json_object(request)
    allowed = {
        "find": {"query", "max_files", "scope"}, "audit": {"path", "scope"}, "read": {"path", "scope", "max_chars"},
    }[operation]
    if set(body) - allowed:
        raise HTTPException(422, "unknown file-operation fields")
    required = {"find": ("query",), "audit": ("path",), "read": ("path",)}[operation]
    if any(not isinstance(body.get(key), str) for key in required) or ("max_files" in body and (not isinstance(body["max_files"], int) or isinstance(body["max_files"], bool))) or ("max_chars" in body and (not isinstance(body["max_chars"], int) or isinstance(body["max_chars"], bool))):
        raise HTTPException(422, "invalid file-operation field types")
    if body.get("scope", "project") not in {"project", "desktop"}:
        raise HTTPException(422, "scope must be project or desktop")
    desktop = body.get("scope") == "desktop"
    try:
        service = _file_service(desktop=desktop)
        if operation == "find": result = await asyncio.to_thread(service.find, body.get("query"), max_files=body.get("max_files", 100), desktop=desktop)
        elif operation == "audit": result = await asyncio.to_thread(service.audit, body.get("path"), desktop=desktop)
        elif operation == "read": result = await asyncio.to_thread(service.read, body.get("path"), desktop=desktop, max_chars=body.get("max_chars", 8000))
        else: raise RuntimeError("unsupported read-only file operation")
        return JSONResponse(result.__dict__)
    except KeyError as exc:
        raise HTTPException(404, "no active project") from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "file or checkpoint not found") from exc
    except FileExistsError as exc:
        raise HTTPException(409, "target exists") from exc
    except __import__("li.file_operations", fromlist=["DesktopUnavailable"]).DesktopUnavailable as exc:
        raise HTTPException(503, {"truth": "NOT_CHECKED", "reason": "desktop_unavailable"}) from exc
    except OSError as exc:
        raise HTTPException(422, "file operation unavailable") from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "file operation refused") from exc


@app.post("/v1/files/find")
async def files_find(request: Request) -> JSONResponse: return await _file_request(request, "find")
@app.post("/v1/files/read")
async def files_read(request: Request) -> JSONResponse: return await _file_request(request, "read")
@app.post("/v1/files/audit")
async def files_audit(request: Request) -> JSONResponse: return await _file_request(request, "audit")
@app.post("/v1/files/create")
async def files_create(_request: Request) -> JSONResponse: return _legacy_file_mutation_disabled()
@app.post("/v1/files/amend")
async def files_amend(_request: Request) -> JSONResponse: return _legacy_file_mutation_disabled()
@app.post("/v1/files/restore")
async def files_restore(_request: Request) -> JSONResponse: return _legacy_file_mutation_disabled()


def _legacy_file_mutation_disabled() -> JSONResponse:
    return JSONResponse(
        status_code=410,
        content={
            "error_code": "LEGACY_FILE_MUTATION_DISABLED",
            "message": "Use a task-bound recoverable file transaction.",
            "replacement": "/v1/goals/file-transactions/prepare",
        },
    )


@app.post("/v1/discovery/find")
async def discovery_find(request: Request) -> JSONResponse:
    """Resolve a described artifact through bounded Q-RAG/current-disk evidence."""
    body = await _json_object(request)
    allowed = {"description", "project_root", "approved_root"}
    unknown = set(body) - allowed
    if unknown:
        raise HTTPException(422, "unknown discovery fields: " + ", ".join(sorted(unknown)))
    description = body.get("description")
    if not isinstance(description, str):
        raise HTTPException(422, "description must be a string")
    project_root = body.get("project_root", str(config.WORKSPACE_DIR))
    approved_root = body.get("approved_root")
    if not isinstance(project_root, str) or (approved_root is not None and not isinstance(approved_root, str)):
        raise HTTPException(422, "project_root and approved_root must be strings")
    try:
        result = await asyncio.to_thread(qrag_client.discover, description, project_root, approved_root)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse(result.to_dict())


@app.get("/v1/discovery/status")
async def discovery_status() -> dict[str, Any]:
    """Return only query-free Q-RAG readiness and bounded last-result metadata."""
    return await asyncio.to_thread(qrag_client.status)


async def _persistent_chat_messages(body: dict, messages: list[dict], attachment_contexts=None, *, policy=None):
    if "qrag_retrieval" in body and type(body["qrag_retrieval"]) is not bool:
        raise HTTPException(422, "qrag_retrieval must be a boolean")
    if not body.get("qrag_retrieval"):
        if policy is not None:
            return await _persistent_policy_messages(body, messages, attachment_contexts, policy=policy)
        return (_persistent_direct_messages(body, messages, attachment_contexts)
                if attachment_contexts is not None else _persistent_direct_messages(body, messages))
    from li.verified_context import verified_context
    query = next((str(message.get("content", "")) for message in reversed(messages) if message.get("role") == "user"), "")
    kwargs = {"byte_budget": policy.evidence_byte_limit} if policy is not None else {}
    evidence = await asyncio.to_thread(verified_context, query, _workspace_root(body), **kwargs)
    if policy is not None:
        return await _persistent_policy_messages(body, messages, attachment_contexts, evidence, policy=policy)
    return _persistent_direct_messages(body, messages, attachment_contexts, evidence)


async def _persistent_policy_messages(*args, policy):
    prepared = _persistent_direct_messages(*args, policy=policy, _async_assembly=True)
    # Requests without a journal have nothing to assemble.
    return await prepared if hasattr(prepared, "__await__") else prepared


def _persistent_direct_messages(body: dict, messages: list[dict],
                                attachment_contexts: list[dict[str, str]] | None = None,
                                verified_evidence: dict | None = None, *, policy=None, _async_assembly=False):
    """Prepend bounded durable history to a single new direct-model turn.

    A client that names a conversation sends only its next user turn.  Accepting a
    whole browser-side transcript as well would duplicate history on every request
    and make switching clients silently change the model context.
    """
    conversation_id = body.get("conversation_id")
    if conversation_id is None:
        return messages, None, None, None, []
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise HTTPException(422, "conversation_id must be a non-empty string")
    if len(messages) != 1 or messages[0].get("role") != "user":
        raise HTTPException(422, "a persistent direct chat accepts exactly one new user message")
    current = messages[0]
    raw_content = current.get("content")
    if not isinstance(raw_content, str):
        raise HTTPException(422, "a persistent conversation requires text in its new user message")
    content = raw_content.strip()
    if not content:
        raise HTTPException(422, "a persistent direct chat message needs text content")
    store = _conversation_store()
    include_local_files = body.get("local_retrieval", False)
    if not isinstance(include_local_files, bool):
        store.close()
        raise HTTPException(422, "local_retrieval must be a boolean")
    file_sources: list[dict] = []
    source_context_ids = []
    attachment_contexts = attachment_contexts or []
    attachment_blocks = [f"[Attached file: {item['label']}]\n{item['content']}" for item in attachment_contexts]
    model_content = raw_content + ("\n\n" + "\n\n".join(attachment_blocks) if attachment_blocks else "")

    def history_matches(query: str):
        # Conversation search is bounded, local, and raw-message based.  It
        # makes older turns available after the recent-turn window fills, while
        # `assemble` removes duplicates already selected as recent context.
        terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]{2,}", query)]
        if terms:
            for message in store.messages(conversation_id):
                if all(term in message.content.lower() for term in terms):
                    yield message.id, message.content

    def retrieve(query: str):
        if policy is None:
            yield from history_matches(query)
        if verified_evidence is not None:
            file_sources.extend(verified_evidence["sources"])
            source_context_ids.extend(item["id"] for item in verified_evidence["sources"])
            yield from verified_evidence["contexts"]
            if policy is not None:
                yield from history_matches(query)
            return
        if not include_local_files:
            if policy is not None:
                yield from history_matches(query)
            return
        try:
            hits = _local_retriever().search(query, 3)
        except sqlite3.Error:
            return
        for hit in hits:
            payload = _retrieval_hit_payload(hit)
            file_sources.append(payload)
            source_context_ids.append(f"file:{hit.content_hash}:{hit.path}:{hit.line_start}")
            citation = (f"[Local file: {hit.path}:{hit.line_start}-{hit.line_end}; "
                        f"{hit.content_hash}]\n{hit.excerpt}")
            yield f"file:{hit.content_hash}:{hit.path}:{hit.line_start}", citation
        if policy is not None:
            yield from history_matches(query)
    try:
        # SQLite connections stay on their creator thread. Only immutable
        # message records and materialized evidence cross into tokenization.
        recent = tuple(store.recent(conversation_id, 100))
        retrieved = tuple(retrieve(content))
    except KeyError as exc:
        store.close()
        raise HTTPException(404, str(exc)) from exc
    except BaseException:
        store.close()
        raise

    assembly_cancelled = threading.Event()

    def count_content(text):
        if assembly_cancelled.is_set():
            raise asyncio.CancelledError()
        return policy.count(text) + 32

    def build_package():
        from li.context import assemble
        snapshot = SimpleNamespace(recent=lambda _conversation_id, _limit: recent)
        if policy is None:
            return assemble(snapshot, conversation_id, content, context_budget=8192,
                            response_reserve=2048, retrieve=lambda _query: retrieved)
        return assemble(snapshot, conversation_id, model_content,
                context_budget=policy.context_tokens,
                response_reserve=policy.budget.output_tokens + policy.budget.margin_tokens,
                retrieve=lambda _query: retrieved, count_tokens=count_content,
                evidence_budget=policy.budget.evidence_tokens)

    def finish(package):
        selected_sources = [source for source, identity in zip(file_sources, source_context_ids)
                    if identity in package.source_ids]
        # Preserve exact journal text and attach extracted content only to the
        # current model turn. Source receipts describe selected evidence only.
        model_turn = {**current, "content": model_content}
        if attachment_contexts:
            selected_sources.extend({"label": item["label"], "kind": "attachment", "id": item["id"]}
                            for item in attachment_contexts)
        return package.messages[:-1] + [model_turn], store, conversation_id, raw_content, selected_sources

    @contextmanager
    def assembly_errors():
        try:
            yield
        except ValueError as exc:
            store.close()
            raise HTTPException(422, str(exc)) from exc
        except BaseException:
            store.close()
            raise

    async def finish_async():
        with assembly_errors():
            try:
                return finish(await asyncio.to_thread(build_package))
            except asyncio.CancelledError:
                # Native tokenizer calls cannot be forcibly interrupted. Stop
                # before the next text; the worker never owns a live DB handle.
                assembly_cancelled.set()
                raise

    if _async_assembly:
        return finish_async()
    with assembly_errors():
        return finish(build_package())


async def _close_async_iterator(iterator) -> None:
    closer = getattr(iterator, "aclose", None)
    if closer is not None:
        result = closer()
        if hasattr(result, "__await__"):
            await result


async def _direct_generation_deltas(job_id: str, *, model: str, tag: str, direct_messages: list[dict],
                                    conversation_store, conversation_id: str | None,
                                    conversation_user_content: str | None,
                                    retrieval_sources: list[dict], attachment_store,
                                    attachment_ids: list[str], attachment_reservation: str | None,
                                    num_ctx: int = 8192):
    """Yield real direct-model deltas and finalize durable state only on done."""
    from farm.client import LocalClient
    from li.request_context import request_policy

    upstream = None
    content_parts: list[str] = []
    final: dict = {}
    t0 = time.time()
    monotonic_start, first_token_ms = time.monotonic(), None
    try:
        if GENERATIONS.state(job_id) in {"completed", "cancelled", "failed"}:
            return
        policy = await asyncio.to_thread(request_policy, tag, num_ctx)
        input_used = await asyncio.to_thread(lambda: sum(
            policy.count(str(message.get("content", ""))) + 32 for message in direct_messages))
        if input_used > policy.budget.input_limit:
            raise ValueError("direct conversation context budget exceeded; shorten input or select a validated larger context")
        if GENERATIONS.state(job_id) in {"completed", "cancelled", "failed"}:
            return
        upstream = LocalClient(tag, num_ctx=num_ctx, keep_alive="30m").chat_stream(
            direct_messages, max_tokens=policy.budget.output_tokens, think=False)
        task = asyncio.current_task()
        if task is not None and GENERATIONS.task(job_id) is None:
            GENERATIONS.bind_task(job_id, task)
        GENERATIONS.running(job_id, {"streaming": True})
        GENERATIONS.emit(job_id, "status", {"state": "loading", "context_budget": {
            "requested_context": num_ctx, "input_used": input_used,
            "input_limit": policy.budget.input_limit, "output_reserved": policy.budget.output_tokens,
            "margin_tokens": policy.budget.margin_tokens, "estimator": policy.estimator,
            "note": policy.note, "scope": "text-content-and-template-reserve"}})
        async for chunk in upstream:
            if chunk.get("error"):
                raise RuntimeError("Model runtime: " + str(chunk["error"])[:400])
            message = chunk.get("message") or {}
            piece = message.get("content") or ""
            if piece:
                if first_token_ms is None:
                    first_token_ms = (time.monotonic() - monotonic_start) * 1000
                    GENERATIONS.emit(job_id, "status", {"state": "generating", "first_token_ms": first_token_ms})
                content_parts.append(piece)
                GENERATIONS.emit(job_id, "delta", {"content": piece})
                yield "delta", piece
            if chunk.get("done"):
                final = chunk
                break
        if not final:
            raise RuntimeError("Ollama stream closed before its terminal usage chunk")
        if final.get("done_reason") == "length":
            raise RuntimeError("Response reached its output limit; partial answer was not saved as complete")

        answer = "".join(content_parts)
        if not answer.strip():
            raise RuntimeError("Selected model returned no conversational content")
        input_tokens = final.get("prompt_eval_count")
        output_tokens = final.get("eval_count")
        usage = {"prompt_tokens": input_tokens, "completion_tokens": output_tokens,
                 "total_tokens": (input_tokens or 0) + (output_tokens or 0),
                 "usage_missing": input_tokens is None and output_tokens is None}
        duration = final.get("eval_duration")
        timing = {"loading_ms": final["load_duration"] / 1_000_000 if isinstance(final.get("load_duration"), (int, float)) else None,
                  "first_token_ms": first_token_ms, "elapsed_ms": (time.monotonic() - monotonic_start) * 1000,
                  "tokens_per_second": (output_tokens or 0) / (duration / 1_000_000_000) if isinstance(duration, (int, float)) and duration > 0 else None}
        if isinstance(final.get("context_budget"), dict):
            timing["context_budget"] = final["context_budget"]
        prompt_duration = final.get("prompt_eval_duration")
        if isinstance(prompt_duration, (int, float)) and prompt_duration > 0:
            timing["prompt_processing_ms"] = prompt_duration / 1_000_000
            timing["prompt_tokens_per_second"] = (input_tokens or 0) / (prompt_duration / 1_000_000_000)
        timing["output_termination"] = final.get("done_reason")
        usage.update(timing)
        GENERATIONS.emit(job_id, "timing", timing)
        GENERATIONS.emit(job_id, "sources", {"sources": retrieval_sources})
        GENERATIONS.emit(job_id, "usage", usage)
        with METRICS.open("a") as f:
            f.write(json.dumps({
                "ts": time.time(), "generation_id": job_id, "arm": "direct::" + tag,
                "model": model, "wall_s": round(time.time() - t0, 2), "telemetry": {},
                "stats": [usage], "models": [tag], "residency": "single", "touched": [],
                "checkpoint": None,
            }, default=str) + "\n")
        # The journal is the last fallible operation before completion: failed
        # telemetry must never leave a durable user/assistant pair behind.
        if conversation_store is not None:
            from li.cli import record_turn
            if attachment_store is not None:
                attachment_store.finalize_turn(conversation_id, attachment_ids, attachment_reservation,
                                               conversation_user_content, answer, tag)
            else:
                record_turn(conversation_store, conversation_id, conversation_user_content, answer, tag)
        GENERATIONS.complete(job_id, usage)
        yield "done", ""
    except (asyncio.CancelledError, GeneratorExit):
        GENERATIONS.cancelled(job_id)
        raise
    except Exception as exc:  # an SSE error is terminal but retains the draft for retry
        GENERATIONS.fail(job_id, f"{type(exc).__name__}: {exc}")
        yield "error", f"{type(exc).__name__}: {exc}"
    finally:
        if GENERATIONS.state(job_id) not in {"completed", "cancelled", "failed"}:
            # ASGI closes an async generator with GeneratorExit on a browser
            # disconnect; that path runs finally without reliably entering an
            # except clause at the suspended yield site.
            GENERATIONS.cancelled(job_id)
        try:
            if upstream is not None:
                await _close_async_iterator(upstream)
        finally:
            try:
                if attachment_store is not None and attachment_reservation is not None:
                    try:
                        attachment_store.release_reservation(attachment_reservation)
                    except Exception:
                        log.exception("attachment reservation cleanup failed")
            finally:
                _close_conversation_store(conversation_store)


class _GenerationRequest:
    """Small request adapter so the jobs endpoint reuses gateway validation."""

    def __init__(self, body: dict, emit=None, owned_job=False, collected_result=None):
        self.body = body
        self.emit = emit
        self.owned_job = owned_job
        self.collected_result = collected_result

    async def json(self) -> dict:
        return self.body


def _validated_attachment_ids(body: dict, arm_id: str) -> list[str]:
    attachment_ids = body.get("attachment_ids", [])
    if attachment_ids is None:
        attachment_ids = []
    if not isinstance(attachment_ids, list) or not all(isinstance(item, str) for item in attachment_ids):
        raise HTTPException(422, "attachment_ids must be a list of IDs")
    if attachment_ids and not arm_id.startswith("direct::"):
        raise HTTPException(422, "Attachments require a direct installed model; farm recipes are text-only")
    return attachment_ids


def _reviewed_read_only(body: dict, arm_id: str | None = None) -> bool:
    """Validate the no-mutation gateway contract before route execution."""
    if "reviewed_read_only" in body and type(body["reviewed_read_only"]) is not bool:
        raise HTTPException(422, "reviewed_read_only must be a boolean")
    reviewed = body.get("reviewed_read_only", False)
    if not reviewed:
        return False
    # Durable turn/attachment handling is intentionally unavailable: a review
    # has no journal mutation path and cannot be smuggled through direct chat.
    if "conversation_id" in body or "attachment_ids" in body:
        raise HTTPException(422, "reviewed read-only requests cannot use durable conversations or attachments")
    if arm_id is not None and arm_id.startswith("direct::"):
        raise HTTPException(422, "reviewed read-only requests require a farm recipe route")
    return True


@app.post("/v1/generations")
async def create_generation(request: Request) -> JSONResponse:
    body = await _json_object(request)
    body = dict(body)
    _reviewed_read_only(body)
    requested_model = body.get("model", "farm/auto")
    route_decision = _smart_route_for_request(requested_model, body.get("messages", []), body)
    if route_decision is not None and route_decision.selected_route is None:
        raise HTTPException(503, {"error": "no qualified Auto route", "route": route_decision.public_metadata()})
    resolved_model = route_decision.selected_route if route_decision is not None else requested_model
    arm_id, _opts = _resolve(resolved_model)
    _reviewed_read_only(body, arm_id)
    _validated_attachment_ids(body, arm_id)
    if not arm_id.startswith("direct::"):
        job_id = GENERATIONS.start({"model": requested_model, "arm": arm_id,
                                    "route": route_decision.public_metadata() if route_decision else None})
        body["_generation_id"] = job_id

        async def _run_recipe_job() -> None:
            job_started = _generation_clock()
            preparation_ms = 0.0
            first_activity_ms = None
            first_visible_ms = None
            task = asyncio.current_task()
            if task is not None and GENERATIONS.task(job_id) is None:
                GENERATIONS.bind_task(job_id, task)
            try:
                GENERATIONS.running(job_id, {"streaming": bool(body.get("chat_only")),
                                             "buffered": not bool(body.get("chat_only"))})
                streamed = False
                timing = {}
                def emit(kind, data):
                    nonlocal streamed, timing, first_activity_ms, first_visible_ms
                    data = dict(data)
                    elapsed = (_generation_clock() - job_started) * 1000
                    if kind == "status":
                        if (data.get("first_activity_ms") is not None or
                                data.get("stage_first_token_ms") is not None):
                            if first_activity_ms is None: first_activity_ms = elapsed
                            data["first_activity_ms"] = first_activity_ms
                        if data.get("first_token_ms") is not None:
                            if first_visible_ms is None: first_visible_ms = elapsed
                            data["first_token_ms"] = first_visible_ms
                    if kind == "delta" and data.get("content"):
                        if first_activity_ms is None: first_activity_ms = elapsed
                        if first_visible_ms is None: first_visible_ms = elapsed
                    if kind == "timing":
                        # Whole-job clocks include preparation and prompt assembly,
                        # starting after queue ownership. Preserve native stage speed.
                        data["recipe_elapsed_ms"] = data.get("elapsed_ms")
                        data.update(elapsed_ms=elapsed, preparation_ms=preparation_ms,
                                    first_activity_ms=first_activity_ms,
                                    first_token_ms=first_visible_ms,
                                    timing_scope="job-after-runtime-lease")
                        if isinstance(data.get("loading_ms"), (int, float)):
                            data["loading_ms"] += preparation_ms
                    if kind == "delta": streamed = True
                    if kind == "timing": timing = data
                    GENERATIONS.emit(job_id, kind, data)
                if resolved_model.startswith("farm/operating:"):
                    preparation_started = _generation_clock()
                    from li import cli
                    from server.operating_preparation import prepare_operating_choice
                    choice = cli._operator_service().resolve(resolved_model)
                    if choice is None:
                        raise RuntimeError("Selected operating mode is unavailable")
                    emit("status", {"state": "loading", "note": "Preparing your selected operating mode"})
                    await prepare_operating_choice(cli._lifecycle_controller(), choice)
                    preparation_ms = (_generation_clock() - preparation_started) * 1000
                buffered_body = dict(body)
                buffered_body["stream"] = False
                response = await chat_completions(_GenerationRequest(buffered_body, emit=emit))
                payload = json.loads(response.body)
                answer = payload["choices"][0]["message"]["content"]
                usage = {**payload.get("usage", {}), **timing}
                sources = payload.get("farm", {}).get("retrieval_sources", [])
                route = payload.get("farm", {}).get("route")
                if not streamed:
                    GENERATIONS.emit(job_id, "delta", {"content": answer, "buffered": True, "route": route})
                GENERATIONS.emit(job_id, "farm_metadata", {"usage": usage, "farm": payload.get("farm", {})})
                GENERATIONS.emit(job_id, "sources", {"sources": sources, "route": route})
                GENERATIONS.emit(job_id, "usage", {**usage, "route": route})
                journal = getattr(response, "_generation_journal", None)
                if journal is not None:
                    from li.cli import record_turn
                    store, conversation_id, user_content, journal_answer, journal_model = journal
                    try:
                        record_turn(store, conversation_id, user_content, journal_answer, journal_model)
                    finally:
                        _close_conversation_store(store)
                if isinstance(request, _GenerationRequest) and request.collected_result is not None:
                    request.collected_result["payload"] = payload
                GENERATIONS.complete(job_id, {**usage, "route": route})
            except asyncio.CancelledError:
                GENERATIONS.cancelled(job_id)
                raise
            except Exception as exc:
                GENERATIONS.fail(job_id, f"{type(exc).__name__}: {exc}",
                                 {"route": getattr(exc, "route_metadata", None)})

        async def _serialized_recipe():
            from server.runtime_lease import runtime_lease
            async with runtime_lease(RUNTIME_STATE_PATH):
                await _run_recipe_job()
        runner_task = asyncio.create_task(_serialized_recipe())
        GENERATIONS.bind_task(job_id, runner_task)
        return JSONResponse({"id": job_id, "state": GENERATIONS.state(job_id)})

    body["stream"] = True
    response = await chat_completions(_GenerationRequest(body, owned_job=True))
    job_id = response.headers.get("x-generation-id")
    if not job_id:
        raise HTTPException(503, "direct generation did not create a job")

    async def _drain() -> None:
        from server.runtime_lease import runtime_lease
        try:
            async with runtime_lease(RUNTIME_STATE_PATH):
                async for _chunk in response.body_iterator:
                    pass
        finally:
            abandon = getattr(response, "_abandon_unstarted", None)
            if abandon is not None:
                abandon()

    drain_task = asyncio.create_task(_drain())
    GENERATIONS.bind_task(job_id, drain_task)
    # A task cancelled before its first turn does not execute its finally.
    drain_task.add_done_callback(lambda _task: getattr(response, "_abandon_unstarted", lambda: None)())
    return JSONResponse({"id": job_id, "state": GENERATIONS.state(job_id)})


@app.get("/v1/generations/{job_id}/events")
async def generation_events(job_id: str) -> StreamingResponse:
    try:
        GENERATIONS.state(job_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc

    async def _events():
        cursor = 0
        while True:
            for event in GENERATIONS.replay(job_id, cursor):
                if event["seq"] > cursor:
                    cursor = event["seq"]
                    yield event_frame(event)
                    if event["type"] == "done":
                        return
            await asyncio.sleep(0.02)

    return StreamingResponse(_events(), media_type="text/event-stream")


@app.post("/v1/generations/{job_id}/cancel")
async def cancel_generation(job_id: str) -> JSONResponse:
    try:
        state = await GENERATIONS.cancel(job_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return JSONResponse({"id": job_id, "state": state})


async def _collect_operating_generation(body, request=None):
    """Keep the collecting API shape without bypassing the shared job owner."""
    collected = {}
    response = await create_generation(_GenerationRequest(body, collected_result=collected))
    job_id = json.loads(response.body)["id"]
    task = GENERATIONS.task(job_id)
    disconnected = False
    receive = getattr(request, "receive", None)
    try:
        if task is not None:
            while receive is not None and not task.done():
                # JSON has already consumed the complete body. Read the remaining
                # disconnect event with a real deadline: is_disconnected uses a
                # pre-cancelled scope that can starve middleware receive calls.
                try:
                    message = await asyncio.wait_for(receive(), timeout=.1)
                except TimeoutError:
                    continue
                if message["type"] == "http.disconnect":
                    disconnected = True
                    raise asyncio.CancelledError
            await asyncio.shield(task)
    except asyncio.CancelledError:
        # A disconnected collector must not abandon native preparation/work.
        cleanup = asyncio.create_task(GENERATIONS.cancel(job_id))
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        cleanup.result()
        if disconnected:
            raise HTTPException(499, "Client disconnected; generation cancelled")
        raise
    if GENERATIONS.state(job_id) != "completed":
        error = next((event["data"].get("message") for event in GENERATIONS.replay(job_id)
                      if event["type"] == "error"), None)
        raise HTTPException(503, error or "Operating generation did not complete")
    return JSONResponse(collected["payload"], headers={"X-Generation-ID": job_id})


# --------------------------------------------------------------------------
# Chat completions
# --------------------------------------------------------------------------
def _dpe_policy() -> dict:
    """The default-plus-exceptions policy (SPEC 71).

    It used to be preferred here on the strength of "83% oracle agreement against
    the per-domain fit's 60%". Both figures are IN-SAMPLE, and SPEC 144 measured
    the comparison properly: under leave-one-task-out, default-only,
    default+exceptions and the per-domain rule all solve **17/30**. The numeric
    justification for this choice does not survive cross-validation and has been
    removed rather than left to imply a measured advantage.

    The non-numeric reason does survive, and is now the whole reason: this policy
    is honest about its reach. It names the tasks it routes away from the default
    and passes everything else through. The per-domain rule instead claims
    coverage of tasks it was never fitted on -- and SPEC 144 caught it doing
    exactly that, routing differently on 22 of 30 held-out tasks to net zero.
    """
    p = config.RESULTS_DIR / "routing_policy_dpe.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def _policy() -> dict:
    """Load the fitted routing policy, or an empty dict if it has not been fit.

    Never falls back to a hardcoded arm: `farm/auto` claiming to be "the fitted
    policy" while serving a guess would be the exact substitution this project
    keeps catching.  With no policy on disk the request fails loudly."""
    p = config.RESULTS_DIR / "routing_policy.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def _smart_router_inputs():
    """Catalog and policy inputs only; deliberately no model/config mutation."""
    from li.operator_catalog import operator_choices
    from li.smart_router import RuntimeRouteFacts, load_policy

    policy_path = config.RESULTS_DIR / "smart_routing_policy.json"
    policy = load_policy(policy_path)
    choices = operator_choices(config.RESULTS_DIR)
    try:
        installed = runtime.installed_tags()
    except Exception:
        installed = set()
    loaded = {str(item.get("name")) for item in runtime.loaded_models()
              if isinstance(item, dict) and item.get("name")}
    try:
        from farm.telemetry import gpu_sample
        _used, free_vram_mib, _util = gpu_sample()
    except Exception:
        free_vram_mib = None

    def fact_value(route_facts: dict, name: str, fallback=None):
        value = route_facts.get(name, {})
        if not isinstance(value, dict):
            return fallback, "unknown"
        return value.get("value", fallback), str(value.get("source", "unknown"))

    facts = {}
    for choice in choices:
        route_facts = policy.get("route_facts", {}).get(choice.route, {})
        context, context_source = fact_value(route_facts, "context_tokens", choice.num_ctx)
        required_vram, vram_source = fact_value(route_facts, "required_vram_mib")
        cold, cold_source = fact_value(route_facts, "cold_load_seconds")
        generation, generation_source = fact_value(route_facts, "generation_seconds")
        tags = tuple(choice.tags)
        present = not tags or all(tag in installed for tag in tags)
        resident = bool(tags) and all(tag in loaded for tag in tags)
        facts[choice.route] = RuntimeRouteFacts(
            choice.route, available=bool(choice.available) and present, installed=present,
            resident=resident, free_vram_mib=free_vram_mib, required_vram_mib=required_vram,
            cold_load_seconds=cold, generation_seconds=generation, context_tokens=context,
            sources={"context_tokens": context_source, "required_vram_mib": vram_source,
                     "cold_load_seconds": cold_source, "generation_seconds": generation_source,
                     "free_vram_mib": "live gpu_sample", "installed": "live runtime.installed_tags",
                     "resident": "live runtime.loaded_models"})
    return choices, facts, policy


def _smart_route_for_request(model: str, messages: list[dict], body: dict):
    """Return a pure route decision from actual message content and metadata."""
    from li.smart_router import classify_request, select_route

    if model != "farm/auto":
        return None
    text = "\n".join(str(message.get("content", "")) for message in messages
                     if isinstance(message, dict) and message.get("role") in {"user", "system"})
    metadata = body.get("routing_metadata")
    profile = classify_request(text, metadata)
    choices, facts, policy = _smart_router_inputs()
    return select_route(profile, choices, facts, policy, requested_route=model)


def _checked_route_result(result):
    """Convert only explicit recipe telemetry/verdict failures into route failures.

    Interactive gateway tasks intentionally use no deterministic benchmark grader;
    that no-op is retained.  The two fields below are emitted by real recipe
    results and are sufficient to reject a completed-but-known-bad attempt.
    """
    for stat in getattr(result, "stats", ()) or ():
        invalid = stat.get("invalid_tool_calls", 0) if isinstance(stat, dict) else getattr(stat, "invalid_tool_calls", 0)
        if isinstance(invalid, int) and not isinstance(invalid, bool) and invalid > 0:
            raise RouteFailure("invalid_tool")
    notes = getattr(result, "notes", None)
    tdr = notes.get("tdr") if isinstance(notes, dict) else None
    if isinstance(tdr, dict) and tdr.get("green") is False:
        raise RouteFailure("failed_verification")
    return result


def _route_failure_from_exception(exc: BaseException, *, auto_request: bool = False) -> RouteFailure | None:
    """Translate only the client's typed known-unavailable condition."""
    from farm.client import OllamaUnavailableError

    if isinstance(exc, OllamaUnavailableError) and exc.status in {None, 404}:
        return RouteFailure("unavailable")
    if auto_request and isinstance(exc, VRAMError):
        return RouteFailure("capacity")
    return None


def _sse_route_change_frames(events: list[dict]):
    """Encode already-observed route transitions before buffered content frames."""
    for event in events:
        yield "event: route_change\n"
        yield f"data: {json.dumps(event)}\n\n"


def _sse_farm_metadata_frame(payload: dict) -> str:
    """One content-free, bounded recipe provenance envelope for native SSE clients."""
    usage = payload.get("usage") if isinstance(payload, dict) else {}
    farm = payload.get("farm") if isinstance(payload, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    farm = farm if isinstance(farm, dict) else {}
    envelope = {
        "usage": {key: usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                  if isinstance(usage.get(key), int) and not isinstance(usage.get(key), bool)},
        "farm": {key: farm.get(key) for key in ("route", "retrieval_sources", "checkpoint", "touched", "tdr", "conversation_id", "diff", "project", "retrieval")},
    }
    return "event: farm_metadata\n" + f"data: {json.dumps(envelope, default=str)}\n\n"


def _stream_project_metadata(root: Path, conversation_id: str | None, retrieval_sources: list[dict]) -> dict:
    """Expose only registered friendly identity, never a workspace path."""
    result = {"project": "NOT_CHECKED", "retrieval": {"status": "CONFIRMED" if retrieval_sources else "NOT_CHECKED", "source_count": min(len(retrieval_sources), 64)}, "conversation_id": None}
    try:
        from li.projects import canonical_project_root
        candidate = Path(canonical_project_root(root))
        store = _project_store()
        try:
            project = None
            for item in store.list():
                try:
                    registered_root = Path(canonical_project_root(item.root))
                    if candidate == registered_root or candidate.is_relative_to(registered_root):
                        project = item
                        break
                except (OSError, RuntimeError, ValueError, TypeError):
                    continue
        finally: store.close()
        label = _safe_friendly_label(getattr(project, "name", None)) if project is not None else None
        if project is not None and isinstance(project.id, str) and re.fullmatch(r"[0-9a-f]{32}", project.id) and label is not None:
            result["project"] = {"id": project.id, "name": label}
            if isinstance(conversation_id, str) and re.fullmatch(r"[0-9a-f-]{8,64}", conversation_id):
                conversations = _conversation_store()
                try:
                    if conversations.project_id(conversation_id) == project.id:
                        result["conversation_id"] = conversation_id
                except KeyError:
                    pass
                finally: conversations.close()
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    return result


async def _execute_auto_with_fallback(decision, choices, facts, policy, execute, emit):
    """The sole retry boundary shared by buffered, non-stream and stream recipes."""
    from li.smart_router import fallback_for

    current = decision
    next_by_kind = {}

    def choose_next(kind: str) -> str | None:
        next_decision = fallback_for(current, {"kind": kind}, choices, facts, policy)
        if next_decision is not None:
            next_by_kind[kind] = next_decision
            return next_decision.selected_route
        return None

    def route_event(kind: str, data: dict) -> None:
        nonlocal current
        if kind == "route_change":
            current = next_by_kind[data["failure_kind"]]
            emit(kind, {**data, "route": current.public_metadata()})
        else:
            emit(kind, data)

    result = await run_with_one_auto_fallback(
        requested_model=decision.requested_route, initial_route=str(decision.selected_route),
        fallback_for_failure=choose_next, execute=execute, emit=route_event)
    return result.value, current


def _auto_arm(domain: str | None = None, task: str | None = None) -> tuple[str, str]:
    """Resolve `farm/auto`. Returns (arm, reason) -- the reason is audited.

    Order: a named task matching an exception, then the fitted default, then the
    older per-domain policy as a fallback.

    What each path is actually worth (SPEC 144, leave-one-task-out):

    * The exception path fires only when the caller names a task the tournament
      already measured. That is a **lookup of a measured result**, not a
      prediction, and it is legitimate on exactly those tasks. It cannot help on
      new work: exceptions are keyed on task id, so an unseen task never matches
      one. Measured lift on held-out tasks: **+0**.
    * The default path is what an interactive request actually gets, since such a
      request rarely knows its task id. Under LOTO it solves 17/30 -- **the same
      as every routed alternative tested**, including the per-domain rule.

    So `farm/auto` is not an apology for a missing router; on this data it is the
    measured-best available policy, and the honest claim is that routing has not
    been shown to beat it. The previous docstring claimed the default "handles 8
    of 12 measured tasks unaided, and routing exists for the two it cannot" --
    stale counts, and a claim of routing value that cross-validation does not
    support.
    """
    dpe = _dpe_policy()
    if dpe:
        if task:
            for exc in dpe.get("exceptions", []):
                if exc.get("task") == task and exc.get("route_to"):
                    return exc["route_to"], "dpe_exception_known_task"
        if dpe.get("default_arm"):
            return str(dpe["default_arm"]), "dpe_default"

    pol = _policy()
    if not pol:
        raise HTTPException(
            503, "farm/auto needs a fitted routing policy: run "
                 "`python3 -m farm.routing_policy` first. Refusing to serve a "
                 "hardcoded arm under the name of a fitted one.")
    if domain:
        for rule in pol.get("rules", []):
            if rule.get("domain") == domain and rule.get("arm"):
                return rule["arm"], "per_domain_rule_fallback"
    arm = pol.get("default_arm")
    if not arm:
        raise HTTPException(503, "fitted policy has no default arm — no arm solved anything")
    return arm, "legacy_policy_default"


def _runner_live() -> int | None:
    """The pid of a live bench runner, or None.

    SPEC 517. A `farm/auto` request while a tournament is running can evict the
    tournament's model. `scripts/gateway_checkpoint.sh` has always refused to
    make one for that reason -- but the refusal lives in a SCRIPT, and a raw
    `curl` never sees it. On 2026-08-30 two hand-made requests cost **sixteen
    arm-2 cells** to `VRAMError: recipe needs 11740 MiB`, nine seconds apart,
    and nothing in the response said why.

    The gateway does not refuse: the operator's editor is a legitimate caller
    and blocking it during a 20-hour run would be the wrong trade. It ANNOUNCES
    -- in the log and in the response envelope -- so the next occurrence is
    attributable instead of mysterious.

    Matches the interpreter invocation, never a bare substring that would match
    the searcher itself (SPEC 91, and SPEC 514 for the count that read 5 for 1).
    """
    try:
        out = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:                                              # noqa: BLE001
        return None
    for line in out.splitlines():
        if (re.search(r"python3? (?:-m farm\.bench\.runner|scripts/run_current_model_tournament\.py)", line)
                and " -eo " not in line):
            try:
                return int(line.split(None, 1)[0])
            except ValueError:
                return None
    return None


def _resolve(model: str) -> tuple[str, dict]:
    """model name -> (arm id, options).  Unknown names fail loudly rather than
    silently falling back, so a typo in the IDE config does not quietly change
    which architecture is being measured."""
    alias = {
        # Point at the REAL control arms: the number the tournament produces for
        # base-3b/base-7b then describes exactly what PyCharm runs, rather than
        # describing some other object that happens to share a name.
        "farm/fast": "base-3b", "farm/coder": "base-7b",
        "farm/tools": "base-xlam",
        "farm/big": "arm01", "farm/hierarchy": "arm08",
        "farm/builder-critic": "arm10", "farm/planner-executor": "arm11",
        "farm/panel": "arm09", "farm/swarm": "arm13", "farm/tdr": "arm25",
        "farm/cloud": "arm24",
    }
    if model.startswith("farm/operating:"):
        from li.operating_registry import load_operating_profile
        try:
            profile = load_operating_profile(model.removeprefix("farm/operating:"))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(503, "operating profile evidence is unavailable or invalid") from exc
        arm, options = _resolve(profile.base_route)
        return arm, {**options, "operating_profile_id": profile.id,
                     "routed_by": "measured_operating_profile"}
    if model.startswith("farm/arm:"):
        return model.split(":", 1)[1], {}
    if model == "farm/current:qwen38-q2-16k":
        from li.operator_catalog import manual_qwen_config
        manual_config = manual_qwen_config(config.RESULTS_DIR, "qwen38-q2-16k")
        return "current::qwen38-q2-16k", {
            "routed_by": "sealed_manual_quality_alternative",
            "current_config_path": str(manual_config),
            "manual_current_configuration": True,
        }
    if model == "farm/experimental:qwen35_2x9b":
        return "crew-qwen35-2x9b", {"routed_by": "manual_experimental_qwen35_2x9b"}
    if model == "farm/experimental:business_crew":
        return "crew-business", {"routed_by": "manual_experimental_business_crew"}
    if model == "farm/experimental:qwen35_9b_q5":
        return "crew-qwen35-9b-q5", {"routed_by": "manual_experimental_qwen35_9b_q5"}
    if model == "farm/experimental:qwen35_9b_q4":
        return "crew-qwen35-9b-q4", {"routed_by": "manual_experimental_qwen35_9b_q4"}
    if model == "farm/experimental:coder14_4b":
        return "crew-coder-14b", {"routed_by": "manual_experimental_coder14_4b"}
    if model == "farm/experimental:qwen3_14b_q5":
        return "crew-qwen3-14b", {"routed_by": "manual_experimental_qwen3_14b_q5"}
    if model == "farm/experimental:qwen35_dual9b":
        return "crew-qwen35-dual9b", {"routed_by": "manual_experimental_qwen35_dual9b"}
    if model.startswith("farm/current:"):
        profile_id = model.removeprefix("farm/current:")
        from farm.bench.current_tournament import CURRENT_CONFIG_ENV
        from li.model_sets import sealed_current_config
        sealed_config = sealed_current_config(config.RESULTS_DIR, profile_id)
        if sealed_config is not None:
            os.environ[CURRENT_CONFIG_ENV] = str(sealed_config)
            return "current::" + profile_id, {"routed_by": "sealed_postfinal_selection"}
        from server.current_profiles import admitted_profiles, current_config_path
        if profile_id not in admitted_profiles(config.RESULTS_DIR):
            raise HTTPException(
                503, "current profile is measured but not admitted by a validated final selection")
        current_config = current_config_path(config.RESULTS_DIR)
        if current_config is None:
            raise HTTPException(503, "current profile configuration is missing or manifest-mismatched")
        os.environ[CURRENT_CONFIG_ENV] = str(current_config)
        return "current::" + profile_id, {"routed_by": "current_final_selection"}
    if model.startswith("ollama:"):
        tag = model.removeprefix("ollama:")
        from server.ollama_catalog import model_by_id
        info = model_by_id(tag)
        if info is None:
            raise HTTPException(404, "direct Ollama model is not installed")
        return "direct::" + tag, {"routed_by": "direct_ollama", "vision": bool(info.get("vision"))}

    if model == "farm/auto":
        # The FITTED policy (SPEC 7), not a hardcoded arm.  Domain is unknown for
        # an interactive request, so `farm/auto` serves the policy's global
        # default -- the arm that won the most tasks outright.  A caller who knows
        # the domain can pass it and get the domain rule instead.
        # `routed_by` used to be a CONSTANT string asserting the exception path
        # was involved, regardless of which branch actually fired. The audit log
        # therefore recorded the same provenance for every request. It now
        # carries the branch `_auto_arm` really took (SPEC 146).
        _arm, _why = _auto_arm()
        return _arm, {"routed_by": _why}
    if model == "farm/cloud":
        # SPEC 427: refuse, rather than serve `arm24` under a frontier name.
        raise HTTPException(
            503, "farm/cloud is descoped: cloud escalation is off because the "
                 "operator uses subscription auth (§97). It resolved to the "
                 "local arm `arm24` and answered as though it had escalated. "
                 "Use farm/auto, or re-enable the cloud ladder first.")
    if model in alias:
        return alias[model], {}
    raise HTTPException(404, f"unknown model {model!r}; see GET /v1/models")


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    chat_only = body.get("chat_only", False)
    if not isinstance(chat_only, bool):
        raise HTTPException(422, "chat_only must be a boolean")
    reviewed_read_only = _reviewed_read_only(body)
    defer_recipe_journal = isinstance(request, _GenerationRequest)
    model = body.get("model", "farm/auto")
    messages = body.get("messages", [])
    stream = bool(body.get("stream"))
    req_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"

    route_decision = _smart_route_for_request(model, messages, body)
    if route_decision is not None and route_decision.selected_route is None:
        raise HTTPException(503, {"error": "no qualified Auto route", "route": route_decision.public_metadata()})
    resolved_model = route_decision.selected_route if route_decision is not None else model
    arm_id, _opts = _resolve(resolved_model)
    _reviewed_read_only(body, arm_id)
    if chat_only and stream and not getattr(request, "owned_job", False):
        # The same strongly owned runner powers terminal SSE and desktop jobs.
        # Returning this response never waits for the model to finish.
        started = await create_generation(_GenerationRequest({**body, "stream": False}))
        job_id = json.loads(started.body)["id"]
        async def _live_chat_sse():
            cursor = 0
            try:
                while True:
                    for event in GENERATIONS.replay(job_id, cursor):
                        if event["seq"] <= cursor:
                            continue
                        cursor = event["seq"]
                        kind, data = event["type"], event["data"]
                        if kind == "delta":
                            yield openai_delta(req_id, model, int(time.time()), data.get("content", ""))
                        elif kind == "done":
                            if data.get("state") == "completed":
                                yield openai_delta(req_id, model, int(time.time()), None, finish_reason="stop")
                                yield "data: [DONE]\n\n"
                            return
                        else:
                            yield f"event: {kind}\ndata: {json.dumps(data)}\n\n"
                    await asyncio.sleep(.02)
            finally:
                if GENERATIONS.state(job_id) not in {"completed", "failed", "cancelled"}:
                    # Starlette disconnects inside an already-cancelled scope.
                    # Protect owned runtime cleanup until the upstream closes.
                    import anyio
                    with anyio.CancelScope(shield=True):
                        await GENERATIONS.cancel(job_id)
        return StreamingResponse(_live_chat_sse(), media_type="text/event-stream",
                                 headers={"X-Generation-ID": job_id, "Cache-Control": "no-cache"})
    if route_decision is not None:
        _opts = {**_opts, "routed_by": route_decision.reason,
                 "smart_route": route_decision.public_metadata()}
    attachment_ids = _validated_attachment_ids(body, arm_id)
    _live_pid = _runner_live()
    if (resolved_model.startswith(("farm/current:", "farm/operating:")) or arm_id.startswith("direct::")) and _live_pid is not None:
        raise HTTPException(409, "current profile and direct model requests are disabled while a tournament holds the GPU")
    if _live_pid is not None:
        log.warning("serving %s while bench runner pid %s holds the card -- this "
                    "request may evict the tournament's model (SPEC 517)",
                    model, _live_pid)
    from server.runtime_lease import owns_runtime_lease
    if (resolved_model.startswith("farm/operating:") and not stream
            and not owns_runtime_lease(RUNTIME_STATE_PATH)):
        return await _collect_operating_generation(body, request)
    root = _workspace_root(body)
    _audit(event="request", req_id=req_id, model=model, arm=arm_id,
           route=(_opts or {}).get("smart_route"), workspace=str(root), n_messages=len(messages), stream=stream,
           reviewed_read_only=reviewed_read_only)

    # Direct single-model mode is intentionally separate from recipes. It has
    # no workspace tools or sandbox writes, and is the only gateway path that
    # accepts a pasted image. Recipe orchestration remains text-only until it
    # has a tested image-routing contract of its own.
    if arm_id.startswith("direct::"):
        from farm.client import LocalClient
        from server.direct_chat import normalize_messages
        attachment_store = None
        attachment_reservation = None
        attachment_images: list[str] = []
        attachment_contexts: list[dict[str, str]] = []
        stream_handed_off = False
        conversation_store = None
        if attachment_ids:
            conversation_for_attachments = body.get("conversation_id")
            if not isinstance(conversation_for_attachments, str) or not conversation_for_attachments.strip():
                raise HTTPException(422, "durable attachments require a conversation_id")
            attachment_store = _attachment_store()
            try:
                attachment_reservation, attachment_images, attachment_contexts = attachment_store.reserve_for_turn(
                    conversation_for_attachments, attachment_ids)
            except KeyError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        try:
            direct_context = (body.get("options") or {}).get("num_ctx", 8192)
            if type(direct_context) is not int or not 512 <= direct_context <= 131072:
                raise HTTPException(422, "num_ctx must be an integer between 512 and 131072")
            try:
                direct_messages, has_image = normalize_messages(messages, attachment_images)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if has_image and not bool((_opts or {}).get("vision")):
                raise HTTPException(422, "the selected direct model does not advertise vision input")
            from li.request_context import request_policy
            tag = arm_id.removeprefix("direct::")
            direct_policy = await asyncio.to_thread(request_policy, tag, direct_context)
            (direct_messages, conversation_store, conversation_id,
             conversation_user_content, retrieval_sources) = await _persistent_chat_messages(
                body, direct_messages, attachment_contexts, policy=direct_policy)
            from li.context import leading_system_message
            direct_messages = leading_system_message(direct_messages)
            tag = arm_id.removeprefix("direct::")
            if stream:
                job_id = GENERATIONS.start({"model": model, "arm": arm_id,
                                            "conversation_id": conversation_id})
                stream_started = False

                def abandon_unstarted():
                    nonlocal stream_started
                    if stream_started:
                        return
                    stream_started = True
                    try:
                        if attachment_store is not None and attachment_reservation is not None:
                            attachment_store.release_reservation(attachment_reservation)
                    finally:
                        _close_conversation_store(conversation_store)

                async def _sse():
                    nonlocal stream_started
                    stream_started = True
                    generation = _direct_generation_deltas(
                        job_id, model=model, tag=tag, direct_messages=direct_messages,
                        conversation_store=conversation_store, conversation_id=conversation_id,
                        conversation_user_content=conversation_user_content,
                        retrieval_sources=retrieval_sources, attachment_store=attachment_store,
                        attachment_ids=attachment_ids, attachment_reservation=attachment_reservation, num_ctx=direct_context)
                    try:
                        async for event_type, payload in generation:
                            if event_type == "delta":
                                yield openai_delta(req_id, model, int(time.time()), payload)
                            elif event_type == "done":
                                yield openai_delta(req_id, model, int(time.time()), None, finish_reason="stop")
                                yield "data: [DONE]\n\n"
                            else:
                                # Chat Completions data frames have a strict
                                # schema. Keep failures out of data frames;
                                # generation-job events retain error/done state.
                                yield ": generation failed\n\n"
                    finally:
                        try:
                            await _close_async_iterator(generation)
                        finally:
                            if GENERATIONS.state(job_id) not in {"completed", "cancelled", "failed"}:
                                GENERATIONS.cancelled(job_id)

                stream_handed_off = True
                response = StreamingResponse(_sse(), media_type="text/event-stream",
                                             headers={"X-Generation-ID": job_id})
                response._abandon_unstarted = abandon_unstarted
                return response
            t0 = time.time()
            policy = direct_policy
            input_used = await asyncio.to_thread(lambda: sum(
                policy.count(str(message.get("content", ""))) + 32 for message in direct_messages))
            if input_used > policy.budget.input_limit:
                raise HTTPException(422, "direct conversation context budget exceeded; shorten input or select a validated larger context")
            try:
                reply, direct_stats = await LocalClient(tag, num_ctx=direct_context, keep_alive="30m").chat(
                    direct_messages, max_tokens=policy.budget.output_tokens, think=False)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(503, f"direct model {tag} failed: {exc}") from exc
            stats_dict = direct_stats.as_dict() if hasattr(direct_stats, "as_dict") else dict(direct_stats)
            answer = str(reply.get("content") or "") if isinstance(reply, dict) else str(reply)
            in_tok = int(stats_dict.get("input_tokens") or 0)
            out_tok = int(stats_dict.get("output_tokens") or 0)
            with METRICS.open("a") as f:
                f.write(json.dumps({
                    "ts": time.time(), "req_id": req_id, "arm": arm_id, "model": model,
                    "wall_s": round(time.time() - t0, 2), "telemetry": {}, "stats": [stats_dict],
                    "models": [tag], "residency": "single", "touched": [], "checkpoint": None,
                    "route": (_opts or {}).get("smart_route"),
                }, default=str) + "\n")
            response_payload = {
                "id": req_id, "object": "chat.completion", "created": int(t0), "model": model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": in_tok, "completion_tokens": out_tok,
                          "total_tokens": in_tok + out_tok},
                "farm": {"arm": arm_id, "models": [tag], "routed_by": (_opts or {}).get("routed_by"),
                         "served_during_run": None, "residency": "single", "checkpoint": None,
                         "touched": [], "invocations": 1, "tdr": None,
                         "vision_input": bool((_opts or {}).get("vision")),
                         "route": (_opts or {}).get("smart_route"),
                         "conversation_id": conversation_id,
                         "retrieval_sources": retrieval_sources},
            }
            if conversation_store is not None:
                from li.cli import record_turn
                try:
                    if attachment_store is not None:
                        attachment_store.finalize_turn(conversation_id, attachment_ids, attachment_reservation,
                                                       conversation_user_content, answer, tag)
                    else:
                        record_turn(conversation_store, conversation_id, conversation_user_content, answer, tag)
                except Exception as exc:  # returning an unjournaled persistent turn would corrupt continuity
                    raise HTTPException(503, f"conversation journal failed: {type(exc).__name__}") from exc
            return JSONResponse(response_payload)
        finally:
            if (not stream_handed_off and attachment_store is not None
                    and attachment_reservation is not None):
                try:
                    attachment_store.release_reservation(attachment_reservation)
                except Exception:  # cleanup must not replace the original request failure
                    log.exception("attachment reservation cleanup failed")
            if not stream_handed_off:
                _close_conversation_store(conversation_store)

    # Arm ids reach here in two spellings: the fitted policy emits SPEC row
    # numbers ("25") and the alias table above uses "arm25". `ARMS` is keyed by
    # the BARE id, so `"arm25" in ARMS` is False -- which looks like seven broken
    # aliases until you check the resolver the gateway actually calls.
    # `resolve_recipe` normalises both spellings, so both dispatch correctly.
    # Recorded because the wrong test (membership in ARMS) and the right one
    # (resolve_recipe) disagree, and only the second one is what runs.
    try:
        from farm.bench.runner import resolve_recipe as _resolve_arm
        _recipe_obj = _resolve_recipe_for_request(arm_id, _opts)
    except Exception as exc:
        raise HTTPException(503, f"arm {arm_id} could not be resolved: {exc}")

    # A TDR arm appends its test verdict to the ANSWER STRING. That is inert in
    # the tournament (graders read the sandbox) and wrong here: a user who asked
    # "reply with exactly: pong" got back
    #   pong\n\n[TDR] TESTS STILL FAILING: 0 failed / 107 errors after 3 rounds
    # -- a report about an unrelated workspace stapled to their answer. The same
    # verdict is returned as structured data in the `farm` block instead.
    if hasattr(_recipe_obj, "append_verdict"):
        _recipe_obj.append_verdict = False

    if reviewed_read_only:
        conversation_store, conversation_id, conversation_user_content, retrieval_sources = None, None, None, []
    else:
        assembly_options = {}
        if chat_only:
            from li.request_context import recipe_request_policy
            current_query = next((str(message.get("content", "")) for message in reversed(messages)
                                  if message.get("role") == "user"), "")
            try:
                assembly_options["policy"] = await asyncio.to_thread(recipe_request_policy, _recipe_obj, current_query)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        (messages, conversation_store, conversation_id,
         conversation_user_content, retrieval_sources) = await _persistent_chat_messages(body, messages, **assembly_options)

    from farm.sandbox import Sandbox
    if reviewed_read_only or chat_only:
        sb = Sandbox(root, AUDIT.parent / "tool_audit.jsonl", allow_write=False, allow_shell=False)
        ckpt = None
        _audit(event="conversation" if chat_only else "reviewed_read_only", req_id=req_id,
               workspace=str(root), reviewed_read_only=reviewed_read_only, chat_only=chat_only,
               checkpoint=None, touched=[])
    else:
        sb = Sandbox(root, AUDIT.parent / "tool_audit.jsonl")
        # Git checkpoint BEFORE anything can write.  Not optional: an agent farm
        # that edits a live PyCharm project without a restore point is a liability.
        ckpt = await asyncio.to_thread(sb.checkpoint, f"gateway/{req_id}")
        _audit(event="checkpoint", req_id=req_id, ckpt=ckpt, workspace=str(root))

    task_text = "\n\n".join(
        f"{m.get('role', 'user').upper()}: {m.get('content', '')}" for m in messages
        if m.get("role") in {"user", "assistant", "system"}
    )

    visible_answer_started = False

    async def _run(recipe) -> dict:
        if chat_only:
            from server.conversation_recipe import run_conversation
            sink = getattr(request, "emit", None)
            def tracked_emit(kind, data):
                nonlocal visible_answer_started
                if kind == "delta" and data.get("content"):
                    visible_answer_started = True
                sink(kind, data)
            run = run_conversation(recipe, messages, emit=tracked_emit, session_id=conversation_id or req_id) if sink is not None else run_conversation(recipe, messages, session_id=conversation_id or req_id)
            return await asyncio.wait_for(run, timeout=300)
        from farm.bench.tasks import Task  # lightweight shim task
        task = Task(id=req_id, domain="interactive", prompt=task_text,
                    workspace=str(root), grade=lambda sb, a: None)
        return await recipe.run(task, sb)

    async def _run_waiting_for_vram(deadline_s: float, recipe) -> dict:
        """Retry admission until the card frees up, then run.

        The tournament holds the GPU for hours, so on this box an admission
        refusal is usually *transient* -- a cell finishes, `settle_gpu` evicts,
        and several GiB come back within a minute. Refusing instantly makes the
        IDE unusable during a run; waiting a bounded time makes it merely slow,
        which is the better failure for a human who is present.

        Bounded, not indefinite: past the deadline the honest answer is that the
        card is busy, with the numbers to act on. An unbounded wait would turn a
        clear 503 into a hung editor.
        """
        started = time.time()
        attempt = 0
        while True:
            attempt += 1
            try:
                return await _run(recipe)
            except VRAMError:
                if time.time() - started > deadline_s:
                    raise
                from farm.telemetry import free_vram_mib
                _audit(event="vram_wait", req_id=req_id, attempt=attempt,
                       free_mib=free_vram_mib(), waited_s=round(time.time() - started, 1))
                await asyncio.sleep(10)

    t0 = time.time()
    vram_wait = float(body.get("vram_wait_s", 90))
    active_route_metadata = (_opts or {}).get("smart_route")
    route_change_events: list[dict] = []

    def _record_route_failure(exc: BaseException) -> None:
        nonlocal active_route_metadata
        if active_route_metadata is None:
            return
        history = getattr(exc, "route_attempt_history", ())
        if history:
            active_route_metadata = {**active_route_metadata,
                                     "attempt_history": [list(item) for item in history]}
        try:
            setattr(exc, "route_metadata", active_route_metadata)
        except Exception:
            pass
        _audit(event="error", req_id=req_id, arm=arm_id, route=active_route_metadata,
               error_type=type(exc).__name__, error=str(exc))
        with METRICS.open("a") as f:
            f.write(json.dumps({"ts": time.time(), "req_id": req_id, "arm": arm_id,
                                 "model": model, "wall_s": round(time.time() - t0, 2),
                                 "route": active_route_metadata, "error": type(exc).__name__}, default=str) + "\n")

    def _route_event(kind: str, data: dict) -> None:
        nonlocal active_route_metadata
        active_route_metadata = data.get("route", active_route_metadata)
        if kind == "route_change":
            route_change_events.append(data)
        _audit(event=kind, req_id=req_id, arm=arm_id, route=data.get("route"), **{
            key: value for key, value in data.items() if key != "route"})
        if kind == "route_change":
            with METRICS.open("a") as f:
                f.write(json.dumps({"ts": time.time(), "req_id": req_id, "arm": arm_id,
                                    "model": model, "event": "route_change", "route": data.get("route"),
                                    "from": data.get("from"), "to": data.get("to"),
                                    "failure_kind": data.get("failure_kind")}, default=str) + "\n")
        generation_id = body.get("_generation_id")
        if isinstance(generation_id, str):
            GENERATIONS.emit(generation_id, kind, data)

    async def _execute_route(route: str) -> dict:
        nonlocal arm_id, _opts, _recipe_obj
        if route != resolved_model:
            arm_id, route_opts = _resolve(route)
            if reviewed_read_only and arm_id.startswith("direct::"):
                raise HTTPException(503, "reviewed read-only Auto fallback is not a farm recipe route")
            if route_opts.get("manual_current_configuration"):
                raise RuntimeError("Auto fallback resolved a manual route")
            try:
                _recipe_obj = _resolve_arm(arm_id)
            except Exception as exc:
                raise RuntimeError(f"fallback arm {arm_id} could not be resolved: {exc}") from exc
            if hasattr(_recipe_obj, "append_verdict"):
                _recipe_obj.append_verdict = False
            _opts = route_opts
        try:
            result = await asyncio.wait_for(_run_waiting_for_vram(vram_wait, _recipe_obj),
                                            timeout=body.get("timeout", 900))
        except Exception as exc:
            if visible_answer_started:
                raise RuntimeError(f"{type(exc).__name__}: {str(exc)[:300]}; partial answer retained, retry explicitly") from exc
            route_failure = _route_failure_from_exception(exc, auto_request=route_decision is not None)
            if route_failure is not None:
                raise route_failure from exc
            raise
        return _checked_route_result(result) if route_decision is not None else result

    try:
        if route_decision is None:
            result = await _execute_route(resolved_model)
        else:
            choices, facts, policy = _smart_router_inputs()
            result, final_decision = await _execute_auto_with_fallback(
                route_decision, choices, facts, policy, _execute_route, _route_event)
            route_decision = final_decision
            _opts = {**_opts, "routed_by": route_decision.reason,
                     "smart_route": route_decision.public_metadata()}
    except asyncio.TimeoutError as exc:
        _record_route_failure(exc)
        _audit(event="timeout", req_id=req_id, arm=arm_id, ckpt=ckpt, route=active_route_metadata)
        raise HTTPException(504, {"error": f"arm {arm_id} exceeded its deadline; workspace restore point is {ckpt}",
                                 "route": active_route_metadata}) from exc
    except VRAMError as exc:
        _record_route_failure(exc)
        # A busy card is the NORMAL state on this box -- the tournament holds it
        # for hours at a time -- so an admission refusal is not an error to raise
        # at an IDE, it is a condition to report. A stack trace tells a PyCharm
        # user nothing they can act on; the free/needed numbers and the name of
        # the reclaim script tell them exactly what to do.
        from farm.telemetry import gpu_sample
        used, free, _u = gpu_sample()
        _audit(event="vram_refused", req_id=req_id, arm=arm_id, free_mib=free, route=active_route_metadata)
        raise HTTPException(
            503,
            {"error": f"arm {arm_id} needs more VRAM than is free right now "
            f"({free} MiB free of {config.GPU_TOTAL_MIB}). The tournament or another "
            f"job is holding the card. Options: wait, run "
            f"scripts/reclaim_vram.ps1, or pick a lighter model "
            f"(farm/fast). Detail: {exc}", "route": active_route_metadata})
    except Exception as exc:
        _record_route_failure(exc)
        raise

    answer = getattr(result, "answer", str(result))
    if reviewed_read_only and sb.touched:
        _audit(event="reviewed_read_only_refused", req_id=req_id, reviewed_read_only=True,
               checkpoint=None, touched=sorted(sb.touched))
        raise HTTPException(503, "reviewed read-only recipe reported touched files")
    if reviewed_read_only:
        _audit(event="reviewed_read_only_complete", req_id=req_id, reviewed_read_only=True,
               checkpoint=None, touched=[])
    stats = [s.as_dict() if hasattr(s, "as_dict") else s for s in getattr(result, "stats", [])]
    with METRICS.open("a") as f:
        f.write(json.dumps({
            "ts": time.time(), "req_id": req_id, "arm": arm_id, "model": model,
            "wall_s": round(time.time() - t0, 2),
            "telemetry": getattr(result, "telemetry", {}),
            "stats": stats, "models": getattr(result, "models", []),
            "residency": getattr(result, "residency", None),
            "touched": sorted(sb.touched), "checkpoint": ckpt,
            "reviewed_read_only": reviewed_read_only,
            "route": (_opts or {}).get("smart_route"),
        }, default=str) + "\n")

    in_tok = sum(s.get("input_tokens") or 0 for s in stats)
    out_tok = sum(s.get("output_tokens") or 0 for s in stats)
    payload = {
        "id": req_id, "object": "chat.completion", "created": int(t0), "model": model,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": answer}}],
        "usage": {"prompt_tokens": in_tok, "completion_tokens": out_tok,
                  "total_tokens": in_tok + out_tok},
        "farm": {"arm": arm_id, "models": getattr(result, "models", []),
                 # SPEC 515: WHY this arm, not only WHICH. `_resolve` has always
                 # returned `routed_by` -- the default, a per-domain exception,
                 # an explicit arm -- and the envelope dropped it, so a caller
                 # served `farm/auto` could see the choice and never the reason.
                 # §489 recorded this and it was struck off the queue as "already
                 # done" on the strength of a grep finding the string in the
                 # ROUTER. The string was there; the field was not in the
                 # response. Measured against a live request this time.
                 "routed_by": (_opts or {}).get("routed_by"),
                 "route": (_opts or {}).get("smart_route"),
                 # SPEC 517: say when this request shared the card with a run.
                 "served_during_run": _live_pid,
                 "residency": getattr(result, "residency", None),
                 "checkpoint": ckpt, "touched": sorted(sb.touched),
                 "diff": None,
                 "reviewed_read_only": reviewed_read_only,
                 "execution_mode": "conversation" if chat_only else "engineering",
                 "conversation_id": conversation_id,
                 "retrieval_sources": retrieval_sources,
                 "invocations": len(stats),
                 "rolling_context_file": (getattr(result, "notes", None) or {}).get("rolling_context_file"),
                 "latest_rolling_context_file": (getattr(result, "notes", None) or {}).get("latest_rolling_work_file"),
                 "compacted_stages": (getattr(result, "notes", None) or {}).get("compacted_stages") or [],
                 # The test verdict the answer string no longer carries. Present
                 # only for TDR arms, and null rather than absent so a client can
                 # tell "no tests were run" from "this arm does not run tests".
                 "tdr": ((getattr(result, "notes", None) or {}).get("tdr") or {}
                         ).get("verdict")},
    }
    terminal_metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    payload["farm"].update(_stream_project_metadata(root, terminal_metadata.get("terminal_conversation_id"), retrieval_sources))

    # Keep metrics preparation and its durable write ahead of the conversation
    # transaction.  A failed job must not expose a completed raw turn.
    if conversation_store is not None and not defer_recipe_journal:
        from li.cli import record_turn
        try:
            record_turn(conversation_store, conversation_id, conversation_user_content, answer, model)
        except Exception as exc:
            raise HTTPException(503, f"conversation journal failed: {type(exc).__name__}") from exc
        finally:
            _close_conversation_store(conversation_store)
            conversation_store = None

    if not stream:
        response = JSONResponse(payload)
        if defer_recipe_journal and conversation_store is not None:
            # The generation runner completes its pre-journal work (including
            # response parsing and job-event preparation) before invoking this
            # callback immediately before GENERATIONS.complete().
            response._generation_journal = (conversation_store, conversation_id,
                                            conversation_user_content, answer, model)
            conversation_store = None
        return response

    async def _sse():
        # Non-incremental: the recipe has already finished.  Real token streaming
        # from a multi-agent arm is meaningless anyway -- which agent's tokens?
        for frame in _sse_route_change_frames(route_change_events):
            yield frame
        if (_opts or {}).get("smart_route") is not None:
            yield "event: route\n"
            yield f"data: {json.dumps((_opts or {})['smart_route'])}\n\n"
        yield _sse_farm_metadata_frame(payload)
        yield ": buffered recipe completion\n\n"
        chunk = {"id": req_id, "object": "chat.completion.chunk", "created": int(t0),
                 "model": model,
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": answer},
                              "finish_reason": None}]}
        yield f"data: {json.dumps(chunk)}\n\n"
        done = dict(chunk)
        done["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop"}]
        yield f"data: {json.dumps(done)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(_sse(), media_type="text/event-stream")


# --------------------------------------------------------------------------
# Farm-native endpoints
# --------------------------------------------------------------------------
@app.get("/farm/metrics")
async def metrics(limit: int = 100) -> dict:
    """Production CAR and cost-saved come from here, not from the tournament."""
    if not METRICS.exists():
        return {"rows": [], "summary": {}}
    rows = [json.loads(l) for l in METRICS.read_text().splitlines()[-limit:] if l.strip()]
    local = sum(1 for r in rows if not r.get("escalated"))
    return {
        "rows": rows,
        "summary": {
            "n": len(rows),
            "cloud_avoidance_rate": round(local / len(rows), 3) if rows else None,
            "mean_wall_s": round(sum(r["wall_s"] for r in rows) / len(rows), 2) if rows else None,
            "total_output_tokens": sum(
                sum(s.get("output_tokens") or 0 for s in r.get("stats", [])) for r in rows),
        },
    }


#: SPEC 427: THE ONE PLACE THE PORT IS WRITTEN.
#: The gateway that has served every measurement in this project runs on 8077 --
#: `li/power.py`, `scripts/gateway_checkpoint.sh` and the status ledger's live
#: probe all say so, and so does the uvicorn process. This module's own
#: `__main__` said 8899, and so did every line of operator-facing setup: eight
#: in PYCHARM_SETUP.md, one in README.md. Follow the README and you bind a
#: SECOND gateway on a port nothing else knows about, while the checkpoint,
#: `li status` and the ledger keep probing the first. The documented path and
#: the measured path had diverged, which is the likeliest reason "PyCharm
#: wired" was never proved: the instructions pointed the IDE at a dead port.
GATEWAY_PORT = int(os.environ.get("FARM_GATEWAY_PORT", "8077"))
GATEWAY_BASE = f"http://127.0.0.1:{GATEWAY_PORT}/v1"


@app.post("/farm/escalate")
async def escalate(request: Request) -> dict:
    """Escalation is always explicit and always recorded -- never implicit."""
    body = await request.json()
    reason = body.get("reason", "unspecified")
    _audit(event="escalation", reason=reason, task=body.get("task", "")[:500])
    from farm.client import CloudClient
    client = CloudClient(body.get("model", "auto"))
    answer, stats = await client.chat(
        [{"role": "user", "content": body.get("task", "")}])
    return {"answer": answer, "stats": stats.as_dict() if hasattr(stats, "as_dict") else stats,
            "reason": reason}


@app.post("/farm/rollback")
async def rollback(request: Request) -> dict:
    """Undo a farm-made change from the IDE side."""
    body = await request.json()
    from farm.sandbox import Sandbox
    sb = Sandbox(_workspace_root(body), AUDIT.parent / "tool_audit.jsonl")
    sb.rollback(body["checkpoint"])
    _audit(event="rollback", ckpt=body["checkpoint"])
    return {"ok": True, "restored": body["checkpoint"]}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=GATEWAY_PORT, log_level="info")
