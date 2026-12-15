import asyncio
from dataclasses import dataclass
from pathlib import Path
import threading

import pytest

from li.work_store import WorkStore


def make_task(store, project: Path, **overrides):
    request = {
        "request_key": "coordinator-1",
        "objective": "Produce a verified calculator.",
        "root": str(project),
        "project_id": "project-1",
        "conversation_id": None,
        "route_hint": "local",
        "capabilities": ("read", "write", "test"),
        "expected_artifacts": ("calculator.py",),
        "checks": ({"kind": "pytest", "target": "test_calculator.py"},),
    }
    request.update(overrides)
    return store.create_task(**request)


def project_with_test(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "test_calculator.py").write_text(
        "from calculator import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return project


@dataclass(frozen=True)
class WorkerResult:
    status: str = "completed"
    answer: str = "worker claims done"
    touched: tuple[str, ...] = ("calculator.py",)
    model: str = "actual-qwen-tag"
    context: int = 16_384
    evidence: dict = None
    concerns: tuple[str, ...] = ()

    def __post_init__(self):
        if self.evidence is None:
            object.__setattr__(self, "evidence", {"audit_path": "audit.jsonl"})


class WritingAdapter:
    def __init__(self):
        self.calls = 0

    async def run(self, _task, project):
        self.calls += 1
        (Path(project) / "calculator.py").write_text(
            "def add(a, b):\n    return a + b\n", encoding="utf-8"
        )
        return WorkerResult()


class BlockingAdapter:
    def __init__(self):
        self.calls = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, _task, _project):
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        return WorkerResult(touched=())


def local_providers():
    return {
        "local": {
            "status": "available",
            "model": "farm/current:qwen38-q2-16k",
            "capabilities": ("read", "write", "test"),
        }
    }


def test_coordinator_commits_phase_events_before_work_and_verifier_alone_completes(
    tmp_path,
):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)
    adapter = WritingAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=adapter,
    )

    async def run():
        await coordinator.resume(task["id"])
        await coordinator.wait(task["id"])

    asyncio.run(run())
    phases = [event["phase"] for event in store.events(task["id"])]
    assert phases == ["preparing", "routed", "executing", "verifying", "completed"]
    assert store.get_task(task["id"])["phase"] == "completed"
    assert store.artifacts(task["id"])[-1]["status"] == "verified"
    assert store.checks(task["id"])[-1]["outcome"] == "PASS"
    assert store.attempts(task["id"])[-1]["model"] == "actual-qwen-tag"
    assert store.attempts(task["id"])[-1]["state"] == "partial"


def test_execution_and_verification_events_exist_before_each_phase_runs(tmp_path):
    from li.task_coordinator import TaskCoordinator
    from li.task_verifier import TaskVerifier

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)

    class PhaseCheckingAdapter(WritingAdapter):
        async def run(self, task_record, project_root):
            assert store.events(task["id"])[-1]["phase"] == "executing"
            return await super().run(task_record, project_root)

    class PhaseCheckingVerifier(TaskVerifier):
        def verify(self, task_record, project_root):
            assert store.events(task["id"])[-1]["phase"] == "verifying"
            return super().verify(task_record, project_root)

    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=PhaseCheckingAdapter(),
        verifier=PhaseCheckingVerifier(),
    )

    async def run():
        await coordinator.resume(task["id"])
        await coordinator.wait(task["id"])

    asyncio.run(run())
    assert store.get_task(task["id"])["phase"] == "completed"


def test_worker_done_claim_is_only_partial_when_independent_verification_fails(
    tmp_path,
):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)

    class FalseDoneAdapter:
        async def run(self, _task, _project):
            return WorkerResult(touched=())

    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=FalseDoneAdapter(),
    )

    async def run():
        await coordinator.resume(task["id"])
        await coordinator.wait(task["id"])

    asyncio.run(run())
    assert store.get_task(task["id"])["phase"] == "failed"
    assert "completed" not in [event["phase"] for event in store.events(task["id"])]
    assert store.artifacts(task["id"])[-1]["status"] == "missing"


