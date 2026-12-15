"""Fresh-only profile tournament configuration and recipe adapter."""
from __future__ import annotations

import json
import os
from pathlib import Path


CURRENT_ARM_PREFIX = "current::"
CURRENT_CONFIG_ENV = "FARM_CURRENT_TOURNAMENT_CONFIG"


def _require_fresh_output(output: Path) -> None:
    if output.name == "tournament.jsonl":
        raise ValueError("historical tournament output path is forbidden")
    if not output.name.startswith(("current_model_", "final_model_", "absolute_model_")):
        raise ValueError("fresh tournament output must use a current_model_, final_model_, or absolute_model_ prefix")


def build_tournament_config(profiles: dict, footprints: dict, *, output: Path) -> dict:
    """Create a portable child-process configuration from fresh-only artifacts."""
    _require_fresh_output(output)
    manifest_hash = profiles.get("selection_manifest_hash")
    if not manifest_hash or manifest_hash != footprints.get("selection_manifest_hash"):
        raise ValueError("profile and footprint selection manifest hash must match")

    ready_profiles = [profile for profile in profiles.get("profiles", [])
                      if profile.get("status") == "ready"]
    aliases: dict[str, str] = {}
    candidates: dict[str, dict] = {}
    arm_rows: list[dict] = []
    rendered_profiles: list[dict] = []
    for profile in ready_profiles:
        for candidate_id in profile.get("slots", {}).values():
            candidate = footprints.get("candidates", {}).get(candidate_id)
            if not candidate or candidate.get("resident_admitted") is not True:
                raise ValueError(f"ready profile {profile['id']} references non-resident {candidate_id}")
            if candidate_id not in aliases:
                alias = f"current_{len(aliases)}"
                aliases[candidate_id] = alias
                candidates[alias] = {"source_id": candidate_id, **candidate}
        rendered = {**profile, "slots": {role: aliases[candidate] for role, candidate in profile["slots"].items()}}
        rendered_profiles.append(rendered)
        arm_rows.append({
            "id": CURRENT_ARM_PREFIX + profile["id"],
            "profile_id": profile["id"],
            "models": list(dict.fromkeys(rendered["slots"].values())),
        })
    return {
        "schema_version": 1,
        "selection_manifest_hash": manifest_hash,
        "profiles": rendered_profiles,
        "candidates": candidates,
        "arms": arm_rows,
    }


def read_current_tournament_config() -> dict:
    path = os.environ.get(CURRENT_CONFIG_ENV)
    if not path:
        raise RuntimeError(f"{CURRENT_CONFIG_ENV} is not set")
    payload = json.loads(Path(path).read_text())
    if not payload.get("selection_manifest_hash"):
        raise RuntimeError("current tournament configuration lacks a selection manifest hash")
    return payload


def register_current_arms(payload: dict) -> None:
    """Install profile-local specs and arm declarations in this process only."""
    from farm import config
    from farm.bench.runner import ARMS, ArmSpec

    for alias, candidate in payload["candidates"].items():
        contexts = candidate.get("by_context", {})
        baseline = contexts.get("4096") or next(iter(contexts.values()), {})
        high = contexts.get("32768") or baseline
        static_low = int(baseline.get("static_vram_mib") or 1)
        static_high = int(high.get("static_vram_mib") or static_low)
        slope = round((static_high - static_low) / 28, 3) if high is not baseline else 0.0
        config.MODELS[alias] = config.ModelSpec(
            key=alias, tag=candidate["tag"], tier="small", params_b=0.0,
            weights_mib=static_low, ctx_default=16384, tools=False,
            notes=f"Current fresh model: {candidate['source_id']}", kv_mib_per_1k=slope,
        )
    profile_by_id = {profile["id"]: profile for profile in payload["profiles"]}
    for arm in payload["arms"]:
        profile = profile_by_id[arm["profile_id"]]
        ARMS[arm["id"]] = ArmSpec(
            id=arm["id"], klass="CURRENT", layout=profile["kind"], topology=profile["id"],
            models=tuple(arm["models"]), residency=profile["residency"], sweep=False,
            tdr=profile["kind"] == "tdr", core=False, profile_id=profile["id"],
            selection_manifest_hash=payload["selection_manifest_hash"],
        )


def _premeasured_fit(profile: dict) -> dict:
    return {
        "mode": profile["residency"],
        "current_profile_id": profile["id"],
        "measured_peak_mib": profile["peak_mib"],
        "measured_budget_mib": profile["budget_mib"],
    }


