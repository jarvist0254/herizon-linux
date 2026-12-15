import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from farm.client import GenStats, LocalClient


class ScriptedAgent:
    agent_loop = LocalClient.agent_loop
    _dispatch = staticmethod(LocalClient._dispatch)

    def __init__(self, calls):
        self.calls = list(calls)
        self.model_key = "farm/current:qwen38-q2-16k"
        self.tag = "qwen3.5:27b-q2_K"
        self.num_ctx = 16_384
        self.actual_ctx = 16_384
        self.seen_schemas = None

    async def chat(self, _messages, tools=None, **_kwargs):
        self.seen_schemas = tools
        name, arguments = self.calls.pop(0)
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"function": {"name": name, "arguments": arguments}}],
        }
        return message, GenStats.zero(self.model_key, self.num_ctx)


def make_task(project: Path, *, capabilities=("read", "write", "test")):
    return {
        "id": "task-local-1",
        "objective": "Fix calculator addition and run the declared test.",
        "root": str(project),
        "capabilities": tuple(capabilities),
        "expected_artifacts": ("calculator.py",),
        "checks": ({"kind": "pytest", "target": "test_calculator.py"},),
    }


def sample_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (project / "test_calculator.py").write_text(
        "from calculator import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return project


def test_local_adapter_uses_real_scoped_tools_and_returns_audit(tmp_path):
    from li.local_recipe_adapter import LocalRecipeAdapter

    project = sample_project(tmp_path)
    scripted = ScriptedAgent(
        [
            (
                "edit_file",
                {
                    "path": "calculator.py",
                    "old": "return a - b",
                    "new": "return a + b",
                },
            ),
            ("run_pytest", {"target": "test_calculator.py"}),
            ("finish", {"answer": "Fixed addition and verified one test."}),
        ]
    )
    adapter = LocalRecipeAdapter(
        state_root=tmp_path / "state", agent_factory=lambda *_: scripted
    )
    result = asyncio.run(adapter.run(make_task(project), project))
    assert result.status == "completed"
    assert result.touched == ("calculator.py",)
    assert result.evidence["audit_path"].endswith("audit.jsonl")
    assert result.evidence["checkpoint_id"]
    assert result.model == "qwen3.5:27b-q2_K"
    assert result.context == 16_384
    audit = [
        json.loads(line)
        for line in Path(result.evidence["audit_path"]).read_text().splitlines()
    ]
    assert {line.get("tool") for line in audit} >= {"edit_file", "run_pytest"}


def test_local_adapter_filters_write_test_and_all_shell_schemas_by_capability(tmp_path):
    from li.local_recipe_adapter import LocalRecipeAdapter

    project = sample_project(tmp_path)
    scripted = ScriptedAgent([("finish", {"answer": "Inspected only."})])
    adapter = LocalRecipeAdapter(
        state_root=tmp_path / "state", agent_factory=lambda *_: scripted
    )
    asyncio.run(adapter.run(make_task(project, capabilities=("read",)), project))
    names = {schema["function"]["name"] for schema in scripted.seen_schemas}
    assert {"read_file", "list_dir", "grep", "finish"}.issubset(names)
    assert {"write_file", "edit_file", "run_pytest", "run_shell"}.isdisjoint(names)


def test_local_adapter_never_grants_shell_even_with_write_and_test(tmp_path):
    from li.local_recipe_adapter import LocalRecipeAdapter

    project = sample_project(tmp_path)
    scripted = ScriptedAgent([("finish", {"answer": "No changes."})])
    adapter = LocalRecipeAdapter(
        state_root=tmp_path / "state", agent_factory=lambda *_: scripted
    )
    asyncio.run(adapter.run(make_task(project), project))
    names = {schema["function"]["name"] for schema in scripted.seen_schemas}
    assert {"write_file", "edit_file", "run_pytest"}.issubset(names)
    assert "run_shell" not in names


def test_default_local_recipe_keeps_qwen_38_at_16k_without_calling_it(tmp_path):
    from li.local_recipe_adapter import LocalRecipeAdapter

    captured = []
    scripted = ScriptedAgent([("finish", {"answer": "done"})])

    def factory(model, context):
        captured.append((model, context))
        return scripted

    project = sample_project(tmp_path)
    adapter = LocalRecipeAdapter(state_root=tmp_path / "state", agent_factory=factory)
    asyncio.run(adapter.run(make_task(project), project))
    assert captured == [("farm/current:qwen38-q2-16k", 16_384)]


def test_default_agent_factory_resolves_public_route_to_exact_ollama_tag(monkeypatch):
    from li import operator_catalog
    from li.local_recipe_adapter import _default_agent_factory

    exact_tag = "hf.co/example/Qwen3.8-27B-GGUF:Qwen3.8-27B.Q2_K"
    monkeypatch.setattr(
        operator_catalog,
        "all_operator_choices",
        lambda _results: [
            SimpleNamespace(
                route="farm/current:qwen38-q2-16k",
                tags=(exact_tag,),
                available=True,
            )
        ],
    )

    agent = _default_agent_factory("farm/current:qwen38-q2-16k", 16_384)

    assert agent.model_key == exact_tag
    assert agent.tag == exact_tag
    assert agent.num_ctx == 16_384


@pytest.mark.parametrize(
    "choices",
    [
        [],
        [SimpleNamespace(route="farm/current:qwen38-q2-16k", tags=("exact:model",), available=False)],
        [SimpleNamespace(route="farm/current:qwen38-q2-16k", tags=("model:a", "model:b"), available=True)],
    ],
    ids=("missing", "unavailable", "ambiguous"),
)
def test_default_agent_factory_refuses_unresolved_public_route(monkeypatch, choices):
    from li import operator_catalog
    from li.local_recipe_adapter import _default_agent_factory

    monkeypatch.setattr(operator_catalog, "all_operator_choices", lambda _results: choices)

    with pytest.raises(ValueError, match="does not resolve to one available model"):
        _default_agent_factory("farm/current:qwen38-q2-16k", 16_384)