def test_cancel_settles_active_runner_without_verifying_or_completing(tmp_path):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)
    adapter = BlockingAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=adapter,
    )

    async def run():
        await coordinator.resume(task["id"])
        await adapter.entered.wait()
        stop_task = asyncio.create_task(coordinator.cancel(task["id"]))
        await asyncio.sleep(0.05)
        assert not stop_task.done()
        assert store.get_task(task["id"])["phase"] == "cancel_requested"
        adapter.release.set()
        await stop_task

    asyncio.run(run())
    phases = [event["phase"] for event in store.events(task["id"])]
    assert phases[-2:] == ["cancel_requested", "cancelled"]
    assert "verifying" not in phases and "completed" not in phases
    assert store.get_task(task["id"])["phase"] == "cancelled"


def test_pause_settles_active_runner_and_identical_resume_does_not_duplicate_it(
    tmp_path,
):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)
    adapter = BlockingAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=adapter,
    )

    async def run():
        await asyncio.gather(
            coordinator.resume(task["id"]), coordinator.resume(task["id"])
        )
        await adapter.entered.wait()
        assert adapter.calls == 1
        stop_task = asyncio.create_task(coordinator.pause(task["id"]))
        await asyncio.sleep(0.05)
        assert not stop_task.done()
        assert store.get_task(task["id"])["phase"] == "cancel_requested"
        await coordinator.resume(task["id"])
        assert adapter.calls == 1
        adapter.release.set()
        await stop_task

    asyncio.run(run())
    assert store.get_task(task["id"])["phase"] == "paused"
    assert [event["phase"] for event in store.events(task["id"])].count(
        "executing"
    ) == 1


def test_pause_drains_worker_without_injecting_cancellation(tmp_path):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)

    class CancellationObservingAdapter:
        def __init__(self):
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.cancelled = False

        async def run(self, _task, _project):
            self.entered.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            return WorkerResult(touched=())

    adapter = CancellationObservingAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=adapter,
    )

    async def run():
        await coordinator.resume(task["id"])
        await adapter.entered.wait()
        stop_task = asyncio.create_task(coordinator.pause(task["id"]))
        await asyncio.sleep(0.05)
        assert not stop_task.done()
        adapter.release.set()
        await stop_task

    asyncio.run(run())
    phases = [event["phase"] for event in store.events(task["id"])]
    assert phases[-1] == "paused"
    assert "verifying" not in phases and "completed" not in phases
    assert adapter.cancelled is False


@pytest.mark.parametrize(
    "stop_name,terminal", [("cancel", "cancelled"), ("pause", "paused")]
)
def test_cancelling_stop_caller_leaves_task_unsettled_until_runner_drains(
    tmp_path, stop_name, terminal
):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / f"caller-cancel-{stop_name}.sqlite3")
    task = make_task(
        store,
        project,
        request_key=f"caller-cancel-{stop_name}",
    )

    class LateWritingAdapter:
        def __init__(self):
            self.entered = asyncio.Event()
            self.release = asyncio.Event()

        async def run(self, _task, project_root):
            self.entered.set()
            await self.release.wait()
            (Path(project_root) / "after_stop_caller.txt").write_text(
                "drained", encoding="utf-8"
            )
            return WorkerResult(touched=())

    adapter = LateWritingAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / f"caller-cancel-state-{stop_name}",
        providers=local_providers(),
        local_adapter=adapter,
    )

    async def run():
        await coordinator.resume(task["id"])
        await adapter.entered.wait()
        stop_task = asyncio.create_task(getattr(coordinator, stop_name)(task["id"]))
        while store.get_task(task["id"])["phase"] != "cancel_requested":
            await asyncio.sleep(0)

        stop_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop_task

        assert store.get_task(task["id"])["phase"] == "cancel_requested"
        assert coordinator.runners[task["id"]].done() is False
        assert not (project / "after_stop_caller.txt").exists()

        adapter.release.set()
        await coordinator.wait(task["id"])
        assert (project / "after_stop_caller.txt").read_text(
            encoding="utf-8"
        ) == "drained"
        assert store.get_task(task["id"])["phase"] == "cancel_requested"

        record = await getattr(coordinator, stop_name)(task["id"])
        mtime_at_terminal = (project / "after_stop_caller.txt").stat().st_mtime_ns
        await asyncio.sleep(0.05)
        return record, mtime_at_terminal

    record, mtime_at_terminal = asyncio.run(run())
    assert record["phase"] == terminal
    assert (project / "after_stop_caller.txt").stat().st_mtime_ns == mtime_at_terminal


