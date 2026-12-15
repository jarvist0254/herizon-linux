"""Immutable contracts for deterministic task routing and inert handoffs."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

UNKNOWN = "UNKNOWN"
NOT_CHECKED = "NOT_CHECKED"
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _tuple_of_strings(value: object, name: str) -> tuple[str, ...]:
    if isinstance(value, str):
        raise ValueError(f"{name} must be an iterable of strings")
    try:
        result = tuple(value)
    except TypeError as error:
        raise ValueError(f"{name} must be an iterable of strings") from error
    if not all(isinstance(item, str) for item in result):
        raise ValueError(f"{name} must contain only strings")
    return result


@dataclass(frozen=True)
class RouteDecision:
    route: str
    reason: str
    access_mode: str
    provider_model: str = UNKNOWN
    usage: str = NOT_CHECKED
    quota: str = NOT_CHECKED
    operator_steps: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        scalars = (
            self.route,
            self.reason,
            self.access_mode,
            self.provider_model,
            self.usage,
            self.quota,
        )
        if not all(isinstance(value, str) for value in scalars):
            raise ValueError("route decision scalar fields must be strings")
        object.__setattr__(
            self,
            "operator_steps",
            _tuple_of_strings(self.operator_steps, "operator_steps"),
        )
        object.__setattr__(
            self, "capabilities", _tuple_of_strings(self.capabilities, "capabilities")
        )


@dataclass(frozen=True)
class AdapterResult:
    status: str
    provider: str
    route: str
    reason: str
    access_mode: str
    provider_model: str = UNKNOWN
    usage: str = NOT_CHECKED
    quota: str = NOT_CHECKED
    operator_steps: tuple[str, ...] = ()
    invoked: bool = False
    completed: bool = False
    handoff_path: Path | None = None
    handoff_digest: str | None = None
    artifact_hashes: Mapping[str, str] = field(default_factory=dict)
    concerns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        scalars = (
            self.status,
            self.provider,
            self.route,
            self.reason,
            self.access_mode,
            self.provider_model,
            self.usage,
            self.quota,
        )
        if not all(isinstance(value, str) for value in scalars):
            raise ValueError("adapter result scalar fields must be strings")
        if type(self.invoked) is not bool or type(self.completed) is not bool:
            raise ValueError("invoked and completed must be bool")
        if self.handoff_path is not None and not isinstance(self.handoff_path, Path):
            raise ValueError("handoff_path must be Path or None")
        if self.handoff_digest is not None and (
            not isinstance(self.handoff_digest, str)
            or not _DIGEST.fullmatch(self.handoff_digest)
        ):
            raise ValueError("handoff_digest must be a SHA-256 digest or None")
        object.__setattr__(
            self,
            "operator_steps",
            _tuple_of_strings(self.operator_steps, "operator_steps"),
        )
        object.__setattr__(
            self, "concerns", _tuple_of_strings(self.concerns, "concerns")
        )
        if not isinstance(self.artifact_hashes, Mapping):
            raise ValueError("artifact_hashes must be a mapping")
        hashes: dict[str, str] = {}
        for name, digest in self.artifact_hashes.items():
            if (
                not isinstance(name, str)
                or not isinstance(digest, str)
                or not _DIGEST.fullmatch(digest)
            ):
                raise ValueError("artifact hashes must map strings to SHA-256 digests")
            hashes[name] = digest
        object.__setattr__(self, "artifact_hashes", MappingProxyType(hashes))
