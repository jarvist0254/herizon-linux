import asyncio
import json
import os
import subprocess
import threading
from pathlib import Path
import httpx


def test_goal_api_creates_scans_and_paginates_honest_results(tmp_path):
    from fastapi import FastAPI
    from li.work_store import WorkStore
    from li.work_engine import WorkEngine
    from server.work_api import work_router
    root = tmp_path / "project"
    root.mkdir()
    (root / "hello.txt").write_text("hello")
    engine = WorkEngine(WorkStore(tmp_path / "work.sqlite3"))
    app = FastAPI()
    app.include_router(work_router(lambda: engine))
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            bad = await client.post("/v1/goals", json={"objective": "scan", "root": ".", "kind": "scan"})
            assert bad.status_code == 422
            created = await client.post("/v1/goals", json={"objective": "scan", "root": str(root), "kind": "scan"})
            assert created.status_code == 200
            job = created.json()["id"]
            await engine.wait(job)
            response = await client.get(f"/v1/goals/{job}")
            assert response.json()["progress"]["files_read"] == 1
            assert (await client.get("/v1/goals")).json()["goals"][0]["id"] == job
            entries = (await client.get(f"/v1/goals/{job}/entries?offset=1&limit=1")).json()
            assert entries["entries"][0]["path"] == "hello.txt"
            assert (await client.post(f"/v1/goals/{job}/resume")).status_code == 409
    asyncio.run(run())


