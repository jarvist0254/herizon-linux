"""Pure, evidence-limited route selection for ``farm/auto``.

The gateway supplies live facts; this module never loads a model, reads GPU
state, or changes the selected current-tournament configuration.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
import json
import re
from typing import Any, Iterable, Mapping


TASK_TYPES = (
    "ordinary_question", "file_lookup", "project_understanding", "read_only_audit", "coding",
    "debugging", "testing", "refactoring", "file_creation", "file_amendment",
)
_CAPABILITIES = {
    "ordinary_question": ("completion",), "file_lookup": ("completion", "read"),
    "project_understanding": ("completion", "read"), "read_only_audit": ("completion", "read", "review"),
    "coding": ("completion", "read", "write"), "debugging": ("completion", "read", "write", "test"),
    "testing": ("completion", "read", "test"), "refactoring": ("completion", "read", "write", "test"),
    "file_creation": ("completion", "read", "write"), "file_amendment": ("completion", "read", "write", "test"),
}
_FLAGS = {
    task: ("read" in caps, "write" in caps, "test" in caps, "review" in caps)
    for task, caps in _CAPABILITIES.items()
}
_EVIDENCE = {"experimental": 0, "retained": 1, "weak": 2, "measured": 3, "sealed": 4, "policy": 4}
_FALLBACK_FAILURES = frozenset({"unavailable", "capacity", "vram", "timeout", "invalid_tool", "failed_verification"})


@dataclass(frozen=True)
class TaskProfile:
    task_type: str
    required_capabilities: tuple[str, ...]
    estimated_context_tokens: int | None
    needs_tools: bool
    needs_write: bool
    needs_test: bool
    needs_review: bool
    confidence: float
    classifier_reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RuntimeRouteFacts:
    route: str
    available: bool | None = None
    resident: bool | None = None
    installed: bool | None = None
    free_vram_mib: int | None = None
    required_vram_mib: int | None = None
    cold_load_seconds: float | None = None
    generation_seconds: float | None = None
    context_tokens: int | None = None
    health: str | None = None
    sources: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RouteDecision:
    requested_route: str
    selected_route: str | None
    selected_name: str | None
    tags: tuple[str, ...]
    roles: tuple[str, ...]
    topology: str | None
    evidence_level: str | None
    profile: TaskProfile
    candidate_scores: tuple[dict[str, Any], ...]
    rejections: tuple[dict[str, Any], ...]
    reason: str
    confidence: float
    expected_cold_seconds: float | None
    expected_generation_seconds: float | None
    expected_total_seconds: float | None
    context_tokens: int | None
    residency: str
    vram: dict[str, int | None]
    attempt: int = 1
    fallback_history: tuple[dict[str, str], ...] = field(default_factory=tuple)
    fact_sources: dict[str, str] = field(default_factory=dict)

    def public_metadata(self) -> dict[str, Any]:
        return {
            "requested_route": self.requested_route, "selected_route": self.selected_route,
            "selected_name": self.selected_name, "tags": list(self.tags), "roles": list(self.roles),
            "topology": self.topology, "evidence_level": self.evidence_level,
            "task_profile": self.profile.as_dict(), "candidate_scores": list(self.candidate_scores),
            "rejections": list(self.rejections), "reason": self.reason, "confidence": self.confidence,
            "expected_cold_seconds": self.expected_cold_seconds,
            "expected_generation_seconds": self.expected_generation_seconds,
            "expected_total_seconds": self.expected_total_seconds, "context_tokens": self.context_tokens,
            "residency": self.residency, "vram": dict(self.vram), "attempt": self.attempt,
            "fallback_history": list(self.fallback_history),
            "fact_sources": dict(self.fact_sources),
            # Stable fields for sources which have nothing to report on a turn.
            "retrieval_sources": [], "files": [], "verification": [],
        }


def classify_request(text: str, metadata: Mapping[str, Any] | None = None) -> TaskProfile:
    """Classify a request without side effects; valid metadata is authoritative."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    metadata = metadata or {}
    if not isinstance(metadata, Mapping):
        raise ValueError("metadata must be an object")
    explicit = metadata.get("task_type")
    if explicit is not None:
        if explicit not in TASK_TYPES:
            raise ValueError("task_type must be one of the supported task types")
        task_type, reasons, confidence = explicit, ("metadata.task_type",), 1.0
    else:
        lowered = text.casefold()
        # Mutation precedes audit so "amend ... then audit" never becomes read-only.
        rules = (
            ("file_amendment", r"\b(amend|modify|edit|replace|change|update)\b"),
            ("file_creation", r"\b(create|new file|write a file|add file)\b"),
            ("debugging", r"\b(debug|bug|error|traceback|fix failing)\b"),
            ("testing", r"\b(pytest|test suite|run tests?|unit tests?)\b"),
            ("refactoring", r"\b(refactor|rename|extract method)\b"),
            ("read_only_audit", r"\b(audit|read-only|review)\b"),
            ("file_lookup", r"\b(find|locate|search)\b.{0,40}\b(file|config|path|where)\b"),
            ("project_understanding", r"\b(repository|repo|project|architecture|codebase)\b"),
            ("coding", r"\b(implement|code|function|class)\b"),
        )
        task_type = "ordinary_question"
        for candidate, pattern in rules:
            if re.search(pattern, lowered):
                task_type = candidate
                break
        reasons, confidence = (f"heuristic.{task_type}",), 0.65 if task_type != "ordinary_question" else 0.4
    context = metadata.get("estimated_context_tokens")
    if context is not None and (not isinstance(context, int) or isinstance(context, bool) or context < 0):
        raise ValueError("estimated_context_tokens must be a non-negative integer")
    capabilities = set(_CAPABILITIES[task_type])
    # Metadata is an authoritative request contract. Apply it once to the
    # effective capability set, then derive every public flag from that set.
    for field_name, capability in (("needs_tools", "read"), ("needs_write", "write"),
                                   ("needs_test", "test"), ("needs_review", "review")):
        if field_name not in metadata:
            continue
        enabled = metadata[field_name]
        if not isinstance(enabled, bool):
            raise ValueError(f"{field_name} must be a boolean")
        if enabled:
            capabilities.add(capability)
        else:
            capabilities.discard(capability)
    capabilities.add("completion")
    tools, write, test, review = ("read" in capabilities, "write" in capabilities,
                                  "test" in capabilities, "review" in capabilities)
    return TaskProfile(task_type, tuple(sorted(capabilities)), context, tools, write, test, review, confidence, reasons)


