"""Capacity-gated recipe profiles built exclusively from current measurements."""
from __future__ import annotations

import hashlib
import json


CONTEXTS_DESC = (32768, 16384, 8192, 4096)
DEFAULT_BUDGET_MIB = 13_700


def _resident_ids(selection: dict, footprints: dict, size_class: str) -> list[str]:
    candidates = footprints.get("candidates", {})
    return sorted(
        entry["repo_id"]
        for entry in selection.get("admitted", [])
        if entry.get("size_class") == size_class
        and candidates.get(entry["repo_id"], {}).get("resident_admitted") is True
    )


def _seat_cost(footprints: dict, candidate_id: str, context: int) -> int | None:
    observation = (footprints.get("candidates", {}).get(candidate_id, {})
                   .get("by_context", {}).get(str(context)))
    if not observation or observation.get("status") != "OK":
        return None
    static = observation.get("static_vram_mib")
    activation = observation.get("activation_mib")
    if static is None or activation is None:
        return None
    return int(static) + int(activation)


def _peak_for(residency: str, costs: list[int]) -> int:
    if residency == "sequential":
        return max(costs)
    if residency == "hybrid":
        return costs[0] + max(costs[1:])
    return sum(costs)


def _profile(profile_id: str, kind: str, slots: dict[str, str], residency: str,
             footprints: dict, budget_mib: int) -> dict:
    for context in CONTEXTS_DESC:
        costs = [_seat_cost(footprints, candidate, context) for candidate in slots.values()]
        if any(cost is None for cost in costs):
            continue
        peak = _peak_for(residency, [int(cost) for cost in costs])
        if peak <= budget_mib:
            return {
                "id": profile_id,
                "kind": kind,
                "status": "ready",
                "slots": slots,
                "residency": residency,
                "context": context,
                "peak_mib": peak,
                "budget_mib": budget_mib,
            }
    return {
        "id": profile_id,
        "kind": kind,
        "status": "excluded",
        "exclude_reason": f"measured_capacity_exceeds_{budget_mib}_mib_or_context_unavailable",
    }


def _required_slots(profile_id: str, kind: str, required: int, actual: list[str],
                    size_class: str) -> dict | None:
    if len(actual) >= required:
        return None
    return {
        "id": profile_id,
        "kind": kind,
        "status": "excluded",
        "exclude_reason": f"requires_{required}_distinct_resident_{size_class.lower()}_candidates; found_{len(actual)}",
    }


def build_profiles(selection: dict, footprints: dict, *, budget_mib: int = DEFAULT_BUDGET_MIB) -> dict:
    """Build every required recipe or record why its exact layout cannot run."""
    smalls = _resident_ids(selection, footprints, "4B")
    sevens = _resident_ids(selection, footprints, "7B")
    profiles: list[dict] = []

    for entry in sorted(selection.get("admitted", []), key=lambda item: item["repo_id"]):
        candidate_id = entry["repo_id"]
        candidate = footprints.get("candidates", {}).get(candidate_id, {})
        if candidate.get("resident_admitted") is not True:
            profiles.append({
                "id": f"single::{candidate_id}", "kind": "single", "status": "excluded",
                "exclude_reason": candidate.get("resident_reason", "missing_footprint_receipt"),
            })
            continue
        profiles.append(_profile(f"single::{candidate_id}", "single", {"worker": candidate_id},
                                 "single", footprints, budget_mib))

    missing = _required_slots("parallel_3x4b", "3x4b", 3, smalls, "4B")
    profiles.append(missing or _profile(
        "parallel_3x4b", "3x4b",
        {"planner": smalls[0], "coder": smalls[1], "reviewer": smalls[2]},
        "concurrent", footprints, budget_mib,
    ))

    missing = _required_slots("parallel_2x7b", "2x7b", 2, sevens, "7B")
    profiles.append(missing or _profile(
        "parallel_2x7b", "2x7b", {"builder": sevens[0], "critic": sevens[1]},
        "concurrent", footprints, budget_mib,
    ))

    missing_small = _required_slots("parallel_7b_4b_4b", "7b_4b_4b", 2, smalls, "4B")
    missing_seven = _required_slots("parallel_7b_4b_4b", "7b_4b_4b", 1, sevens, "7B")
    trio_slots = ({"router": smalls[0], "worker": sevens[0], "coder": smalls[1]}
                  if not missing_small and not missing_seven else None)
    profiles.append(missing_small or missing_seven or _profile(
        "parallel_7b_4b_4b", "7b_4b_4b", trio_slots, "concurrent", footprints, budget_mib,
    ))
    profiles.append(missing_small or missing_seven or _profile(
        "sequential_7b_4b_4b", "sequential", trio_slots, "sequential", footprints, budget_mib,
    ))
    profiles.append(missing_small or missing_seven or _profile(
        "hybrid_7b_4b_4b", "hybrid", trio_slots, "hybrid", footprints, budget_mib,
    ))

    missing = _required_slots("tdr_single_7b", "tdr", 1, sevens, "7B")
    profiles.append(missing or _profile(
        "tdr_single_7b", "tdr", {"repairer": sevens[0]}, "single", footprints, budget_mib,
    ))

    return {
        "schema_version": 1,
        "selection_manifest_hash": footprints.get("selection_manifest_hash"),
        "budget_mib": budget_mib,
        "profiles": profiles,
    }