def test_restart_recovery_stays_paused_until_an_explicit_resume(tmp_path):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)
    store.append_event(task["id"], "executing", "old worker entered", {})
    WorkStore(store.path).recover()
    reopened = WorkStore(store.path)
    adapter = WritingAdapter()
    coordinator = TaskCoordinator(
        reopened,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=adapter,
    )
    asyncio.run(coordinator.wait(task["id"]))
    record = reopened.get_task(task["id"])
    assert record["phase"] == "paused"
    assert record["reconcile_required"] is True
    assert adapter.calls == 0


def test_cancel_requested_state_cannot_start_a_replacement_runner(tmp_path):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)
    store.append_event(
        task["id"],
        "cancel_requested",
        "owned execution is draining",
        {"requested_terminal": "paused"},
    )
    adapter = WritingAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=adapter,
    )

    async def run():
        record = await coordinator.resume(task["id"])
        await asyncio.sleep(0.05)
        return record

    record = asyncio.run(run())
    assert record["phase"] == "cancel_requested"
    assert store.get_task(task["id"])["phase"] == "cancel_requested"
    assert adapter.calls == 0


def test_qwen_operator_route_prepares_handoff_and_never_invokes_a_provider(tmp_path):
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project, route_hint="qwen")

    class ForbiddenLocalAdapter:
        async def run(self, *_args):
            raise AssertionError("operator handoff invoked a provider")

    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers={"qwen": {"model": "subscription-model-not-checked"}},
        local_adapter=ForbiddenLocalAdapter(),
    )

    async def run():
        await coordinator.resume(task["id"])
        await coordinator.wait(task["id"])

    asyncio.run(run())
    assert store.get_task(task["id"])["phase"] == "operator_required"
    attempt = store.attempts(task["id"])[-1]
    assert attempt["state"] == "operator_required"
    assert len(attempt["evidence"]["handoff_digest"]) == 64
    assert Path(attempt["evidence"]["handoff_path"]).is_file()
    assert [event["phase"] for event in store.events(task["id"])][
        -1
    ] == "operator_required"


def test_operator_import_is_partial_until_independent_verifier_passes(tmp_path):
    import hashlib

    from li.task_coordinator import TaskCoordinator

    class ForbiddenIfCalled:
        async def run(self, *_args):
            raise AssertionError("import invoked a local provider")

    project = project_with_test(tmp_path)
    artifact = project / "calculator.py"
    artifact.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project, route_hint="qwen")
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers={"qwen": {"model": "subscription-model-not-checked"}},
        local_adapter=ForbiddenIfCalled(),
    )

    async def run():
        await coordinator.resume(task["id"])
        await coordinator.wait(task["id"])
        handoff = store.attempts(task["id"])[-1]["evidence"]["handoff_digest"]
        with pytest.raises(KeyError):
            await coordinator.import_contribution(
                "missing-task",
                reported_artifacts={"calculator.py": digest},
                handoff_digest=handoff,
            )
        wrong = await coordinator.import_contribution(
            task["id"],
            reported_artifacts={"calculator.py": "a" * 64},
            handoff_digest=handoff,
        )
        assert wrong["phase"] != "completed"
        return await coordinator.import_contribution(
            task["id"],
            reported_artifacts={"calculator.py": digest},
            handoff_digest=handoff,
        )

    record = asyncio.run(run())
    assert record["phase"] == "completed"
    assert store.artifacts(task["id"])[-1]["status"] == "verified"
    assert store.checks(task["id"])[-1]["outcome"] == "PASS"


