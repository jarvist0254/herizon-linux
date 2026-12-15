"""Generation job lifecycle tests."""
from __future__ import annotations

import asyncio

import pytest


def test_replay_recovers_full_answer_after_event_retention_gap():
    from server.generation_jobs import GenerationRegistry
    registry = GenerationRegistry(max_events=3)
    job = registry.start()
    for word in ["one ", "two ", "three ", "four"]:
        registry.emit(job, "delta", {"content": word})
    registry.complete(job)
    events = registry.replay(job, after_seq=0)
    assert events[0]["type"] == "snapshot"
    assert events[0]["data"]["content"] == "one two three four"
    assert events[-1]["type"] == "done"
    assert events[0]["seq"] < events[-1]["seq"]


def test_registry_orders_events_bounds_retention_and_cancels_runner():
    from server.generation_jobs import GenerationRegistry

    cancelled: list[str] = []

    async def scenario() -> None:
        registry = GenerationRegistry(max_events=3)
        job_id = registry.start({"model": "ollama:fake"})
        registry.emit(job_id, "status", {"phase": "queued"})
        registry.emit(job_id, "delta", {"content": "one"})
        registry.emit(job_id, "delta", {"content": "two"})
        registry.emit(job_id, "delta", {"content": "three"})

        async def upstream_cancel() -> None:
            cancelled.append("closed")

        registry.bind_cancel(job_id, upstream_cancel)
        await registry.cancel(job_id)

        events = registry.events(job_id)
        assert len(events) == 3
        assert [event["seq"] for event in events] == sorted(event["seq"] for event in events)
        assert [event["type"] for event in events][-1] == "done"
        assert registry.state(job_id) == "cancelled"
        assert cancelled == ["closed"]

    asyncio.run(scenario())


def test_registry_owns_active_runner_then_evicts_only_old_terminal_jobs():
    from server.generation_jobs import GenerationRegistry

    async def scenario() -> None:
        registry = GenerationRegistry(max_events=4, max_terminal_jobs=1)
        first = registry.start()
        release = asyncio.Event()

        async def runner() -> None:
            await release.wait()

        task = asyncio.create_task(runner())
        registry.bind_task(first, task)
        assert registry.task(first) is task
        registry.complete(first)
        assert registry.events(first)[-1]["type"] == "done"

        second = registry.start()
        registry.complete(second)
        # A completed job still draining its strongly-owned runner receives a
        # grace period even when terminal retention has reached capacity.
        assert registry.events(first)[-1]["type"] == "done"
        assert registry.state(second) == "completed"

        release.set()
        await asyncio.wait_for(task, timeout=0.5)
        await asyncio.sleep(0)
        assert registry.task(second) is None
        with pytest.raises(KeyError):
            registry.events(first)

    asyncio.run(scenario())


def test_auto_fallback_emits_one_route_change_and_surfaces_both_attempts():
    """Removing the attempt bound, or hiding the route transition, fails this real executor contract."""
    from server.generation_jobs import RouteFailure, run_with_one_auto_fallback

    async def scenario() -> None:
        attempts: list[str] = []
        events: list[tuple[str, dict]] = []

        async def execute(route: str):
            attempts.append(route)
            raise RouteFailure("timeout", route)

        with pytest.raises(RouteFailure, match="farm/arm:two") as exc:
            await run_with_one_auto_fallback(
                requested_model="farm/auto", initial_route="farm/arm:one",
                fallback_for_failure=lambda _kind: "farm/arm:two",
                execute=execute, emit=lambda kind, data: events.append((kind, data)),
            )
        assert attempts == ["farm/arm:one", "farm/arm:two"]
        assert events == [("route_change", {"from": "farm/arm:one", "to": "farm/arm:two", "failure_kind": "timeout"})]
        assert exc.value.route_attempt_history == (("farm/arm:one", "timeout"), ("farm/arm:two", "timeout"))

    asyncio.run(scenario())


@pytest.mark.parametrize("failure_kind", ["unavailable", "capacity", "vram", "timeout", "invalid_tool", "failed_verification"])
def test_auto_fallback_normalizes_each_allowed_operational_failure(failure_kind):
    """Changing an allowed failure into a swallowed/unknown error breaks retry admission."""
    from server.generation_jobs import RouteFailure, run_with_one_auto_fallback

    async def scenario() -> None:
        calls: list[str] = []

        async def execute(route: str):
            calls.append(route)
            if route == "one":
                raise RouteFailure(failure_kind)
            return "second-result"

        result = await run_with_one_auto_fallback(
            requested_model="farm/auto", initial_route="one", fallback_for_failure=lambda kind: "two",
            execute=execute, emit=lambda _kind, _data: None,
        )
        assert result.value == "second-result"
        assert calls == ["one", "two"]

    asyncio.run(scenario())


def test_auto_fallback_reraises_programmer_error_and_cancellation_without_retry():
    """A broad catch around recipe execution must not disguise configuration bugs or cancellation."""
    from server.generation_jobs import run_with_one_auto_fallback

    async def scenario() -> None:
        calls: list[str] = []

        async def broken(route: str):
            calls.append(route)
            raise ValueError("bad configuration")

        with pytest.raises(ValueError, match="bad configuration"):
            await run_with_one_auto_fallback(requested_model="farm/auto", initial_route="one",
                                              fallback_for_failure=lambda _kind: "two", execute=broken,
                                              emit=lambda _kind, _data: None)
        assert calls == ["one"]

        async def cancelled(_route: str):
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await run_with_one_auto_fallback(requested_model="farm/auto", initial_route="one",
                                              fallback_for_failure=lambda _kind: "two", execute=cancelled,
                                              emit=lambda _kind, _data: None)

    asyncio.run(scenario())


@pytest.mark.parametrize("name", ["UnavailableError", "VRAMError", "ToolOutputError", "VerificationError"])
def test_named_but_untrusted_errors_never_trigger_auto_fallback(name):
    """Class-name matching would turn an arbitrary programmer failure into a retry."""
    from server.generation_jobs import run_with_one_auto_fallback
    untrusted = type(name, (RuntimeError,), {})

    async def scenario() -> None:
        calls: list[str] = []

        async def execute(route: str):
            calls.append(route)
            raise untrusted("not a trusted route signal")

        with pytest.raises(untrusted):
            await run_with_one_auto_fallback(requested_model="farm/auto", initial_route="one",
                                              fallback_for_failure=lambda _kind: "two", execute=execute,
                                              emit=lambda _kind, _data: None)
        assert calls == ["one"]

    asyncio.run(scenario())


def test_failed_job_keeps_route_metadata_on_error_and_done():
    """A final done event without route provenance hides which two attempts failed."""
    from server.generation_jobs import GenerationRegistry

    registry = GenerationRegistry()
    job_id = registry.start({"route": {"attempt": 1}})
    registry.fail(job_id, "second attempt failed", {"route": {"attempt": 2, "fallback_history": ["timeout"]}})
    error, done = registry.events(job_id)[-2:]
    assert error["data"]["route"]["attempt"] == 2
    assert done["data"]["route"]["fallback_history"] == ["timeout"]