def test_authorized_task_binds_only_registered_project_and_reopens_evidence(tmp_path):
    """The client can name a project, but never supplies execution-root authority."""
    from fastapi import FastAPI
    from li.projects import ProjectStore
    from li.task_coordinator import TaskCoordinator
    from li.work_engine import WorkEngine
    from li.work_store import WorkStore
    from server.work_api import work_router
    root = tmp_path / "registered"; root.mkdir()
    projects_path = tmp_path / "projects.sqlite3"
    with ProjectStore(projects_path) as projects:
        project = projects.add_project(root, "Calculator", active=True)
    store = WorkStore(tmp_path / "work.sqlite3")
    coordinator = TaskCoordinator(store, state_root=tmp_path / "task-state", providers={"local": {"status": "unavailable"}})
    engine = WorkEngine(store, task_coordinator=coordinator)
    app = FastAPI(); app.include_router(work_router(lambda: engine, lambda: ProjectStore(projects_path)))
    body = {"objective": "Review the calculator", "kind": "authorized_task", "project_id": project.id,
            "request_key": "terminal-1", "route_hint": "qwen", "capabilities": ["discover", "read"],
            "expected_artifacts": ["review.md"], "checks": []}
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post("/v1/goals", json={**body, "root": str(tmp_path / "attacker")})).status_code == 403
            assert (await client.post("/v1/goals", json={**body, "project_id": "not-registered"})).status_code == 403
            created = await client.post("/v1/goals", json=body)
            assert created.status_code == 200
            task_id = created.json()["id"]
            assert created.json()["kind"] == "authorized_task"
            assert "root" not in created.json()
            assert created.json()["project"] == {"id": project.id, "name": "Calculator"}
            assert store.get_task(task_id)["root"] == str(root.resolve())
            await engine.wait(task_id)
            from li.work_client import describe
            task_record = (await client.get(f"/v1/goals/{task_id}")).json()
            assert "Operator action required" in describe(task_record)
            unavailable = await client.post("/v1/goals", json={**body, "request_key": "terminal-unavailable", "route_hint": "local"})
            assert unavailable.status_code == 200
            assert "currently unavailable" in unavailable.json()["route_reason"]
            store.append_event(task_id, "verifying", "Factory log retained locally", {"reason": "Factory log body E:/private/log.txt", "nested": {"token": "FAKE_TEST_SECRET"}})
            store.append_event(task_id, "failed", "Result('/private/project/file.py') sk-0123456789abcdefghijklmnopqrstuvTEST", {"reason": "Result('/private/project/file.py') sk-0123456789abcdefghijklmnopqrstuvTEST"})
            store.append_event(task_id, "routed", "route", {"route": "Result('/private/project/file.py') sk-0123456789abcdefghijklmnopqrstuvTEST", "access_mode": ["not-a-mode"]})
            store.append_event(task_id, "paused", "Task paused by request", {"error": "Bearer FAKE_TEST_SECRET E:/private/log.txt"})
            events_before_replay = store.events(task_id)
            replay, concurrent_replay = await asyncio.gather(client.post("/v1/goals", json=body), client.post("/v1/goals", json=body))
            assert replay.status_code == concurrent_replay.status_code == 200
            assert replay.json()["id"] == concurrent_replay.json()["id"] == task_id
            assert store.get_task(task_id)["phase"] == "paused"
            assert store.events(task_id) == events_before_replay
            assert (await client.post("/v1/goals", json={**body, "objective": "Different task"})).status_code == 409
            assert (await client.post("/v1/goals", json={key: value for key, value in body.items() if key != "request_key"})).status_code == 422
            store.record_artifact(task_id, "review.md", "a" * 64, 1, "verified")
            store.record_check(task_id, "pytest", "NOT_CHECKED", None, "not run")
            reopened = WorkStore(store.path)
            events = (await client.get(f"/v1/goals/{task_id}/events")).json()["events"]
            assert events[-1]["phase"] == "paused"
            assert "details" not in events[-1]
            assert "FAKE_TEST_SECRET" not in str(events) and "E:/private" not in str(events)
            assert "sk-0123456789" not in str(events)
            projected = (await client.get(f"/v1/goals/{task_id}")).json()
            assert projected["route"] == projected["access_mode"] == "NOT_CHECKED"
            assert "sk-0123456789" not in str(projected) and "sk-0123456789" not in describe(projected)
            fallback = store.create_task(request_key="attempt-fallback", objective="Review", root=str(root), project_id=project.id,
                                         conversation_id=None, route_hint="local", capabilities=("read",), expected_artifacts=(), checks=())
            store.record_attempt(fallback["id"], 1, route="Result('/private/project/file.py') sk-0123456789abcdefghijklmnopqrstuvTEST",
                                 provider="local", model=None, access_mode="Result('/private/project/file.py') sk-0123456789abcdefghijklmnopqrstuvTEST", state="failed", evidence={})
            fallback_projected = (await client.get(f"/v1/goals/{fallback['id']}")).json()
            assert fallback_projected["route"] == fallback_projected["access_mode"] == "NOT_CHECKED"
            assert "sk-0123456789" not in describe(fallback_projected)
            assert (await client.get(f"/v1/goals/{task_id}/artifacts")).json()["artifacts"][0]["status"] == "verified"
            assert (await client.get(f"/v1/goals/{task_id}/checks")).json()["checks"][0]["outcome"] == "NOT_CHECKED"
            assert reopened.artifacts(task_id)[0]["sha256"] == "a" * 64
            forbidden = await client.post(
                f"/v1/goals/{task_id}/import",
                json={"reported_artifacts": {"review.md": "a" * 64}, "handoff_digest": "b" * 64, "root": str(root)},
            )
            assert forbidden.status_code == 403
    asyncio.run(run())


def test_two_router_admission_starts_only_the_atomic_store_winner(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from li.projects import ProjectStore
    from li.work_store import WorkStore
    from server.work_api import work_router
    root = tmp_path / "project"; root.mkdir()
    projects_path, tasks_path = tmp_path / "projects.sqlite3", tmp_path / "tasks.sqlite3"
    with ProjectStore(projects_path) as projects: project = projects.add_project(root, "Project")
    class Coordinator:
        def _snapshot(self): return {"local": {"status": "available", "capabilities": ("read",)}}
    class Engine:
        def __init__(self): self.store, self.task_coordinator, self.resumes = WorkStore(tasks_path), Coordinator(), 0
        async def resume(self, task_id): self.resumes += 1; return self.store.get_task(task_id)
    first, second = Engine(), Engine()
    app_one, app_two = FastAPI(), FastAPI()
    app_one.include_router(work_router(lambda: first, lambda: ProjectStore(projects_path)))
    app_two.include_router(work_router(lambda: second, lambda: ProjectStore(projects_path)))
    original, barrier = WorkStore.create_task_with_admission, threading.Barrier(2)
    def synchronized(self, *args, **kwargs):
        barrier.wait(timeout=5)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(WorkStore, "create_task_with_admission", synchronized)
    body = {"objective": "Read one file", "kind": "authorized_task", "project_id": project.id,
            "request_key": "two-router", "route_hint": "local", "capabilities": ["read"],
            "expected_artifacts": [], "checks": []}
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_one), base_url="http://one") as one, httpx.AsyncClient(transport=httpx.ASGITransport(app=app_two), base_url="http://two") as two:
            left, right = await asyncio.gather(one.post("/v1/goals", json=body), two.post("/v1/goals", json=body))
            assert left.status_code == right.status_code == 200 and left.json()["id"] == right.json()["id"]
    asyncio.run(run())
    task_id = WorkStore(tasks_path).list_tasks()[0]["id"]
    assert first.resumes + second.resumes == 1
    assert [event["phase"] for event in WorkStore(tasks_path).events(task_id)] == ["queued"]


