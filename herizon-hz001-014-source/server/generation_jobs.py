"""Bounded, in-process generation lifecycle state for local clients."""
from __future__ import annotations

import asyncio
import inspect
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


TERMINAL_STATES = frozenset({"completed", "cancelled", "failed"})


@dataclass(frozen=True)
class FallbackExecution:
    ok: bool
    value: Any | None
    attempt_history: tuple[tuple[str, str], ...]


class RouteFailure(RuntimeError):
    """An operational route failure eligible for a single Auto retry."""

    def __init__(self, kind: str, message: str | None = None):
        self.kind = kind
        super().__init__(message or kind)


def _fallback_failure_kind(exc: BaseException) -> str | None:
    if isinstance(exc, RouteFailure) and exc.kind in {
            "unavailable", "capacity", "vram", "timeout", "invalid_tool", "failed_verification"}:
        return exc.kind
    if isinstance(exc, asyncio.TimeoutError) or isinstance(exc, TimeoutError):
        return "timeout"
    return None


async def run_with_one_auto_fallback(*, requested_model: str, initial_route: str,
                                     fallback_for_failure: Callable[[str], str | None],
                                     execute: Callable[[str], Awaitable[Any]],
                                     emit: Callable[[str, dict[str, Any]], None]) -> FallbackExecution:
    """Execute no more than two routes; only known operational failures may switch Auto."""
    history: list[tuple[str, str]] = []
    try:
        return FallbackExecution(True, await execute(initial_route), ())
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        kind = _fallback_failure_kind(exc)
        if requested_model != "farm/auto" or kind is None:
            raise
        history.append((initial_route, kind))
        fallback_route = fallback_for_failure(kind)
        if fallback_route is None:
            raise
        emit("route_change", {"from": initial_route, "to": fallback_route, "failure_kind": kind})
        try:
            return FallbackExecution(True, await execute(fallback_route), tuple(history))
        except asyncio.CancelledError:
            raise
        except Exception as second:
            second_kind = _fallback_failure_kind(second)
            history.append((fallback_route, second_kind or type(second).__name__))
            try:
                setattr(second, "route_attempt_history", tuple(history))
            except Exception:
                pass
            raise


@dataclass
class _Job:
    state: str
    events: deque[dict[str, Any]]
    next_seq: int = 1
    cancel_callback: Callable[[], Awaitable[None] | None] | None = None
    task: asyncio.Task[Any] | None = None
    content: list[str] = field(default_factory=list)
    last_delta_seq: int = 0


