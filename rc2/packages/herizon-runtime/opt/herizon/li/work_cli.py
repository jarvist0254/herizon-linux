"""Typed, explicit Work task submission and inspection commands."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import stat
from typing import Any


_ROUTES = ("auto", "local", "factory", "qwen", "gemini")


def add_parser(commands) -> argparse.ArgumentParser:
    work = commands.add_parser("work", help="Submit and inspect typed Work tasks")
    actions = work.add_subparsers(dest="work_action", required=True)

    submit = actions.add_parser("submit", help="Validate, persist, and route a task")
    submit.add_argument("--request-key", required=True)
    submit.add_argument("--objective", required=True)
    submit.add_argument("--root", required=True, help="Existing absolute project directory")
    submit.add_argument("--project-id", required=True)
    submit.add_argument("--conversation-id")
    submit.add_argument("--route", choices=_ROUTES, default="auto")
    submit.add_argument("--capability", action="append", default=[])
    submit.add_argument("--artifact", action="append", default=[])
    submit.add_argument(
        "--check-json", action="append", default=[],
        help="Strict JSON object for one independent verification check",
    )

    status = actions.add_parser("status", help="Reopen one task and its evidence")
    status.add_argument("task_id")
    listing = actions.add_parser("list", help="List durable task summaries")
    listing.set_defaults(work_action="list")
    resume = actions.add_parser("resume", help="Resume a nonterminal task")
    resume.add_argument("task_id")
    contribution = actions.add_parser(
        "import", help="Import a bound operator contribution for independent verification"
    )
    contribution.add_argument("task_id")
    contribution.add_argument("--contribution-json", required=True)
    stop = actions.add_parser("cancel", help="Cancel an active task and retain partial evidence")
    stop.add_argument("task_id")
    pause = actions.add_parser("pause", help="Pause an active task after owned work drains")
    pause.add_argument("task_id")
    return work


def _checks(raw_values: list[str]) -> tuple[dict[str, Any], ...]:
    checks = []
    for raw in raw_values:
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError("check must be valid JSON") from error
        if not isinstance(value, dict):
            raise ValueError("check must be a JSON object")
        checks.append(value)
    return tuple(checks)


def _read_contribution(path_value: str) -> tuple[str, dict[str, str]]:
    path = Path(path_value).expanduser()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024:
            raise ValueError("contribution must be a regular JSON file no larger than 64 KiB")
        chunks = []
        remaining = 64 * 1024 + 1
        while remaining:
            block = os.read(fd, min(8192, remaining))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
        raw = b"".join(chunks)
        if len(raw) > 64 * 1024 or len(raw) != info.st_size:
            raise ValueError("contribution changed or exceeded its size limit")
    finally:
        os.close(fd)
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("contribution JSON is invalid") from error
    if not isinstance(payload, dict) or set(payload) != {"handoff_digest", "artifacts"}:
        raise ValueError("contribution must contain only handoff_digest and artifacts")
    digest, artifacts = payload["handoff_digest"], payload["artifacts"]
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("contribution handoff digest is invalid")
    if not isinstance(artifacts, dict) or not all(
        isinstance(name, str) and isinstance(value, str)
        for name, value in artifacts.items()
    ):
        raise ValueError("contribution artifact hashes are invalid")
    return digest, artifacts


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _summary(record: dict) -> dict:
    fields = (
        "id", "request_key", "objective", "root", "project_id",
        "conversation_id", "route_hint", "capabilities", "expected_artifacts",
        "checks", "phase", "request_sha256", "reconcile_required",
    )
    return {key: record[key] for key in fields if key in record}


def _result(store, record: dict, command: str) -> dict:
    attempts = store.attempts(record["id"])
    attempt = attempts[-1] if attempts else None
    handoff = None
    if attempt:
        evidence = attempt.get("evidence") or {}
        handoff_path = evidence.get("handoff_path")
        if isinstance(handoff_path, str):
            path = Path(handoff_path)
            handoff = {
                "path": str(path),
                "sha256": evidence.get("handoff_digest"),
                "provider_invoked": evidence.get("invoked") is True,
                "exists": path.is_file(),
            }
    return {
        "state": "ok",
        "command": command,
        "task": _summary(record),
        "attempt": attempt,
        "attempts": attempts,
        "events": store.events(record["id"]),
        "artifacts": store.artifacts(record["id"]),
        "checks": store.checks(record["id"]),
        "handoff": handoff,
    }


async def _submit(args, store, coordinator) -> dict:
    checks = _checks(args.check_json)
    record = store.create_task(
        request_key=args.request_key,
        objective=args.objective,
        root=args.root,
        project_id=args.project_id,
        conversation_id=args.conversation_id,
        route_hint=args.route,
        capabilities=tuple(args.capability),
        expected_artifacts=tuple(args.artifact),
        checks=checks,
    )
    await coordinator.resume(record["id"])
    record = await coordinator.wait(record["id"])
    return _result(store, record, "submit")


async def _resume(args, store, coordinator) -> dict:
    await coordinator.resume(args.task_id)
    record = await coordinator.wait(args.task_id)
    return _result(store, record, "resume")


async def _import(args, store, coordinator) -> dict:
    digest, artifacts = _read_contribution(args.contribution_json)
    record = await coordinator.import_contribution(
        args.task_id, reported_artifacts=artifacts, handoff_digest=digest
    )
    return _result(store, record, "import")


async def _stop(args, store, coordinator) -> dict:
    method = coordinator.pause if args.work_action == "pause" else coordinator.cancel
    record = await method(args.task_id)
    return _result(store, record, args.work_action)


def run(args: argparse.Namespace, *, state: str | Path | None = None) -> tuple[dict, int]:
    """Execute only the existing WorkStore/TaskCoordinator contracts.

    Provider status is intentionally empty here: the CLI cannot manufacture
    backend availability from a caller-supplied model label or UNKNOWN snapshot.
    Qwen/Gemini remain inert operator handoffs handled by the coordinator.
    """
    selected_state = Path(
        state or os.environ.get("HERIZON_STATE", Path.home() / ".local/state/herizon")
    ).expanduser()
    try:
        from li.task_coordinator import TaskCoordinator
        from li.work_store import WorkStore

        store = WorkStore(selected_state / "work.sqlite3")
        if args.work_action == "list":
            return {
                "state": "ok", "command": "list",
                "tasks": [_summary(record) for record in store.list_tasks()],
            }, 0
        if args.work_action == "status":
            return _result(store, store.get_task(args.task_id), "status"), 0
        coordinator = TaskCoordinator(
            store,
            state_root=selected_state / "work-runtime",
            # The public CLI has no measured autonomous provider snapshot.
            # Keep this frontdoor inert without changing global route semantics.
            providers={
                "local": {"status": "unavailable"},
                "factory": {"status": "unavailable"},
            },
        )
        if args.work_action == "submit":
            result = asyncio.run(_submit(args, store, coordinator))
        elif args.work_action == "resume":
            result = asyncio.run(_resume(args, store, coordinator))
        elif args.work_action == "import":
            result = asyncio.run(_import(args, store, coordinator))
        elif args.work_action in {"pause", "cancel"}:
            result = asyncio.run(_stop(args, store, coordinator))
        else:
            raise ValueError("unsupported Work command")
        return result, 0 if result["task"]["phase"] in {"operator_required", "completed", "partial"} else 2
    except (OSError, ValueError, KeyError) as error:
        return {"state": "refused", "reason": str(error)}, 2


