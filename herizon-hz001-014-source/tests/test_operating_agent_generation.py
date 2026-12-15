import asyncio
from types import SimpleNamespace
import pytest


@pytest.mark.parametrize("path", ["say", "work-no-tools", "work-tool-retry"])
def test_operating_settings_reach_every_agent_inference_step(monkeypatch, path):
    from farm.client import LocalClient, GenStats
    from farm.recipes.base import Agent
    calls = []
    async def chat(self, messages, tools=None, **kwargs):
        calls.append({"temperature": self.temperature, "seed": self.seed, "num_batch":self.extra_options.get("num_batch"),
                      "num_ctx": self.num_ctx, **kwargs})
        if path == "work-tool-retry" and len(calls) == 1:
            # Unknown tool feedback causes a second real loop iteration without
            # touching files or replacing the loop implementation with a fake.
            message = {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "not_allowed", "arguments": {}}}]}
        else:
            message = {"role": "assistant", "content": "Complete answer."}
        return message, GenStats.zero(self.model_key, self.num_ctx)
    monkeypatch.setattr(LocalClient, "chat", chat)
    profile = SimpleNamespace(think=True, output_tokens=2048, temperature=0, seed=73, num_batch=128)
    ctx = SimpleNamespace(recipe=SimpleNamespace(operating_profile=profile),
        num_ctx_for=lambda key: 32768, sb=SimpleNamespace(allow_write=False, allow_shell=False),
        max_steps=3, record=lambda *args, **kwargs: None, log=lambda *args, **kwargs: None,
        extend_transcript=lambda *args, **kwargs: None, notes={})
    agent = Agent(ctx, "worker", "isolated-agent", "Use supplied evidence.")
    if path == "say":
        answer = asyncio.run(agent.say("Question", phase="test"))
    else:
        tools = [{"type": "function", "function": {"name": "finish", "parameters": {"type": "object"}}}] if path == "work-tool-retry" else []
        answer = asyncio.run(agent.work("Question", phase="test", tools=tools))
    assert answer == "Complete answer."
    assert len(calls) == (2 if path == "work-tool-retry" else 1)
    assert all(call == {"temperature": 0, "seed": 73, "num_ctx": 32768, "num_batch":128,
                        "think": True, "max_tokens": 2048} for call in calls)
