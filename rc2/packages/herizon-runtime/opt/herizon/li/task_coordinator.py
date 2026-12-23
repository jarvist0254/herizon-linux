"""Durable phase coordinator for explicit authorized tasks only."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from li.interactive_cli_adapter import InteractiveCliAdapter
from li.task_routes import choose_route
from li.task_verifier import TaskVerifier
from li.work_store import WorkStore


_TERMINAL = {"completed", "cancelled", "operator_required"}
_NON_RESUMABLE = _TERMINAL | {"cancel_requested"}
_ZERO_DIGEST = "0" * 64


class TaskCoordinator:
    """Serialize, execute, and independently verify authorized task records."""

    def __init__(
        self,
        store: WorkStore,
        *,
        state_root: str | Path,
        providers: Mapping[str, Any] | Callable[[], Mapping[str, Any]],
        local_adapter=None,
        verifier=None,
        interactive_adapter=None,
        factory_adapter=None,
    ):
        self.store = store
        self.state_root = Path(state_root)
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.providers = providers
        self.local_adapter = local_adapter
        if self.local_adapter is None:
            from li.local_recipe_adapter import LocalRecipeAdapter
            self.local_adapter = LocalRecipeAdapter(
                state_root=self.state_root / "local"
            )
        handoff_root = self.state_root / "handoffs"
        handoff_root.mkdir(parents=True, exist_ok=True)
        self.interactive_adapter = interactive_adapter or InteractiveCliAdapter(
            handoff_root
        )
        self.verifier = verifier or TaskVerifier()
        self.factory_adapter = factory_adapter
        self.runners: dict[str, asyncio.Task] = {}

    def _snapshot(self) -> Mapping[str, Any]:
        value = self.providers() if callable(self.providers) else self.providers
        if not isinstance(value, Mapping):
            raise ValueError("provider snapshot must be a mapping")
        providers = dict(value)
        # Existing custom adapters expose only run(); preserve that protocol.
        # The shipped adapter explicitly reports its unconfigured default.
        if self.local_adapter is None or getattr(self.local_adapter, "available", True) is False:
            local = providers.get("local", {})
            local = dict(local) if isinstance(local, Mapping) else {}
            local["status"] = "unavailable"
            providers["local"] = local
        return providers

    async def resume(self, task_id: str):
        record = self.store.get_task(task_id)
        runner = self.runners.get(task_id)
        if runner is not None and not runner.done():
            return record
        if record["phase"] in _NON_RESUMABLE:
            return record
        self.runners[task_id] = asyncio.create_task(self._run(task_id))
        return self.store.get_task(task_id)

    async def wait(self, task_id: str):
        self.store.get_task(task_id)
        runner = self.runners.get(task_id)
        if runner is not None:
            try:
                await asyncio.shield(runner)
            except asyncio.CancelledError:
                pass
        return self.store.get_task(task_id)

    async def pause(self, task_id: str):
        record = self.store.get_task(task_id)
        if record["phase"] in _TERMINAL:
            return record
        runner = self.runners.get(task_id)
        if runner is None or runner.done():
            self.store.append_event(task_id, "paused", "Task paused by request", {})
            return self.store.get_task(task_id)
        self.store.append_event(
            task_id,
            "cancel_requested",
            "Pause requested; draining owned task execution",
            {"requested_terminal": "paused"},
        )
        if runner is not None and not runner.done():
            await asyncio.shield(runner)
        current = self.store.get_task(task_id)
        if current["phase"] == "cancel_requested":
            self.store.append_event(task_id, "paused", "Task paused by request", {})
        return self.store.get_task(task_id)

    async def import_contribution(
        self,
        task_id: str,
        *,
        reported_artifacts: Mapping[str, str],
        handoff_digest: str | None = None,
    ):
        record = self.store.get_task(task_id)
        if record["phase"] != "operator_required":
            raise ValueError("contribution import requires an operator-required task")
        attempts = self.store.attempts(task_id)
        if not attempts:
            raise ValueError("contribution import requires a prepared handoff")
        decision = choose_route(
            route_hint=record["route_hint"],
            capabilities=record["capabilities"],
            providers=self._snapshot(),
        )
        prepared = [
            attempt
            for attempt in attempts
            if attempt.get("state") == "operator_required"
            and attempt.get("access_mode") == "operator_required"
        ]
        if len(prepared) != 1:
            raise ValueError("prepared handoff authority is missing or ambiguous")
        prepared_attempt = prepared[0]
        if prepared_attempt.get("route") != decision.route:
            raise ValueError("prepared handoff route does not match current route")
        evidence = prepared_attempt.get("evidence")
        if not isinstance(evidence, Mapping):
            raise ValueError("prepared handoff evidence is invalid")
        expected = evidence.get("handoff_digest")
        handoff_path_value = evidence.get("handoff_path")
        if (
            not isinstance(expected, str)
            or len(expected) != 64
            or any(char not in "0123456789abcdef" for char in expected)
            or not isinstance(handoff_path_value, str)
        ):
            raise ValueError("prepared handoff authority is invalid")
        handoff_path = Path(handoff_path_value)
        expected_name = self.interactive_adapter.handoff_name(task_id, decision.route)
        adapter_root = getattr(self.interactive_adapter, "_state_root", None)
        if (
            not handoff_path.is_absolute()
            or handoff_path.name != expected_name
            or (adapter_root is not None and handoff_path != Path(adapter_root) / expected_name)
            or not handoff_path.is_file()
        ):
            raise ValueError("prepared handoff path is invalid")
        if handoff_digest is None:
            handoff_digest = expected
        imported = await asyncio.to_thread(
            self.interactive_adapter.import_result,
            task_id=task_id,
            decision=decision,
            root=record["root"],
            declared_artifacts=record["expected_artifacts"],
            reported_artifacts=reported_artifacts,
            handoff_digest=handoff_digest,
            expected_handoff_digest=expected,
        )
        rejected = any("rejected" in item.lower() for item in imported.concerns)
        self.store.record_attempt(
            task_id,
            len(attempts) + 1,
            route=decision.route,
            provider=decision.route,
            model=decision.provider_model,
            access_mode=decision.access_mode,
            state="partial",
            evidence={
                "imported": True,
                "invoked": False,
                "completed": False,
                "handoff_digest": expected,
                "concerns": list(imported.concerns),
            },
        )
        if rejected:
            self.store.append_event(
                task_id,
                "operator_required",
                "Operator contribution was not independently certifiable",
                {
                    "authority": "InteractiveCliAdapter",
                    "concerns": list(imported.concerns),
                },
            )
            return self.store.get_task(task_id)
        self.store.append_event(
            task_id,
            "verifying",
            "Independently reopening declared artifacts and checks",
            {"imported": True},
        )
        verification = await asyncio.to_thread(
            self.verifier.verify, record, record["root"]
        )
        current = self.store.get_task(task_id)
        if current["phase"] != "verifying":
            return current
        digest_mismatch = False
        for artifact in verification.artifacts:
            self.store.record_artifact(
                task_id,
                artifact.path,
                artifact.sha256 or _ZERO_DIGEST,
                artifact.bytes,
                artifact.status,
            )
            reported = reported_artifacts.get(artifact.path)
            if (
                artifact.status == "verified"
                and isinstance(reported, str)
                and reported != artifact.sha256
            ):
                digest_mismatch = True
        for check in verification.checks:
            self.store.record_check(
                task_id,
                check.kind,
                check.outcome,
                check.exit_code,
                check.output,
            )
        if digest_mismatch:
            self.store.append_event(
                task_id,
                "operator_required",
                "Reported artifact digest did not match reopened bytes",
                {"authority": "TaskVerifier"},
            )
            return self.store.get_task(task_id)
        if verification.outcome == "PASS":
            self.store.append_event(
                task_id,
                "completed",
                "Independent artifact and check verification passed",
                {"authority": "TaskVerifier"},
            )
            return self.store.get_task(task_id)
        has_partial = any(
            artifact.status == "verified" for artifact in verification.artifacts
        ) or any(check.outcome == "PASS" for check in verification.checks)
        self.store.append_event(
            task_id,
            "partial" if has_partial else "failed",
            "Independent verification did not certify completion",
            {
                "authority": "TaskVerifier",
                "concerns": list(verification.concerns),
            },
        )
        return self.store.get_task(task_id)

    async def cancel(self, task_id: str):
        record = self.store.get_task(task_id)
        if record["phase"] in {"completed", "cancelled"}:
            return record
        self.store.append_event(
            task_id, "cancel_requested", "Task cancellation requested", {}
        )
        runner = self.runners.get(task_id)
        if runner is not None and not runner.done():
            await asyncio.shield(runner)
        current = self.store.get_task(task_id)
        if current["phase"] == "cancel_requested":
            self.store.append_event(
                task_id, "cancelled", "Task cancelled; partial evidence retained", {}
            )
        return self.store.get_task(task_id)

    async def _run(self, task_id: str):
        try:
            task = self.store.get_task(task_id)
            self.store.append_event(
                task_id,
                "preparing",
                "Preparing authorized task route",
                {"request_sha256": task["request_sha256"]},
            )
            providers = dict(self._snapshot())
            decision = choose_route(
                route_hint=task["route_hint"],
                capabilities=task["capabilities"],
                providers=providers,
            )
            self.store.append_event(
                task_id,
                "routed",
                "Authorized task route selected",
                {
                    "route": decision.route,
                    "access_mode": decision.access_mode,
                    "model": decision.provider_model,
                },
            )
            attempt = len(self.store.attempts(task_id)) + 1
            if decision.access_mode == "operator_required":
                handoff = self.interactive_adapter.prepare(
                    task_id=task_id,
                    decision=decision,
                    objective=task["objective"],
                    root=task["root"],
                    expected_artifacts=task["expected_artifacts"],
                )
                evidence = {
                    "handoff_path": str(handoff.handoff_path),
                    "handoff_digest": handoff.handoff_digest,
                    "operator_steps": list(handoff.operator_steps),
                    "invoked": False,
                }
                self.store.record_attempt(
                    task_id,
                    attempt,
                    route=decision.route,
                    provider=decision.route,
                    model=decision.provider_model,
                    access_mode=decision.access_mode,
                    state="operator_required",
                    evidence=evidence,
                )
                self.store.append_event(
                    task_id,
                    "operator_required",
                    "Operator-mediated CLI handoff prepared; no provider invoked",
                    evidence,
                )
                return
            if decision.access_mode != "autonomous":
                evidence = {"reason": decision.reason, "invoked": False}
                self.store.record_attempt(
                    task_id,
                    attempt,
                    route=decision.route,
                    provider=decision.route,
                    model=decision.provider_model,
                    access_mode=decision.access_mode,
                    state="failed",
                    evidence=evidence,
                )
                self.store.append_event(
                    task_id, "failed", "Authorized route is unavailable", evidence
                )
                return
            if decision.route == "factory":
                if self.factory_adapter is None:
                    evidence = {
                        "reason": "Factory route has no configured canonical adapter.",
                        "invoked": False,
                    }
                    self.store.record_attempt(
                        task_id,
                        attempt,
                        route="factory",
                        provider="factory",
                        model=decision.provider_model,
                        access_mode=decision.access_mode,
                        state="failed",
                        evidence=evidence,
                    )
                    self.store.append_event(
                        task_id, "failed", "Factory route is unavailable", evidence
                    )
                    return
                from li.factory_adapter import FactoryAdapterUnsupported

                self.store.append_event(
                    task_id,
                    "executing",
                    "Starting bounded canonical Factory dispatch",
                    {"route": "factory", "scheduler": "not_started"},
                )
                try:
                    factory = await asyncio.to_thread(
                        self.factory_adapter.execute, task
                    )
                except FactoryAdapterUnsupported as error:
                    evidence = {
                        "reason": str(error),
                        "invoked": False,
                        "status": "UNSUPPORTED",
                    }
                    self.store.record_attempt(
                        task_id,
                        attempt,
                        route="factory",
                        provider="factory",
                        model=None,
                        access_mode=decision.access_mode,
                        state="failed",
                        evidence=evidence,
                    )
                    self.store.append_event(
                        task_id,
                        "failed",
                        "Factory route is safely unsupported by the current canonical contract",
                        evidence,
                    )
                    return
                if self.store.get_task(task_id)["phase"] != "executing":
                    return
                evidence = factory.evidence()
                attempt_state = (
                    factory.status
                    if factory.status in {"completed", "failed", "partial", "verifying"}
                    else "partial"
                )
                self.store.record_attempt(
                    task_id,
                    attempt,
                    route="factory",
                    provider="factory",
                    model=decision.provider_model,
                    access_mode=decision.access_mode,
                    state=attempt_state,
                    evidence=evidence,
                )
                self.store.append_event(
                    task_id,
                    "verifying",
                    "Observed canonical Factory receipt and verifier state",
                    evidence,
                )
                if factory.status == "completed" and factory.verdict == "VERIFIED_PASS":
                    self.store.append_event(
                        task_id,
                        "completed",
                        "Canonical Factory verifier produced VERIFIED_PASS",
                        {"authority": "DETERMINISTIC_VERIFIER", **evidence},
                    )
                    return
                if factory.status == "verifying":
                    return
                phase = "failed" if factory.status == "failed" else "partial"
                self.store.append_event(
                    task_id,
                    phase,
                    "Canonical Factory evidence did not certify completion",
                    evidence,
                )
                return
            if decision.route != "local":
                evidence = {"reason": decision.reason, "invoked": False}
                self.store.record_attempt(
                    task_id,
                    attempt,
                    route=decision.route,
                    provider=decision.route,
                    model=decision.provider_model,
                    access_mode=decision.access_mode,
                    state="failed",
                    evidence=evidence,
                )
                self.store.append_event(
                    task_id, "failed", "Authorized route is unavailable", evidence
                )
                return
            self.store.append_event(
                task_id,
                "executing",
                "Starting scoped local recipe",
                {"route": decision.route},
            )
            worker = await self.local_adapter.run(task, task["root"])
            if self.store.get_task(task_id)["phase"] != "executing":
                return
            worker_evidence = dict(worker.evidence)
            worker_evidence.update(
                {
                    "worker_status": worker.status,
                    "worker_claim": worker.answer,
                    "touched": list(worker.touched),
                    "context": worker.context,
                }
            )
            self.store.record_attempt(
                task_id,
                attempt,
                route=decision.route,
                provider="local",
                model=worker.model,
                access_mode=decision.access_mode,
                state="partial",
                evidence=worker_evidence,
            )
            self.store.append_event(
                task_id,
                "verifying",
                "Independently reopening declared artifacts and checks",
                {"worker_status": worker.status},
            )
            verification = await asyncio.to_thread(
                self.verifier.verify, task, task["root"]
            )
            if self.store.get_task(task_id)["phase"] != "verifying":
                return
            for artifact in verification.artifacts:
                self.store.record_artifact(
                    task_id,
                    artifact.path,
                    artifact.sha256 or _ZERO_DIGEST,
                    artifact.bytes,
                    artifact.status,
                )
            for check in verification.checks:
                self.store.record_check(
                    task_id,
                    check.kind,
                    check.outcome,
                    check.exit_code,
                    check.output,
                )
            if verification.outcome == "PASS":
                self.store.append_event(
                    task_id,
                    "completed",
                    "Independent artifact and check verification passed",
                    {"authority": "TaskVerifier"},
                )
                return
            has_partial = (
                bool(worker.touched)
                or any(
                    artifact.status == "verified" for artifact in verification.artifacts
                )
                or any(check.outcome == "PASS" for check in verification.checks)
            )
            phase = "partial" if has_partial else "failed"
            self.store.append_event(
                task_id,
                phase,
                "Independent verification did not certify completion",
                {
                    "authority": "TaskVerifier",
                    "concerns": list(verification.concerns),
                },
            )
        except asyncio.CancelledError:
            return
        except Exception as error:
            current = self.store.get_task(task_id)
            if current["phase"] not in {"cancel_requested", "cancelled", "paused"}:
                self.store.append_event(
                    task_id,
                    "failed",
                    "Task coordinator stopped on a bounded failure",
                    {"error": f"{type(error).__name__}: {error}"[:500]},
                )


__all__ = ["TaskCoordinator"]
