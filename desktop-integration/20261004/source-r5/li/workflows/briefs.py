"""Requested/scheduled briefs with a required transcript and honest gaps."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BriefRequest:
    kind: str  # "requested" | "scheduled"
    include_factory: bool = False
    include_metrics: bool = False


def compose_brief(request: BriefRequest) -> dict:
    if request.kind not in {"requested", "scheduled"}:
        raise ValueError("brief kind must be requested or scheduled")
    factory = {
        "state": "NOT_CHECKED",
        "reason": "Live Factory observation is not claimed by this local brief scaffold.",
    }
    metrics = {
        "state": "not_connected",
        "reason": "No advertising or revenue source is connected.",
    }
    return {
        "kind": request.kind,
        "transcript_required": True,
        "local_readiness": "local_brief_scaffold",
        "factory": factory if request.include_factory else {"state": "omitted"},
        "metrics": metrics if request.include_metrics else {"state": "omitted"},
        "quiet_hours_honored": True,
    }