def load_policy(policy: Mapping[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(policy, (str, Path)):
        policy = json.loads(Path(policy).read_text(encoding="utf-8"))
    if not isinstance(policy, Mapping):
        raise ValueError("smart routing policy must be an object")
    if policy.get("schema_version") != 1:
        raise ValueError("smart routing policy schema_version must be 1")
    task_types = policy.get("task_types")
    if not isinstance(task_types, Mapping) or set(task_types) != set(TASK_TYPES):
        raise ValueError("smart routing policy must contain exactly the required task types")

    def string_list(value: Any, label: str) -> list[str]:
        if (not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value)
                or len(set(value)) != len(value)):
            raise ValueError(f"smart routing policy {label} must be a nonempty unique string list")
        return value

    candidate_routes: set[str] = set()
    for task_type in TASK_TYPES:
        entry = task_types[task_type]
        if not isinstance(entry, Mapping):
            raise ValueError(f"smart routing policy {task_type} must be an object")
        candidate_routes.update(string_list(entry.get("candidates"), "candidates"))
        string_list(entry.get("required_capabilities"), "required_capabilities")

    threshold = policy.get("evidence_threshold")
    if not isinstance(threshold, Mapping) or threshold.get("minimum_evidence_level") not in _EVIDENCE:
        raise ValueError("smart routing policy evidence_threshold is invalid")
    exclusions = threshold.get("exclude_groups")
    if (not isinstance(exclusions, list) or not all(isinstance(item, str) and item for item in exclusions)
            or len(set(exclusions)) != len(exclusions) or "experimental" not in exclusions):
        raise ValueError("smart routing policy exclude_groups must include experimental")
    if threshold.get("exclude_manual_only") is not True:
        raise ValueError("smart routing policy exclude_manual_only must be true")

    route_facts = policy.get("route_facts")
    if not isinstance(route_facts, Mapping):
        raise ValueError("smart routing policy route_facts must be an object")
    fact_types = {"context_tokens": "integer", "required_vram_mib": "integer",
                  "cold_load_seconds": "number", "generation_seconds": "number"}
    for route in candidate_routes:
        facts = route_facts.get(route)
        if not isinstance(facts, Mapping):
            raise ValueError(f"smart routing policy route_facts missing {route}")
        for name, kind in fact_types.items():
            item = facts.get(name)
            if not isinstance(item, Mapping) or set(item) != {"value", "source"}:
                raise ValueError(f"smart routing policy {name} must contain value and source")
            source = item.get("source")
            if not isinstance(source, str) or not source.strip():
                raise ValueError(f"smart routing policy {name} source must be a nonempty string")
            value = item.get("value")
            valid = value is None or (isinstance(value, int) and not isinstance(value, bool))
            if kind == "number":
                valid = value is None or (isinstance(value, (int, float)) and not isinstance(value, bool))
            if not valid:
                raise ValueError(f"smart routing policy {name} value has wrong type")

    fallback = policy.get("fallback")
    if not isinstance(fallback, Mapping) or fallback.get("max_attempts") != 2:
        raise ValueError("smart routing policy fallback max_attempts must be 2")
    if fallback.get("only_requested_route") != "farm/auto":
        raise ValueError("smart routing policy fallback only_requested_route must be farm/auto")
    return dict(policy)


def _fact(route: str, runtime: Mapping[str, RuntimeRouteFacts | Mapping[str, Any]]) -> RuntimeRouteFacts:
    value = runtime.get(route)
    if isinstance(value, RuntimeRouteFacts):
        return value
    return RuntimeRouteFacts(route, **dict(value or {}))


def _choice_value(choice: Any, name: str, default: Any = None) -> Any:
    return getattr(choice, name, default)


def select_route(profile: TaskProfile, choices: Iterable[Any], runtime: Mapping[str, RuntimeRouteFacts | Mapping[str, Any]],
                 policy: Mapping[str, Any] | str | Path, *, requested_route: str = "farm/auto",
                 attempted_routes: Iterable[str] = ()) -> RouteDecision:
    policy_data = load_policy(policy)
    task_policy = policy_data["task_types"].get(profile.task_type)
    if not isinstance(task_policy, Mapping):
        raise ValueError(f"policy has no route for {profile.task_type}")
    threshold = str(policy_data.get("evidence_threshold", {}).get("minimum_evidence_level", "weak"))
    required = set(task_policy.get("required_capabilities", profile.required_capabilities)) | set(profile.required_capabilities)
    candidate_order = list(task_policy.get("candidates", ()))
    by_route = {_choice_value(choice, "route"): choice for choice in choices}
    attempted = set(attempted_routes)
    scores: list[dict[str, Any]] = []
    rejections: list[dict[str, Any]] = []
    qualified: list[tuple[tuple[Any, ...], Any, RuntimeRouteFacts, dict[str, Any]]] = []
    # Record policy candidates first, then filtered catalog choices for auditable exclusions.
    inspect_routes = candidate_order + [route for route in by_route if route not in candidate_order]
    for order, route in enumerate(inspect_routes):
        choice = by_route.get(route)
        reasons: list[str] = []
        if choice is None:
            reasons.append("not_in_catalog")
            fact = _fact(route, runtime)
        else:
            fact = _fact(route, runtime)
            evidence = str(_choice_value(choice, "evidence_level", "experimental"))
            if route not in candidate_order:
                reasons.append("not_policy_candidate")
            if _choice_value(choice, "group") != "primary":
                reasons.append("non_primary")
            if bool(_choice_value(choice, "manual_only")):
                reasons.append("manual_only")
            if _EVIDENCE.get(evidence, -1) < _EVIDENCE.get(threshold, 2):
                reasons.append("evidence_below_threshold")
            if not required.issubset(set(_choice_value(choice, "capabilities", ()) )):
                reasons.append("missing_capability")
            if _choice_value(choice, "available", True) is False or fact.available is False or fact.installed is False:
                reasons.append("unavailable")
            context = fact.context_tokens if fact.context_tokens is not None else _choice_value(choice, "num_ctx")
            if profile.estimated_context_tokens is not None:
                if context is None:
                    reasons.append("context_unknown")
                elif context < profile.estimated_context_tokens:
                    reasons.append("context_too_small")
            if fact.free_vram_mib is not None and fact.required_vram_mib is not None and fact.required_vram_mib > fact.free_vram_mib:
                reasons.append("insufficient_vram")
            if route in attempted:
                reasons.append("already_attempted")
        # Residency is an observed state, not an estimate: no load is needed
        # even when historic cold-load timing is unavailable.
        cold = 0.0 if fact.resident else fact.cold_load_seconds
        cost_known = cold is not None and fact.generation_seconds is not None
        total = (cold + fact.generation_seconds) if cold is not None and fact.generation_seconds is not None else None
        score = {"route": route, "expected_cold_seconds": cold, "expected_generation_seconds": fact.generation_seconds,
                 "expected_total_seconds": total, "cost_known": cost_known, "reasons": list(reasons)}
        scores.append(score)
        if reasons:
            rejections.append({"route": route, "reasons": list(reasons)})
        else:
            qualified.append(((0 if cost_known else 1, total if total is not None else float("inf"), order, route), choice, fact, score))
    if not qualified:
        return RouteDecision(requested_route, None, None, (), (), None, None, profile, tuple(scores), tuple(rejections),
                             "no_qualified_route", 0.0, None, None, None, None, "unknown", {}, 1)
    _rank, choice, fact, score = min(qualified, key=lambda item: item[0])
    return RouteDecision(requested_route, _choice_value(choice, "route"), _choice_value(choice, "display_name"),
                         tuple(_choice_value(choice, "tags", ())), tuple(_choice_value(choice, "roles", ())),
                         " + ".join(tuple(_choice_value(choice, "roles", ()))) or "single_model",
                         _choice_value(choice, "evidence_level"), profile,
                         tuple(scores), tuple(rejections), "qualified_lowest_expected_complete_time", profile.confidence,
                         score["expected_cold_seconds"], score["expected_generation_seconds"], score["expected_total_seconds"],
                         fact.context_tokens if fact.context_tokens is not None else _choice_value(choice, "num_ctx"),
                         "resident" if fact.resident else "cold_or_unknown",
                         {"free_mib": fact.free_vram_mib, "required_mib": fact.required_vram_mib}, 1,
                         (), dict(fact.sources))


def fallback_for(decision: RouteDecision, failure: str | Mapping[str, Any], choices: Iterable[Any],
                 runtime: Mapping[str, RuntimeRouteFacts | Mapping[str, Any]], policy: Mapping[str, Any] | str | Path) -> RouteDecision | None:
    """Return at most one next primary route; cancellation and programmer errors never retry."""
    if isinstance(failure, Mapping):
        failure_kind = str(failure.get("kind", ""))
        requested_route = str(failure.get("requested_route", decision.requested_route))
    else:
        failure_kind, requested_route = failure, decision.requested_route
    if requested_route != "farm/auto" or decision.attempt != 1 or failure_kind not in _FALLBACK_FAILURES:
        return None
    next_decision = select_route(decision.profile, choices, runtime, policy, requested_route=requested_route,
                                 attempted_routes=(decision.selected_route,) if decision.selected_route else ())
    if next_decision.selected_route is None:
        return None
    return RouteDecision(**{**next_decision.__dict__, "attempt": 2,
                            "fallback_history": ({"route": str(decision.selected_route), "failure_kind": failure_kind},)})
