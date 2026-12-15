import asyncio


def test_terminal_scan_uses_selected_root_and_shared_job_api(monkeypatch, tmp_path):
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from li.tui_commands import SlashCommand
    from li import work_client
    calls = []
    async def request(method, path, body=None):
        calls.append((method, path, body))
        return {"id": "job-1", "objective": "Scan selected root", "root": str(tmp_path), "state": "running",
                "progress": {"files_seen": 2, "files_read": 1, "skipped": 1, "unreadable": 0}, "summary": ""}
    monkeypatch.setattr(work_client, "request", request)
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    app = LocalIntelligenceApp("model", 8192, tmp_path, store=store)
    async def run():
        async with app.run_test() as pilot:
            await app._command(SlashCommand("scan", ""))
            assert calls[0] == ("POST", "/v1/goals", {"objective": "Scan selected root", "root": str(tmp_path), "kind": "scan"})
            assert "job-1" in app.transcript_text
            assert "running" in app.transcript_text
            before = app.transcript_text
            await app._poll_goal()
            assert app._watched_goal == "job-1"
            assert "2 found" in str(app.query_one("#work-progress").render())
            assert app.transcript_text == before
    try: asyncio.run(run())
    finally: store.close()


def test_terminal_task_presents_operator_route_and_evidence_without_sensitive_details(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from li.textual_app import LocalIntelligenceApp
    from li.conversations import ConversationStore
    from li.tui_commands import SlashCommand
    from li import work_client
    calls = []
    task = {"id": "task-1", "kind": "authorized_task", "objective": "Review calculator",
            "state": "operator_required", "phase": "operator_required", "project": {"id": "project-1", "name": "Calculator"},
            "route": "qwen", "access_mode": "operator_required", "route_reason": "Qwen needs an operator-mediated interactive session.",
            "artifacts": [{"path": "review.md", "status": "verified", "sha256": "a" * 64, "bytes": 4}],
            "checks": [{"kind": "pytest", "outcome": "NOT_CHECKED", "exit_code": None, "output": "Bearer secret-token"}],
            "events": [{"phase": "operator_required", "message": "Handoff ready", "details": {"handoff_path": "E:/private/handoff.json"}}],
            "root": "E:/private", "request": {"token": "secret-token"}}
    async def request(method, path, body=None): calls.append((method, path, body)); return task
    monkeypatch.setattr(work_client, "request", request)
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    app = LocalIntelligenceApp("model", 8192, tmp_path, store=store)
    app.operator_service = SimpleNamespace(project=lambda: SimpleNamespace(kind="active", project=SimpleNamespace(id="project-1", name="Calculator")))
    async def run():
        async with app.run_test():
            await app._command(SlashCommand("goal", "Review calculator"))
            assert calls[0] == ("POST", "/v1/goals", {"objective": "Review calculator", "kind": "authorized_task", "project_id": "project-1", "request_key": calls[0][2]["request_key"], "route_hint": "auto", "capabilities": ["discover", "read"], "expected_artifacts": [], "checks": []})
            assert "Operator action required" in app.transcript_text and "Qwen" in app.transcript_text
            assert "Artifact: review.md · verified" in app.transcript_text and "Check: pytest · NOT_CHECKED" in app.transcript_text
            assert "E:/private" not in app.transcript_text and "secret-token" not in app.transcript_text
            await app._command(SlashCommand("goal", "Review calculator"))
            assert calls[1][2]["request_key"] == calls[0][2]["request_key"]
            await app._command(SlashCommand("goal", "--new Review calculator"))
            assert calls[2][2]["request_key"] != calls[0][2]["request_key"]
            task["state"] = task["phase"] = "cancel_requested"; app._show_goal_progress(task)
            assert app._watched_goal == "task-1"
            assert "cancellation in progress" in str(app.query_one("#work-progress").render()).lower()
            await app._command(SlashCommand("goal", "--edit Fix add --artifact calculator.py --test test_calculator.py"))
            edit = calls[-1][2]
            assert edit["capabilities"] == ["discover", "read", "write", "test"]
            assert edit["expected_artifacts"] == ["calculator.py"]
            assert edit["checks"] == [{"kind": "pytest", "target": "test_calculator.py"}]
            assert edit["objective"] == "Fix add"
    try: asyncio.run(run())
    finally: store.close()
