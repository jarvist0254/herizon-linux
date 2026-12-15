"""Adapter from durable authorized tasks to the existing local tool loop."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from types import MappingProxyType
from typing import Callable, Mapping

from farm.client import LocalClient
from farm.sandbox import Sandbox
from farm.tools import tools_for


DEFAULT_MODEL = "farm/current:qwen38-q2-16k"
DEFAULT_CONTEXT = 16_384
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


@dataclass(frozen=True)
class LocalExecutionResult:
    status: str
    answer: str
    touched: tuple[str, ...]
    model: str
    context: int
    evidence: Mapping[str, object] = field(default_factory=dict)
    concerns: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "evidence", MappingProxyType(dict(self.evidence)))


def _default_agent_factory(selected_model: str, context: int):
    """Resolve a public one-model route before crossing the Ollama boundary."""
    tag = selected_model
    if selected_model.startswith("farm/"):
        from farm import config
        from li.operator_catalog import all_operator_choices

        choice = next(
            (
                item
                for item in all_operator_choices(config.RESULTS_DIR)
                if item.route == selected_model
            ),
            None,
        )
        if choice is None or not choice.available or len(choice.tags) != 1:
            raise ValueError("local task route does not resolve to one available model")
        tag = choice.tags[0]
    return LocalClient(tag, num_ctx=context)


class LocalRecipeAdapter:
    """Run one authorized task with the real sandbox, tools, and agent loop."""

    def __init__(
        self,
        *,
        state_root: str | Path | None = None,
        agent_factory: Callable = _default_agent_factory,
    ):
        self.state_root = Path(state_root) if state_root is not None else None
        self.agent_factory = agent_factory

    async def run(self, task: dict, project: str | Path) -> LocalExecutionResult:
        task_id = task.get("id")
        if not isinstance(task_id, str) or _TASK_ID.fullmatch(task_id) is None:
            raise ValueError("task id must be an authorized identifier")
        root = Path(project).resolve()
        if root != Path(task.get("root", project)).resolve():
            raise ValueError("execution root differs from the authorized task root")
        capabilities = frozenset(task.get("capabilities", ()))
        state_root = self.state_root or root.parent / ".li-task-state"
        audit_path = state_root / task_id / "audit.jsonl"
        sandbox = Sandbox(
            root,
            audit_path,
            allow_write="write" in capabilities,
            allow_shell=False,
        )
        checkpoint_id = sandbox.checkpoint("authorized-task-start")
        schemas = tools_for(allow_write="write" in capabilities, allow_shell=False)
        if "test" not in capabilities:
            schemas = [
                schema
                for schema in schemas
                if schema.get("function", {}).get("name") != "run_pytest"
            ]
        agent = self.agent_factory(DEFAULT_MODEL, DEFAULT_CONTEXT)
        system = (
            "You are executing one explicit authorized local task. Use only the supplied "
            "workspace tools and finish with a concise worker claim. Do not use network or shell."
        )
        objective = str(task.get("objective", "")).strip()
        answer, stats, _transcript = await agent.agent_loop(
            system, objective, sandbox, tools=schemas
        )
        errors = tuple(str(error) for error in getattr(stats, "errors", ()) if error)
        status = "partial" if errors else "completed"
        model = getattr(agent, "tag", None) or getattr(
            agent, "model_key", DEFAULT_MODEL
        )
        observed_context = getattr(agent, "actual_ctx", None)
        context = (
            observed_context
            if type(observed_context) is int
            else int(getattr(agent, "num_ctx", DEFAULT_CONTEXT))
        )
        evidence = {
            "audit_path": str(audit_path),
            "checkpoint_id": checkpoint_id,
            "worker_status": status,
            "worker_errors": list(errors),
        }
        return LocalExecutionResult(
            status,
            answer,
            tuple(sorted(sandbox.touched)),
            str(model),
            context,
            evidence,
            errors,
        )


__all__ = ["LocalExecutionResult", "LocalRecipeAdapter"]
