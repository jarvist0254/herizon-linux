"""Reviewed gateway audits are physically read-only before any recipe runs."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException


class _Request:
    def __init__(self, body): self.body = body
    async def json(self): return self.body


def test_recipe_checkpoint_does_not_block_event_loop(monkeypatch, tmp_path):
    from farm import sandbox
    from farm.bench import runner
    from server import gateway
    import threading
    loop_thread = threading.get_ident()
    checkpoint_threads = []
    class CheckpointReached(Exception): pass
    class FakeSandbox:
        def __init__(self, *args, **kwargs): pass
        def checkpoint(self, label):
            checkpoint_threads.append(threading.get_ident())
            raise CheckpointReached()
    monkeypatch.setattr(gateway, "_resolve", lambda _: ("fake", {}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(gateway, "_workspace_root", lambda _: tmp_path)
    monkeypatch.setattr(gateway, "_audit", lambda **kwargs: None)
    monkeypatch.setattr(gateway, "_persistent_direct_messages", lambda body, messages: (messages, None, None, None, []))
    monkeypatch.setattr(runner, "resolve_recipe", lambda _: SimpleNamespace())
    monkeypatch.setattr(sandbox, "Sandbox", FakeSandbox)
    with pytest.raises(CheckpointReached):
        asyncio.run(gateway.chat_completions(_Request({"model": "farm/fake", "messages": []})))
    assert checkpoint_threads and checkpoint_threads[0] != loop_thread


def _install_recipe_fakes(monkeypatch, tmp_path, *, touch=False):
    from farm import sandbox
    from farm.bench import runner
    from server import gateway
    sandboxes, audits = [], []

    class FakeSandbox:
        def __init__(self, _root, _audit_path, *, allow_write=True, allow_shell=True):
            self.allow_write, self.allow_shell = allow_write, allow_shell
            self.touched, self.checkpoints = set(), []
            sandboxes.append(self)
        def checkpoint(self, label):
            self.checkpoints.append(label)
            return "checkpoint-forbidden"

    class Recipe:
        slots = {"worker": "fake"}
        ctx_override = {"__all__": 32768}
        async def run(self, _task, sb):
            assert sb.allow_write is False and sb.allow_shell is False
            if touch:
                sb.touched.add("unexpected.py")
            return SimpleNamespace(answer="audited", stats=[], telemetry={}, models=[], residency="none", notes={})

    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("fake-recipe", {"routed_by": "test"}))
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(gateway, "_workspace_root", lambda _body: tmp_path)
    monkeypatch.setattr(gateway, "_audit", lambda **fields: audits.append(fields))
    monkeypatch.setattr(gateway, "METRICS", tmp_path / "metrics.jsonl")
    monkeypatch.setattr(runner, "resolve_recipe", lambda _arm: Recipe())
    monkeypatch.setattr(sandbox, "Sandbox", FakeSandbox)
    return gateway, sandboxes, audits


def test_reviewed_recipe_uses_read_only_sandbox_without_checkpoint_and_reports_receipt(monkeypatch, tmp_path):
    gateway, sandboxes, audits = _install_recipe_fakes(monkeypatch, tmp_path)
    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "farm/fake", "messages": [{"role": "user", "content": "audit this"}],
        "reviewed_read_only": True,
    })))
    payload = json.loads(response.body)
    assert [(sb.allow_write, sb.allow_shell, sb.checkpoints) for sb in sandboxes] == [(False, False, [])]
    assert payload["farm"]["reviewed_read_only"] is True
    assert payload["farm"]["checkpoint"] is None and payload["farm"]["touched"] == []
    assert any(event.get("reviewed_read_only") is True and event.get("checkpoint") is None for event in audits)


def test_chat_only_dispatch_is_tool_free_and_does_not_checkpoint(monkeypatch, tmp_path):
    from server import conversation_recipe
    gateway, sandboxes, _ = _install_recipe_fakes(monkeypatch, tmp_path)
    observed = []
    original = gateway._persistent_chat_messages
    async def assemble(body, messages, *args, **kwargs):
        observed.append(kwargs.get("policy"))
        return await original(body, messages, *args, **kwargs)
    monkeypatch.setattr(gateway, "_persistent_chat_messages", assemble)
    async def chat(recipe, prompt, **kwargs):
        return SimpleNamespace(answer="Hello.", stats=[], telemetry={}, models=[], residency="single", notes={})
    monkeypatch.setattr(conversation_recipe, "run_conversation", chat)
    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "farm/fake", "chat_only": True, "messages": [{"role": "user", "content": "hello"}],
    })))
    assert json.loads(response.body)["farm"]["execution_mode"] == "conversation"
    assert sandboxes[0].allow_write is False and sandboxes[0].allow_shell is False
    assert sandboxes[0].checkpoints == []
    assert observed[0].context_tokens == 32768
    assert observed[0].model == "fake"


@pytest.mark.parametrize("value", ["true", 1, None, []])
def test_reviewed_read_only_requires_a_literal_json_boolean(monkeypatch, tmp_path, value):
    gateway, _sandboxes, _audits = _install_recipe_fakes(monkeypatch, tmp_path)
    with pytest.raises(HTTPException) as raised:
        asyncio.run(gateway.chat_completions(_Request({"model": "farm/fake", "messages": [], "reviewed_read_only": value})))
    assert raised.value.status_code == 422


def test_reviewed_read_only_refuses_direct_or_durable_mutation_inputs_before_execution(monkeypatch, tmp_path):
    from server import gateway
    calls = []
    monkeypatch.setattr(gateway, "_runner_live", lambda: None)
    monkeypatch.setattr(gateway, "_resolve", lambda _model: ("direct::fake", {}))
    with pytest.raises(HTTPException) as direct:
        asyncio.run(gateway.chat_completions(_Request({
            "model": "ollama:fake", "messages": [], "reviewed_read_only": True,
        })))
    assert direct.value.status_code == 422

    gateway, _sandboxes, _audits = _install_recipe_fakes(monkeypatch, tmp_path)
    monkeypatch.setattr(gateway, "_persistent_direct_messages", lambda *_args: calls.append("journal") or None)
    with pytest.raises(HTTPException) as conversation:
        asyncio.run(gateway.chat_completions(_Request({
            "model": "farm/fake", "messages": [], "conversation_id": "durable", "reviewed_read_only": True,
        })))
    assert conversation.value.status_code == 422 and calls == []


def test_reviewed_run_fails_closed_if_a_recipe_claims_touched_files(monkeypatch, tmp_path):
    gateway, _sandboxes, _audits = _install_recipe_fakes(monkeypatch, tmp_path, touch=True)
    # A bypass outside the tool dispatcher must still not yield a success.
    with pytest.raises(HTTPException) as raised:
        asyncio.run(gateway.chat_completions(_Request({
            "model": "farm/fake", "messages": [{"role": "user", "content": "audit"}],
            "reviewed_read_only": True,
        })))
    assert raised.value.status_code == 503


def test_reviewed_auto_audit_stays_recipe_routed_with_inherited_fallback_seam(monkeypatch, tmp_path):
    gateway, sandboxes, _audits = _install_recipe_fakes(monkeypatch, tmp_path)
    class Decision:
        selected_route = "farm/fake"
        reason = "qualified_read_only"
        def public_metadata(self): return {"selected_route": self.selected_route, "attempts": 1}
    decision, calls = Decision(), []
    def route(model, _messages, body):
        assert model == "farm/auto"
        assert body["routing_metadata"] == {"task_type": "read_only_audit", "needs_tools": True,
                                             "needs_write": False, "needs_test": False, "needs_review": True}
        return decision
    async def execute_auto(received, _choices, _facts, _policy, execute, emit):
        calls.append(received)
        return await execute(received.selected_route), received
    monkeypatch.setattr(gateway, "_smart_route_for_request", route)
    monkeypatch.setattr(gateway, "_smart_router_inputs", lambda: ((), {}, {}))
    monkeypatch.setattr(gateway, "_execute_auto_with_fallback", execute_auto)
    response = asyncio.run(gateway.chat_completions(_Request({
        "model": "farm/auto", "messages": [{"role": "user", "content": "review"}], "reviewed_read_only": True,
        "routing_metadata": {"task_type": "read_only_audit", "needs_tools": True, "needs_write": False,
                             "needs_test": False, "needs_review": True},
    })))
    assert calls == [decision] and [(sb.allow_write, sb.allow_shell) for sb in sandboxes] == [(False, False)]
    assert json.loads(response.body)["farm"]["route"]["selected_route"] == "farm/fake"