def test_factory_route_persists_actionable_unsupported_evidence_without_invocation(
    tmp_path,
):
    from li.factory_adapter import FactoryAdapterUnsupported
    from li.task_coordinator import TaskCoordinator

    project = project_with_test(tmp_path)
    (project / "calculator.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8"
    )
    store = WorkStore(tmp_path / "factory-work.sqlite3")
    task = make_task(
        store,
        project,
        request_key="factory-coordinator-1",
        route_hint="factory",
        capabilities=("read", "write", "test", "factory"),
    )

    class UnsupportedFactoryAdapter:
        def __init__(self):
            self.calls = 0

        def execute(self, task_record):
            self.calls += 1
            assert task_record["id"] == task["id"]
            raise FactoryAdapterUnsupported(
                "argv and pinned acceptance checks unavailable"
            )

    adapter = UnsupportedFactoryAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers={
            "factory": {
                "status": "available",
                "model": "fixture-factory",
                "capabilities": ("read", "write", "test", "factory"),
            }
        },
        factory_adapter=adapter,
    )

    async def run():
        await coordinator.resume(task["id"])
        await coordinator.wait(task["id"])

    asyncio.run(run())
    assert adapter.calls == 1
    assert store.get_task(task["id"])["phase"] == "failed"
    assert [event["phase"] for event in store.events(task["id"])] == [
        "preparing",
        "routed",
        "executing",
        "failed",
    ]
    attempt = store.attempts(task["id"])[-1]
    assert attempt["state"] == "failed"
    assert attempt["evidence"]["invoked"] is False
    assert "argv" in attempt["evidence"]["reason"]


def test_cancel_during_verification_cannot_commit_a_late_completion(tmp_path):
    from li.task_coordinator import TaskCoordinator
    from li.task_verifier import VerificationResult

    project = project_with_test(tmp_path)
    store = WorkStore(tmp_path / "work.sqlite3")
    task = make_task(store, project)
    entered = threading.Event()
    release = threading.Event()

    class BlockingVerifier:
        def verify(self, _task, _project):
            entered.set()
            assert release.wait(5)
            (project / "verifier_drained.txt").write_text("drained", encoding="utf-8")
            return VerificationResult("PASS", (), ())

    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / "state",
        providers=local_providers(),
        local_adapter=WritingAdapter(),
        verifier=BlockingVerifier(),
    )

    async def run():
        await coordinator.resume(task["id"])
        assert await asyncio.to_thread(entered.wait, 5)
        stop_task = asyncio.create_task(coordinator.cancel(task["id"]))
        await asyncio.sleep(0.05)
        assert not stop_task.done()
        assert store.get_task(task["id"])["phase"] == "cancel_requested"
        release.set()
        await stop_task
        assert (project / "verifier_drained.txt").is_file()

    asyncio.run(run())
    phases = [event["phase"] for event in store.events(task["id"])]
    assert phases[-2:] == ["cancel_requested", "cancelled"]
    assert "completed" not in phases


@pytest.mark.parametrize(
    "stop_name,terminal", [("cancel", "cancelled"), ("pause", "paused")]
)
def test_stop_drains_real_pytest_before_terminal_and_dedupes_resume(
    tmp_path, stop_name, terminal
):
    from li.task_coordinator import TaskCoordinator
    from li.task_verifier import TaskVerifier

    project = tmp_path / f"real-{stop_name}"
    project.mkdir()
    (project / "artifact.txt").write_text("original", encoding="utf-8")
    (project / "test_late.py").write_text(
        "from pathlib import Path\nimport time\n"
        "def test_late():\n"
        "    Path('started.txt').write_text('started')\n"
        "    time.sleep(0.5)\n"
        "    Path('after_stop.txt').write_text('drained')\n",
        encoding="utf-8",
    )
    store = WorkStore(tmp_path / f"real-{stop_name}.sqlite3")
    task = make_task(
        store,
        project,
        request_key=f"real-{stop_name}",
        expected_artifacts=("artifact.txt",),
        checks=({"kind": "pytest", "target": "test_late.py"},),
    )

    class CountingAdapter:
        def __init__(self):
            self.calls = 0

        async def run(self, *_args):
            self.calls += 1
            return WorkerResult(touched=())

    adapter = CountingAdapter()
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / f"real-state-{stop_name}",
        providers=local_providers(),
        local_adapter=adapter,
        verifier=TaskVerifier(timeout=5),
    )

    async def wait_for(path, timeout=5):
        deadline = asyncio.get_running_loop().time() + timeout
        while not path.exists() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)
        assert path.exists()

    async def run():
        await coordinator.resume(task["id"])
        await wait_for(project / "started.txt")
        stop_task = asyncio.create_task(getattr(coordinator, stop_name)(task["id"]))
        await asyncio.sleep(0.05)
        settled_early = stop_task.done()
        phase_while_running = store.get_task(task["id"])["phase"]
        await coordinator.resume(task["id"])
        await wait_for(project / "after_stop.txt")
        record = await stop_task
        writes_at_return = (project / "after_stop.txt").read_text(encoding="utf-8")
        mtime_at_return = (project / "after_stop.txt").stat().st_mtime_ns
        await asyncio.sleep(0.15)
        return (
            settled_early,
            phase_while_running,
            record,
            writes_at_return,
            mtime_at_return,
        )

    settled_early, phase_while_running, record, writes, mtime = asyncio.run(run())
    assert settled_early is False
    assert phase_while_running == "cancel_requested"
    assert adapter.calls == 1
    assert record["phase"] == terminal
    assert writes == "drained"
    assert (project / "after_stop.txt").stat().st_mtime_ns == mtime


