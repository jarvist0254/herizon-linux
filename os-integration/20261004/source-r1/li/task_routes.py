"""Deterministic routes that keep personal subscriptions operator-mediated."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from li.task_contracts import NOT_CHECKED, UNKNOWN, RouteDecision


_KNOWN_ROUTES = frozenset(("auto", "local", "factory", "qwen", "gemini"))
_UNAVAILABLE = frozenset(("unavailable", "disabled", "failed", "fail", "offline"))
_OPERATOR_STEPS = {
    "qwen": (
        "Open the Qwen interactive client yourself.",
        "Confirm the personal subscription session yourself.",
        "Review artifacts before importing a contribution.",
    ),
    "gemini": (
        "Open the Gemini interactive client yourself.",
        "Confirm the personal OAuth session yourself.",
        "Review artifacts before importing a contribution.",
    ),
}


def _snapshot(providers: Mapping[str, Any], provider: str) -> Mapping[str, Any]:
    value = providers.get(provider, {})
    return value if isinstance(value, Mapping) else {}


def _value(snapshot: Mapping[str, Any], name: str, fallback: str) -> str:
    value = snapshot.get(name, fallback)
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _requested(capabilities: Iterable[str]) -> tuple[str, ...]:
    if isinstance(capabilities, str):
        raise ValueError("capabilities must be an iterable of strings")
    values = tuple(capabilities)
    if not all(isinstance(item, str) and item for item in values):
        raise ValueError("capabilities must contain nonempty strings")
    return tuple(dict.fromkeys(values))


def _unavailable(
    route: str, reason: str, capabilities: tuple[str, ...], snapshot: Mapping[str, Any]
) -> RouteDecision:
    return RouteDecision(
        route,
        reason,
        "unavailable",
        _value(snapshot, "model", UNKNOWN),
        _value(snapshot, "usage", NOT_CHECKED),
        _value(snapshot, "quota", NOT_CHECKED),
        (),
        capabilities,
    )


def _eligible(
    route: str, capabilities: tuple[str, ...], snapshot: Mapping[str, Any]
) -> RouteDecision | None:
    status = _value(snapshot, "status", NOT_CHECKED).lower()
    if status in _UNAVAILABLE:
        return _unavailable(
            route,
            f"{route} is explicitly unavailable in the provider snapshot.",
            capabilities,
            snapshot,
        )
    if "capabilities" in snapshot:
        supplied = snapshot["capabilities"]
        if (
            isinstance(supplied, str)
            or not isinstance(supplied, Iterable)
            or not all(isinstance(item, str) for item in supplied)
        ):
            return _unavailable(
                route,
                f"{route} capability snapshot is malformed.",
                capabilities,
                snapshot,
            )
        if not set(capabilities).issubset(set(supplied)):
            return _unavailable(
                route,
                f"{route} lacks required task capabilities.",
                capabilities,
                snapshot,
            )
    return None


def choose_route(
    *, route_hint: str, capabilities: Iterable[str], providers: Mapping[str, Any]
) -> RouteDecision:
    """Select only snapshot-supported local/factory work or an inert operator handoff."""
    if (
        not isinstance(route_hint, str)
        or route_hint.strip().lower() not in _KNOWN_ROUTES
    ):
        raise ValueError("route_hint must be auto, local, factory, qwen, or gemini")
    if not isinstance(providers, Mapping):
        raise ValueError("providers must be a mapping")
    requested, required = route_hint.strip().lower(), _requested(capabilities)
    if requested in _OPERATOR_STEPS:
        snapshot = _snapshot(providers, requested)
        return RouteDecision(
            requested,
            f"{requested.title()} personal access is operator-mediated; backend CLI, auth-cache, and paid API fallback are prohibited.",
            "operator_required",
            _value(snapshot, "model", UNKNOWN),
            _value(snapshot, "usage", NOT_CHECKED),
            _value(snapshot, "quota", NOT_CHECKED),
            _OPERATOR_STEPS[requested],
            required,
        )
    route = "local" if requested == "auto" else requested
    snapshot = _snapshot(providers, route)
    if route == "factory" and "factory" not in required:
        return _unavailable(
            route, "Factory route requires the factory capability.", required, snapshot
        )
    refusal = _eligible(route, required, snapshot)
    if refusal:
        return refusal
    reason = (
        "Local route selected because personal subscription providers are not autonomous; subscription status remains NOT_CHECKED."
        if requested == "auto"
        else f"{route.title()} route selected from the supplied capability snapshot."
    )
    return RouteDecision(
        route,
        reason,
        "autonomous",
        _value(snapshot, "model", UNKNOWN),
        _value(snapshot, "usage", NOT_CHECKED),
        _value(snapshot, "quota", NOT_CHECKED),
        (),
        required,
    )