def _json_hash(payload: object) -> str:
    return "sha256:" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def build_combined_footprints(sources: list[tuple[str, dict]]) -> dict:
    """Merge tier-isolated footprint receipts under a new immutable identity."""
    by_tier: dict[str, dict] = {}
    for tier, footprints in sources:
        if tier in by_tier:
            raise ValueError(f"duplicate policy tier: {tier}")
        source_hash = footprints.get("selection_manifest_hash")
        if not isinstance(source_hash, str) or not source_hash:
            raise ValueError(f"missing selection manifest hash for {tier}")
        by_tier[tier] = footprints

    input_manifest_hashes = [
        {"policy_tier": tier, "selection_manifest_hash": footprints["selection_manifest_hash"]}
        for tier, footprints in sorted(by_tier.items())
    ]
    combined_hash = _json_hash(input_manifest_hashes)
    candidates: dict[str, dict] = {}
    for tier, footprints in sorted(by_tier.items()):
        for candidate_id, candidate in (footprints.get("candidates") or {}).items():
            if candidate_id in candidates:
                raise ValueError(f"duplicate footprint candidate: {candidate_id}")
            candidates[candidate_id] = {**candidate, "policy_tier": tier}
    return {
        "schema_version": 1,
        "input_manifest_hashes": input_manifest_hashes,
        "combined_manifest_hash": combined_hash,
        "selection_manifest_hash": combined_hash,
        "candidates": candidates,
    }


def build_combined_profiles(sources: list[tuple[str, dict, dict]],
                            *, budget_mib: int = DEFAULT_BUDGET_MIB) -> dict:
    """Build a fresh profile receipt from tier-isolated selection/footprint inputs.

    The source receipt hash is part of the combined identity, so a final
    tournament cannot accidentally pool a commercial-only run with a
    research-inclusive run.
    """
    by_tier: dict[str, tuple[dict, dict]] = {}
    for tier, selection, footprints in sources:
        if tier in by_tier:
            raise ValueError(f"duplicate policy tier: {tier}")
        source_hash = footprints.get("selection_manifest_hash")
        if not isinstance(source_hash, str) or not source_hash:
            raise ValueError(f"missing selection manifest hash for {tier}")
        by_tier[tier] = (selection, footprints)

    combined_footprints = build_combined_footprints([
        (tier, footprints) for tier, (_, footprints) in by_tier.items()
    ])
    input_manifest_hashes = combined_footprints["input_manifest_hashes"]
    combined_hash = combined_footprints["combined_manifest_hash"]
    merged_selection = {"admitted": []}
    merged_footprints = {"candidates": combined_footprints["candidates"]}
    tiers_by_candidate: dict[str, str] = {}
    for tier, (selection, footprints) in sorted(by_tier.items()):
        for entry in selection.get("admitted", []):
            candidate_id = entry["repo_id"]
            if candidate_id in tiers_by_candidate:
                raise ValueError(f"candidate appears in multiple policy tiers: {candidate_id}")
            tiers_by_candidate[candidate_id] = tier
            merged_selection["admitted"].append({**entry, "policy_tier": tier})

    rendered = build_profiles(merged_selection, merged_footprints, budget_mib=budget_mib)
    for profile in rendered["profiles"]:
        if profile.get("status") == "ready":
            profile["slot_policy_tiers"] = {
                role: tiers_by_candidate[candidate_id]
                for role, candidate_id in profile["slots"].items()
            }
    rendered.update({
        "schema_version": 2,
        "input_manifest_hashes": input_manifest_hashes,
        "combined_manifest_hash": combined_hash,
        "selection_manifest_hash": combined_hash,
    })
    return rendered