class GenerationRegistry:
    """Own short-lived jobs and their bounded, ordered public event history.

    Terminal jobs remain queryable until a later terminal completion would make
    their count exceed ``max_terminal_jobs``.  A terminal job with a runner
    still draining gets a short task-completion grace period; active runners
    are never evicted.
    """

    def __init__(self, max_events: int = 256, max_terminal_jobs: int = 128):
        if max_events < 2:
            raise ValueError("max_events must retain at least two events")
        if max_terminal_jobs < 1:
            raise ValueError("max_terminal_jobs must retain at least one job")
        self.max_events = max_events
        self.max_terminal_jobs = max_terminal_jobs
        self._jobs: dict[str, _Job] = {}

    def start(self, metadata: dict[str, Any] | None = None) -> str:
        job_id = str(uuid.uuid4())
        self._jobs[job_id] = _Job("queued", deque(maxlen=self.max_events))
        self.emit(job_id, "meta", metadata or {})
        self.emit(job_id, "status", {"state": "queued"})
        return job_id

    def _job(self, job_id: str) -> _Job:
        try:
            return self._jobs[job_id]
        except KeyError as exc:
            raise KeyError(f"unknown generation: {job_id}") from exc

    def emit(self, job_id: str, event_type: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        job = self._job(job_id)
        event = {"seq": job.next_seq, "type": event_type, "data": data or {}}
        if event_type == "delta" and isinstance((data or {}).get("content"), str):
            job.content.append(data["content"])
            job.last_delta_seq = job.next_seq
        job.next_seq += 1
        job.events.append(event)
        return event

    def events(self, job_id: str) -> list[dict[str, Any]]:
        return list(self._job(job_id).events)

    def replay(self, job_id: str, after_seq: int = 0) -> list[dict[str, Any]]:
        job = self._job(job_id)
        events = list(job.events)
        if events and after_seq < events[0]["seq"] - 1 and job.last_delta_seq:
            # A replacement snapshot, never an appended duplicate prefix.
            snapshot = {"seq": job.last_delta_seq, "type": "snapshot", "data": {"content": "".join(job.content)}}
            return [snapshot, *(event for event in events if event["seq"] > job.last_delta_seq)]
        return [event for event in events if event["seq"] > after_seq]

    def state(self, job_id: str) -> str:
        return self._job(job_id).state

    def bind_cancel(self, job_id: str, callback: Callable[[], Awaitable[None] | None]) -> None:
        self._job(job_id).cancel_callback = callback

    def task(self, job_id: str) -> asyncio.Task[Any] | None:
        """Return the strongly-owned active runner, if one exists."""
        return self._job(job_id).task

    def bind_task(self, job_id: str, task: asyncio.Task[Any]) -> None:
        """Retain a runner and consume any terminal exception it raises."""
        job = self._job(job_id)
        job.task = task
        job.cancel_callback = task.cancel

        def _finished(done: asyncio.Task[Any]) -> None:
            # Always retrieve exceptions, including for a job evicted after it
            # became terminal, so a background runner cannot leak warnings.
            if done.cancelled():
                error: BaseException | None = None
            else:
                try:
                    error = done.exception()
                except asyncio.CancelledError:
                    error = None
            current = self._jobs.get(job_id)
            if current is None or current.task is not done:
                return
            current.task = None
            if error is not None and current.state not in TERMINAL_STATES:
                self.fail(job_id, f"runner failed: {type(error).__name__}: {error}")
            self._trim_terminal_jobs()

        task.add_done_callback(_finished)

    def _trim_terminal_jobs(self) -> None:
        terminal_ids = [job_id for job_id, job in self._jobs.items()
                        if job.state in TERMINAL_STATES and job.task is None]
        for job_id in terminal_ids[:-self.max_terminal_jobs]:
            self._jobs.pop(job_id, None)

    def running(self, job_id: str, data: dict[str, Any] | None = None) -> None:
        job = self._job(job_id)
        if job.state in TERMINAL_STATES:
            return
        job.state = "running"
        self.emit(job_id, "status", {"state": job.state, **(data or {})})

    def complete(self, job_id: str, data: dict[str, Any] | None = None) -> None:
        job = self._job(job_id)
        if job.state in TERMINAL_STATES:
            return
        job.state = "completed"
        self.emit(job_id, "done", {"state": job.state, **(data or {})})
        self._trim_terminal_jobs()

    def fail(self, job_id: str, message: str, data: dict[str, Any] | None = None) -> None:
        job = self._job(job_id)
        if job.state in TERMINAL_STATES:
            return
        job.state = "failed"
        extra = data or {}
        self.emit(job_id, "error", {"message": message, **extra})
        self.emit(job_id, "done", {"state": job.state, **extra})
        self._trim_terminal_jobs()

    def cancelled(self, job_id: str) -> None:
        job = self._job(job_id)
        if job.state in TERMINAL_STATES:
            return
        job.state = "cancelled"
        self.emit(job_id, "status", {"state": "cancelling"})
        self.emit(job_id, "done", {"state": job.state})
        self._trim_terminal_jobs()

    async def cancel(self, job_id: str) -> str:
        job = self._job(job_id)
        if job.state in TERMINAL_STATES:
            return job.state
        if job.cancel_callback is not None:
            result = job.cancel_callback()
            if inspect.isawaitable(result):
                await result
        task = job.task
        if task is not None and task is not asyncio.current_task():
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.cancelled(job_id)
        return job.state