@pytest.mark.parametrize(
    "stop_name,terminal", [("cancel", "cancelled"), ("pause", "paused")]
)
def test_stop_drains_active_threaded_tool_before_terminal_and_dedupes_resume(
    tmp_path, monkeypatch, stop_name, terminal
):
    from farm import tools as farm_tools
    from farm.client import GenStats, LocalClient
    from li.local_recipe_adapter import LocalRecipeAdapter
    from li.task_coordinator import TaskCoordinator

    project = tmp_path / f"tool-{stop_name}"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    store = WorkStore(tmp_path / f"tool-{stop_name}.sqlite3")
    task = make_task(
        store,
        project,
        request_key=f"tool-{stop_name}",
        capabilities=("read",),
        expected_artifacts=("calculator.py",),
        checks=(),
    )
    entered = threading.Event()
    release = threading.Event()
    real_dispatch = farm_tools.dispatch

    def blocking_dispatch(name, args, sandbox):
        if name == "read_file":
            (project / "tool_started.txt").write_text("started", encoding="utf-8")
            entered.set()
            assert release.wait(5)
            (project / "tool_after_stop.txt").write_text("drained", encoding="utf-8")
        return real_dispatch(name, args, sandbox)

    monkeypatch.setattr(farm_tools, "dispatch", blocking_dispatch)

    class ToolAgent:
        agent_loop = LocalClient.agent_loop
        _dispatch = staticmethod(LocalClient._dispatch)

        def __init__(self):
            self.calls = [
                ("read_file", {"path": "calculator.py"}),
                ("finish", {"answer": "done"}),
            ]
            self.model_key = "fixture"
            self.tag = "fixture"
            self.num_ctx = 16_384
            self.actual_ctx = 16_384

        async def chat(self, _messages, tools=None, **_kwargs):
            name, arguments = self.calls.pop(0)
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": name, "arguments": arguments}}],
            }
            return message, GenStats.zero(self.model_key, self.num_ctx)

    factories = []

    def agent_factory(*_args):
        factories.append(True)
        return ToolAgent()

    adapter = LocalRecipeAdapter(
        state_root=tmp_path / f"tool-adapter-{stop_name}", agent_factory=agent_factory
    )
    coordinator = TaskCoordinator(
        store,
        state_root=tmp_path / f"tool-state-{stop_name}",
        providers=local_providers(),
        local_adapter=adapter,
    )

    async def run():
        await coordinator.resume(task["id"])
        assert await asyncio.to_thread(entered.wait, 5)
        stop_task = asyncio.create_task(getattr(coordinator, stop_name)(task["id"]))
        await asyncio.sleep(0.05)
        settled_early = stop_task.done()
        phase_while_running = store.get_task(task["id"])["phase"]
        await coordinator.resume(task["id"])
        await asyncio.sleep(0.05)
        factories_while_running = len(factories)
        release.set()
        record = await stop_task
        assert (project / "tool_after_stop.txt").is_file()
        mtime_at_return = (project / "tool_after_stop.txt").stat().st_mtime_ns
        await asyncio.sleep(0.15)
        return (
            settled_early,
            phase_while_running,
            factories_while_running,
            record,
            mtime_at_return,
        )

    settled_early, phase_while_running, factory_count, record, mtime = asyncio.run(
        run()
    )
    assert settled_early is False
    assert phase_while_running == "cancel_requested"
    assert factory_count == 1
    assert record["phase"] == terminal
    assert (project / "tool_after_stop.txt").stat().st_mtime_ns == mtime