def resolve_current_recipe(arm_id: str):
    """Create the real recipe matching a current profile in a spawned worker."""
    if not arm_id.startswith(CURRENT_ARM_PREFIX):
        raise ValueError(f"not a current profile arm: {arm_id}")
    payload = read_current_tournament_config()
    register_current_arms(payload)
    profile_id = arm_id.removeprefix(CURRENT_ARM_PREFIX)
    profile = next((item for item in payload["profiles"] if item["id"] == profile_id), None)
    if profile is None:
        raise RuntimeError(f"current profile {profile_id!r} not found")

    from farm.recipes import get
    kind = profile["kind"]
    slots = profile["slots"]
    if kind == "single":
        recipe = get("arm01").with_slots(worker=slots["worker"])
    elif kind == "3x4b":
        recipe = get("arm14").with_slots(**slots)
    elif kind == "2x7b":
        recipe = get("arm03").with_slots(**slots)
    elif kind == "7b_4b_4b":
        recipe = get("arm08").with_slots(**slots)
    elif kind == "tdr":
        recipe = get("arm25").with_slots(builder=slots["repairer"])
    elif kind == "sequential":
        recipe = CurrentSequentialTrio(slots)
    elif kind == "hybrid":
        recipe = CurrentHybridTrio(slots)
    else:
        raise RuntimeError(f"unsupported current profile kind {kind!r}")
    recipe.id = arm_id
    recipe.name = f"current {profile_id}"
    recipe._require_fit = lambda: _premeasured_fit(profile)
    return recipe


def _recipe_parts():
    from farm.recipes import prompts
    from farm.recipes.base import Agent, Recipe, RunContext, evict_all, swap_to
    return prompts, Agent, Recipe, RunContext, evict_all, swap_to


class CurrentSequentialTrio:  # dynamically becomes a Recipe subclass at construction time
    def __new__(cls, slots: dict[str, str]):
        prompts, Agent, Recipe, _RunContext, evict_all, swap_to = _recipe_parts()

        class _Sequential(Recipe):
            id = "current-sequential"
            residency = "sequential"
            default_slots = {}
            distinct_roles = (("router", "worker", "coder"),)

            async def execute(self, ctx):
                await evict_all(ctx, label="current-cold-start")
                router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER,
                               temperature=0.0, keep_alive=0, thinking=False,
                               response_schema=prompts.ROUTE_JSON_SCHEMA)
                route_data, _ = await router.json_say(
                    f"Classify this task.\n\nTASK:\n{ctx.prompt}", phase="route",
                    required=("route", "confidence"), max_tokens=400)
                await swap_to(ctx, Agent(ctx, "worker", self.slots["worker"], prompts.PLANNER,
                                         keep_alive=0), label="route->plan")
                worker = Agent(ctx, "worker", self.slots["worker"], prompts.PLANNER, keep_alive=0)
                plan = await worker.work(ctx.prompt, phase="plan", allow_write=False)
                coder = Agent(ctx, "coder", self.slots["coder"],
                              prompts.with_plan(prompts.CODER, plan), keep_alive=0)
                await swap_to(ctx, coder, label="plan->code")
                return await coder.work(ctx.prompt, phase="implement")

        return _Sequential(slots)


class CurrentHybridTrio:
    def __new__(cls, slots: dict[str, str]):
        prompts, Agent, Recipe, _RunContext, _evict_all, _swap_to = _recipe_parts()

        class _Hybrid(Recipe):
            id = "current-hybrid"
            residency = "hybrid"
            default_slots = {}
            distinct_roles = (("router", "worker", "coder"),)

            def pinned_models(self) -> list[str]:
                return [self.slots["router"]]

            async def execute(self, ctx):
                router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER,
                               temperature=0.0, keep_alive=-1, thinking=False,
                               response_schema=prompts.ROUTE_JSON_SCHEMA)
                await router.pin()
                route_data, _ = await router.json_say(
                    f"Classify this task.\n\nTASK:\n{ctx.prompt}", phase="route",
                    required=("route", "confidence"), max_tokens=400)
                worker = Agent(ctx, "worker", self.slots["worker"], prompts.PLANNER, keep_alive=0)
                plan = await worker.work(ctx.prompt, phase="plan", allow_write=False)
                await worker.evict()
                coder = Agent(ctx, "coder", self.slots["coder"],
                              prompts.with_plan(prompts.CODER, plan), keep_alive=0)
                return await coder.work(ctx.prompt, phase="implement")

        return _Hybrid(slots)
