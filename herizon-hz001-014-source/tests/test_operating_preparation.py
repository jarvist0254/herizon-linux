import asyncio
import sqlite3
import threading
import json
from types import SimpleNamespace

import pytest


def test_headroom_refusal_is_terminal_actionable_and_never_starts_chat(monkeypatch, tmp_path):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from li import cli
    from li.operating_registry import OperatingHeadroomError
    choice = SimpleNamespace(route="farm/operating:qwen38-q2-24k-b128-reasoning-v1", tags=("isolated:model",))
    class Controller:
        path = tmp_path / "managed.json"
        def read_managed(self):
            return SimpleNamespace(kind="valid", route=choice.route, tags=choice.tags)
        def _load(self, selected):
            return SimpleNamespace(status="partial", error=str(OperatingHeadroomError(724, 1300)))
    monkeypatch.setattr(gateway, "RUNTIME_STATE_PATH", Controller.path)
    monkeypatch.setattr(gateway, "GENERATIONS", GenerationRegistry())
    monkeypatch.setattr(cli, "_lifecycle_controller", Controller)
    monkeypatch.setattr(cli, "_operator_service", lambda: SimpleNamespace(resolve=lambda route: choice))
    async def forbidden_chat(request):
        pytest.fail("admission refusal must prevent inference")
    monkeypatch.setattr(gateway, "chat_completions", forbidden_chat)
    async def exercise():
        response = await gateway.create_generation(gateway._GenerationRequest({"model": choice.route,
            "messages": [{"role": "user", "content": "isolated"}], "chat_only": True}))
        job = json.loads(response.body)["id"]
        await gateway.GENERATIONS.task(job)
        assert gateway.GENERATIONS.state(job) == "failed"
        events = gateway.GENERATIONS.replay(job)
        errors = [event["data"]["message"] for event in events if event["type"] == "error"]
        assert len(errors) == 1
        assert "724 MiB" in errors[0] and "1300 MiB" in errors[0]
        assert "Free GPU memory" in errors[0]
        assert not any(event["type"] == "delta" for event in events)
        assert events[-1]["type"] == "done" and events[-1]["data"]["state"] == "failed"
        lock = sqlite3.connect(str(Controller.path) + ".lifecycle-lock.sqlite3", timeout=0)
        try:
            lock.execute("BEGIN IMMEDIATE")
            lock.rollback()
        finally:
            lock.close()
    asyncio.run(exercise())


def test_generation_job_prepares_operating_route_before_chat(monkeypatch, tmp_path):
    from server import gateway
    from server.generation_jobs import GenerationRegistry
    from li import cli
    choice = SimpleNamespace(route="farm/operating:qwen38-q2-32k-reasoning-v1", tags=("isolated:model",))
    calls = []
    clock = [0.0]
    monkeypatch.setattr(gateway, "_generation_clock", lambda: clock[0], raising=False)
    class Controller:
        path = tmp_path / "managed.json"
        def read_managed(self): return SimpleNamespace(kind="valid", route=choice.route, tags=choice.tags)
        def _load(self, selected):
            calls.append("prepared")
            clock[0] = 6.0
            return SimpleNamespace(status="loaded", error=None)
    monkeypatch.setattr(gateway, "RUNTIME_STATE_PATH", Controller.path)
    monkeypatch.setattr(gateway, "GENERATIONS", GenerationRegistry())
    monkeypatch.setattr(cli, "_lifecycle_controller", Controller)
    monkeypatch.setattr(cli, "_operator_service", lambda: SimpleNamespace(resolve=lambda route: choice))
    async def chat(request):
        assert calls == ["prepared"]
        calls.append("chat")
        clock[0] = 7.0
        request.emit("status", {"state": "reasoning", "first_activity_ms": 100,
                                 "stage_first_activity_ms": 100})
        clock[0] = 9.0
        request.emit("status", {"state": "generating", "first_token_ms": 200,
                                 "stage_first_token_ms": 200})
        request.emit("delta", {"content": "isolated answer"})
        clock[0] = 10.0
        request.emit("timing", {"elapsed_ms": 1000, "loading_ms": 100,
            "first_activity_ms": 100, "first_token_ms": 200,
            "stage_loading_ms": 100, "stage_first_token_ms": 200, "tokens_per_second": 50})
        return gateway.JSONResponse({"choices": [{"message": {"content": "isolated answer"}}]})
    monkeypatch.setattr(gateway, "chat_completions", chat)
    async def exercise():
        response = await gateway.create_generation(gateway._GenerationRequest({"model": choice.route,
            "messages": [{"role": "user", "content": "isolated"}], "chat_only": True}))
        job = json.loads(response.body)["id"]
        await gateway.GENERATIONS.task(job)
        assert gateway.GENERATIONS.state(job) == "completed"
        measured = next(e["data"] for e in gateway.GENERATIONS.replay(job) if e["type"] == "timing")
        assert measured["first_activity_ms"] == 7000
        assert measured["first_token_ms"] == 9000
        assert measured["elapsed_ms"] == 10000
        assert measured["loading_ms"] == 6100
        assert measured["preparation_ms"] == 6000
        assert measured["stage_loading_ms"] == 100
        assert measured["stage_first_token_ms"] == 200
        assert measured["tokens_per_second"] == 50
    asyncio.run(exercise())
    assert calls == ["prepared", "chat"]


def test_expired_selected_profile_reloads_but_explicit_unload_does_not(tmp_path):
    from server.operating_preparation import prepare_operating_choice
    from server.runtime_lease import runtime_lease
    choice = SimpleNamespace(route="farm/operating:isolated-v1", tags=("isolated:model",))
    calls = []
    class Controller:
        valid = True
        def read_managed(self):
            return SimpleNamespace(kind="valid" if self.valid else "missing", route=choice.route, tags=choice.tags)
        def _load(self, selected):
            calls.append(selected)
            return SimpleNamespace(status="loaded", error=None)
    controller = Controller()
    controller.path = tmp_path / "managed.json"
    async def exercise():
        async with runtime_lease(tmp_path / "managed.json"):
            await prepare_operating_choice(controller, choice)
            controller.valid = False
            with pytest.raises(RuntimeError, match="Load selected"):
                await prepare_operating_choice(controller, choice)
    asyncio.run(exercise())
    assert calls == [choice]


def test_cancel_during_load_retains_lease_until_worker_finishes(tmp_path):
    from server.operating_preparation import prepare_operating_choice
    from server.runtime_lease import runtime_lease
    choice = SimpleNamespace(route="farm/operating:isolated-v1", tags=("isolated:model",))
    entered, release = threading.Event(), threading.Event()
    state = tmp_path / "managed.json"
    class Controller:
        path = state
        def read_managed(self): return SimpleNamespace(kind="valid", route=choice.route, tags=choice.tags)
        def _load(self, selected):
            entered.set()
            assert release.wait(5)
            return SimpleNamespace(status="loaded", error=None)
    async def exercise():
        async def run():
            async with runtime_lease(state):
                await prepare_operating_choice(Controller(), choice)
        task = asyncio.create_task(run())
        await asyncio.to_thread(entered.wait, 2)
        assert entered.is_set()
        task.cancel()
        await asyncio.sleep(.02)
        assert not task.done()
        lock = sqlite3.connect(str(state) + ".lifecycle-lock.sqlite3", timeout=0)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                lock.execute("BEGIN IMMEDIATE")
            release.set()
            with pytest.raises(asyncio.CancelledError): await task
            lock.execute("BEGIN IMMEDIATE")
            lock.rollback()
        finally:
            release.set()
            lock.close()
    asyncio.run(exercise())
