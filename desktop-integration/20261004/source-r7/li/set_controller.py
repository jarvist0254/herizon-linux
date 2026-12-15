"""Tournament-safe lifecycle controller for explicitly named local model sets."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Protocol

from li.model_sets import ModelSet


class PowerPort(Protocol):
    def down(self, models: tuple[str, ...] = ()) -> dict: ...
    def up(self, model: str, *, num_ctx: int) -> dict: ...


@dataclass(frozen=True)
class LoadReceipt:
    set_id: str
    loaded: tuple[str, ...]


@dataclass(frozen=True)
class UnloadReceipt:
    unloaded: tuple[str, ...]


class SetController:
    def __init__(self, sets: Mapping[str, ModelSet], *, power: PowerPort,
                 runner_pids: Callable[[], list[str]], active_tags: tuple[str, ...] = ()):
        self._sets = dict(sets)
        self._power = power
        self._runner_pids = runner_pids
        self._active_tags = tuple(active_tags)

    def load(self, set_id: str, *, force: bool = False) -> LoadReceipt:
        if set_id not in self._sets:
            raise KeyError(f"unknown model set: {set_id}")
        pids = self._runner_pids()
        if pids and not force:
            raise RuntimeError("tournament is live; model-set load refused")
        selected = self._sets[set_id]
        result = self._power.down(self._active_tags)
        if result.get("still_requested", result.get("still_loaded", [])):
            raise RuntimeError("previous managed set did not unload")
        loaded: list[str] = []
        for tag in selected.tags:
            result = self._power.up(tag, num_ctx=selected.num_ctx)
            if not result.get("ok"):
                raise RuntimeError(f"model did not remain resident: {tag}")
            loaded.append(tag)
        self._active_tags = tuple(loaded)
        return LoadReceipt(set_id=selected.id, loaded=tuple(loaded))

    def unload(self, *, force: bool = False) -> UnloadReceipt:
        if self._runner_pids() and not force:
            raise RuntimeError("tournament is live; model-set unload refused")
        requested = self._active_tags
        result = self._power.down(requested)
        if result.get("still_requested", result.get("still_loaded", [])):
            raise RuntimeError("managed model set did not unload")
        self._active_tags = ()
        return UnloadReceipt(unloaded=requested)
