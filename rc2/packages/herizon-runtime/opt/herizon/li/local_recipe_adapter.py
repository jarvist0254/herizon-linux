"""Adapter from durable authorized tasks to the existing local tool loop."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from types import MappingProxyType
from typing import Callable, Mapping

from li.local_runtime.client import LocalRuntimeUnconfigured, UNCONFIGURED_REASON
from li.local_runtime.sandbox import Sandbox
from li.local_runtime.tools import tools_for
from li.os_assistance_preferences import private_directory


DEFAULT_MODEL = "UNCONFIGURED"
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


def _default_agent_factory(_selected_model: str, _context: int):
    """Refuse until an accepted OS general tool-call inference contract is supplied."""
    raise LocalRuntimeUnconfigured(UNCONFIGURED_REASON)


def _state_root(explicit: Path | None) -> Path:
    if explicit is not None:
        selected = explicit
    elif os.environ.get('HERIZON_STATE'):
        selected = Path(os.environ['HERIZON_STATE']) / 'work-runtime' / 'local'
    else:
        home = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state')
        selected = home / 'herizon' / 'work-runtime' / 'local'
    if not selected.is_absolute():
        raise ValueError('Local runtime state must be an absolute private OS state path')
    return selected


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

    @property
    def available(self) -> bool:
        """Only an explicitly supplied callable enables the existing local loop."""
        return callable(self.agent_factory) and self.agent_factory is not _default_agent_factory

    async def run(self, task: dict, project: str | Path) -> LocalExecutionResult:
        task_id = task.get("id")
        if not isinstance(task_id, str) or _TASK_ID.fullmatch(task_id) is None:
            raise ValueError("task id must be an authorized identifier")
        root = Path(project).resolve()
        if root != Path(task.get("root", project)).resolve():
            raise ValueError("execution root differs from the authorized task root")
        capabilities = frozenset(task.get("capabilities", ()))
        agent = self.agent_factory(DEFAULT_MODEL, DEFAULT_CONTEXT)
        state_root = _state_root(self.state_root)
        audit_path = state_root / task_id / "audit.jsonl"
        with private_directory(audit_path.parent):
            pass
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