def test_compiled_desktop_checked_task_body_reaches_api_and_coordinator_verification(tmp_path):
    """The real compiled Desktop request helper reaches verified durable completion."""
    from fastapi import FastAPI
    from li.local_recipe_adapter import LocalExecutionResult
    from li.projects import ProjectStore
    from li.task_coordinator import TaskCoordinator
    from li.work_engine import WorkEngine
    from li.work_store import WorkStore
    from server.work_api import work_router
    root = tmp_path / "project"; root.mkdir()
    (root / "src").mkdir(); (root / "tests").mkdir()
    (root / "tests" / "test_widget.py").write_text("import sys\nsys.path.insert(0, 'src')\nfrom widget import label\n\ndef test_label(): assert label() == 'ready'\n", encoding="utf-8")
    projects_path = tmp_path / "projects.sqlite3"
    with ProjectStore(projects_path) as projects: project = projects.add_project(root, "Calculator")
    class Adapter:
        async def run(self, _task, project_root):
            from pathlib import Path
            Path(project_root, "src", "widget.py").write_text("def label(): return 'ready'\n", encoding="utf-8")
            return LocalExecutionResult("completed", "done", ("src/widget.py",), "fixture", 8192)
    store = WorkStore(tmp_path / "work.sqlite3")
    coordinator = TaskCoordinator(store, state_root=tmp_path / "state", local_adapter=Adapter(), providers={"local": {"status": "available", "capabilities": ("discover", "read", "write", "test")}})
    engine = WorkEngine(store, task_coordinator=coordinator)
    app = FastAPI(); app.include_router(work_router(lambda: engine, lambda: ProjectStore(projects_path)))
    repo = Path(__file__).resolve().parents[1]
    desktop = repo / "desktop"
    declaration = {"objective": "Fix widget label and run its test", "kind": "authorized_task", "project_id": project.id, "request_key": "desktop-template-1", "template": "python_edit_and_test", "expected_artifacts": ["src/widget.py"], "pytest_target": "tests/test_widget.py"}
    npm, node = ("npm.cmd", "node.exe") if os.name == "nt" else ("npm", "node")
    if not (desktop / "dist" / "main" / "operator-ipc.js").is_file():
        subprocess.run([npm, "run", "build:main"], cwd=desktop, check=True, capture_output=True, text=True)
    compiled = subprocess.run([node, "-e", "const { authorizedTaskIpcRequest } = require('./dist/main/operator-ipc.js'); process.stdout.write(JSON.stringify(authorizedTaskIpcRequest(JSON.parse(process.argv[1]))));", json.dumps(declaration)], cwd=desktop, check=True, capture_output=True, text=True)
    desktop_request = json.loads(compiled.stdout)
    assert desktop_request["path"] == "/v1/goals"
    desktop_body = desktop_request["body"]
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/v1/goals", json=desktop_body)
            assert response.status_code == 200
            assert "root" not in response.json()
            assert "progress" not in response.json() and isinstance(response.json()["created_at"], (int, float))
            await engine.wait(response.json()["id"])
            reopened = (await client.get(f"/v1/goals/{response.json()['id']}")).json()
            assert reopened["phase"] == "completed"
            assert reopened["artifacts"][0]["status"] == "verified"
            assert reopened["checks"][0]["outcome"] == "PASS"
    asyncio.run(run())
