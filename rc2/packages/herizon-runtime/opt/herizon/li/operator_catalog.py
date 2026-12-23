"""Evidence-backed user-facing Local Intelligence operator catalog."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path


@dataclass(frozen=True)
class OperatorChoice:
    number: int
    group: str
    route: str
    tags: tuple[str, ...]
    display_name: str
    num_ctx: int | None
    status: str
    reason: str | None
    roles: tuple[str, ...]
    evidence_level: str
    recommended: bool
    manual_only: bool
    capabilities: tuple[str, ...]
    available: bool = True
    resolver_valid: bool = False
    num_batch: int | None = None
    residency: str = "concurrent"


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"operator catalog evidence is unreadable: {path.name}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"operator catalog evidence is not an object: {path.name}")
    return value


def _jsonl(path: Path) -> list[dict]:
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"operator catalog evidence is unreadable: {path.name}") from exc
    if not all(isinstance(row, dict) for row in rows):
        raise RuntimeError(f"operator catalog evidence contains a non-object row: {path.name}")
    return rows


def _sealed_qwen_profiles(results_dir: Path) -> tuple[dict, dict[str, dict], dict[str, dict]]:
    """Return only the internally matched 30-vs-30 sealed Qwen evidence."""
    from li.curated_catalog import _qwen_choice

    _qwen_choice(results_dir)
    config = _read(results_dir / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json")
    selection = _read(results_dir / "qwen27b_16k_head_to_head_selection.json")
    profiles = {str(item.get("id")): item for item in config.get("profiles", [])
                if isinstance(item, dict) and item.get("id")}
    candidates = config.get("candidates") if isinstance(config.get("candidates"), dict) else {}
    expected = {"qwen36-q3-16k", "qwen38-q2-16k"}
    arms = selection.get("arms")
    config_arms = {str(item.get("id")): item for item in config.get("arms", [])
                   if isinstance(item, dict) and item.get("id")}
    if (set(profiles) != expected or set(config_arms) != {"current::" + profile_id for profile_id in expected}
            or not isinstance(arms, dict)
            or set(arms) != {"current::" + profile_id for profile_id in expected}):
        raise RuntimeError("sealed Qwen profile evidence is incomplete")
    for profile_id in expected:
        profile = profiles[profile_id]
        slots = profile.get("slots") if isinstance(profile.get("slots"), dict) else {}
        candidate = candidates.get(slots.get("worker"))
        receipt = arms.get("current::" + profile_id)
        config_arm = config_arms.get("current::" + profile_id)
        if (profile.get("status") != "ready" or profile.get("context") != 16384
                or not isinstance(candidate, dict) or not isinstance(candidate.get("tag"), str)
                or not isinstance(receipt, dict) or receipt.get("rows") != 30):
            raise RuntimeError("sealed Qwen profile evidence is incomplete")
        if (not isinstance(config_arm, dict) or config_arm.get("profile_id") != profile_id
                or tuple(config_arm.get("models", ())) != tuple(slots.values())):
            raise RuntimeError("sealed Qwen profile evidence is incomplete")
    return config, profiles, candidates


def _qwen_primary(results_dir: Path) -> tuple[OperatorChoice, OperatorChoice]:
    _config, profiles, candidates = _sealed_qwen_profiles(results_dir)

    def tag_for(profile_id: str) -> str:
        return str(candidates[profiles[profile_id]["slots"]["worker"]]["tag"])

    return (
        OperatorChoice(
            2, "primary", "farm/current:qwen36-q3-16k", (tag_for("qwen36-q3-16k"),),
            "Best overall quality - Qwen 3.6 27B, 16K", 16384, "sealed_winner",
            "Sealed 16K head-to-head winner: 22/30 exact successes.", ("worker",),
            "sealed", False, False, ("completion", "read", "write"),
        ),
        OperatorChoice(
            6, "experimental", "farm/current:qwen38-q2-16k", (tag_for("qwen38-q2-16k"),),
            "Manual quality alternative - Qwen 3.8 27B, 16K", 16384,
            "manual_measured_quality_alternative",
            "Manual only; sealed comparison did not select this 16K quality alternative.",
            ("worker",), "measured", True, True, ("completion", "read", "write"),
            available=True, resolver_valid=True,
        ),
    )


def manual_qwen_config(results_dir: Path, profile_id: str) -> Path:
    """Return the sealed config for the one explicit manual Qwen route."""
    if profile_id != "qwen38-q2-16k":
        raise RuntimeError("only the sealed Qwen 3.8 alternative is a manual current route")
    _sealed_qwen_profiles(Path(results_dir))
    return Path(results_dir) / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json"


def _recipe_chat_context(recipe) -> int:
    """Context that this recipe's conversation stages will actually request."""
    contexts = getattr(recipe, "ctx_override", None) or {}
    return max(contexts.get(model, contexts.get("__all__", 16384)) for model in recipe.models)


def _recipe_primary(results_dir: Path) -> tuple[OperatorChoice, ...]:
    """Reuse the binding policy validator, then derive live recipe components."""
    from farm import config
    from farm.recipes import get
    from li.curated_catalog import _recipe_choices

    evidence = {choice.route: choice for choice in _recipe_choices(results_dir)}
    values = (
        (3, "farm/arm:arm25", "Fast test-and-fix - Qwen 3.5 4B runs tests after edits",
         ("completion", "read", "write", "test")),
        (4, "farm/arm:arm12", "Code and testing team - Polaris 4B + Qwen 3.5 4B + Coder 3B",
         ("completion", "read", "write", "test")),
        (5, "farm/arm:arm06", "Repository builder and reviewer - Polaris 4B + Qwen 3.5 4B",
         ("completion", "read", "write", "review")),
    )
    choices = []
    for number, route, display_name, capabilities in values:
        arm_id = route.split(":", 1)[1]
        recipe = get(arm_id)
        tags = tuple(config.MODELS[model_id].tag for model_id in recipe.models)
        if route not in evidence or evidence[route].tags != tags:
            raise RuntimeError(f"{arm_id} runtime components differ from validated recipe evidence")
        choices.append(OperatorChoice(
            number, "primary", route, tags, display_name, _recipe_chat_context(recipe),
            "best_measured_team_weak",
            "Best measured recipe for its fitted task classes; evidence confidence is WEAK.",
            tuple(recipe.slots), "weak", False, False, capabilities,
        ))
    return tuple(choices)


def _manual_family_choices(results_dir: Path) -> tuple[OperatorChoice, OperatorChoice]:
    """Carry the existing exact family validators forward without promotion."""
    from li.curated_catalog import _gemma_choice, _mistral_choice

    gemma = _gemma_choice(results_dir)
    mistral = _mistral_choice(results_dir)
    return (
        OperatorChoice(
            7, "experimental", gemma.route, gemma.tags,
            "Manual Gemma - measured family leader, not qualified", gemma.num_ctx,
            "manual_measured_family_leader",
            "Manual only: measured family leader is not tournament-qualified.",
            ("worker",), "measured", False, True, ("completion", "read", "write", "attachments"),
        ),
        OperatorChoice(
            8, "experimental", mistral.route, mistral.tags,
            "Manual Mistral - retained representative, not tournament-ranked", mistral.num_ctx,
            "manual_retained_representative",
            "Manual only: retained representative is not tournament-ranked.",
            ("worker",), "retained", False, True, ("completion", "read", "write", "attachments"),
        ),
    )


def experimental_parallel_config(results_dir: Path) -> Path:
    """Validate the immutable failed 2x7B evidence before its manual resolver runs."""
    results_dir = Path(results_dir)
    selection = _read(results_dir / "absolute_recipe_selection.json")
    config = _read(results_dir / "absolute_model_tournament_config.json")
    rows = _jsonl(results_dir / "absolute_model_tournament.jsonl")
    manifest = selection.get("selection_manifest_hash")
    ranked = selection.get("ranked_profiles")
    parallel = next((item for item in ranked if isinstance(item, dict)
                     and item.get("profile_id") == "parallel_2x7b"), None) if isinstance(ranked, list) else None
    profiles = {str(item.get("id")): item for item in config.get("profiles", [])
                if isinstance(item, dict) and item.get("id")}
    arms = {str(item.get("id")): item for item in config.get("arms", [])
            if isinstance(item, dict) and item.get("id")}
    profile = profiles.get("parallel_2x7b")
    arm = arms.get("current::parallel_2x7b")
    candidates = config.get("candidates") if isinstance(config.get("candidates"), dict) else {}
    slots = profile.get("slots") if isinstance(profile, dict) and isinstance(profile.get("slots"), dict) else {}
    model_ids = tuple(arm.get("models", ())) if isinstance(arm, dict) else ()
    tags = tuple(candidates.get(model_id, {}).get("tag") for model_id in model_ids)
    if (selection.get("row_count") != 540 or len(rows) != 540 or not manifest
            or config.get("selection_manifest_hash") != manifest
            or any(row.get("selection_manifest_hash") != manifest for row in rows)
            or not isinstance(parallel, dict)
            or {key: parallel.get(key) for key in ("cells", "successes", "timeouts")}
            != {"cells": 30, "successes": 0, "timeouts": 25}
            or len([row for row in rows if row.get("profile_id") == "parallel_2x7b"]) != 30
            or any(row.get("success") is True for row in rows
                   if row.get("profile_id") == "parallel_2x7b")
            or any(row.get("num_ctx") != 16384 for row in rows
                   if row.get("profile_id") == "parallel_2x7b")
            or not isinstance(profile, dict) or profile.get("status") != "ready"
            or profile.get("kind") != "2x7b" or profile.get("context") != 16384
            or model_ids != tuple(slots.values()) or len(model_ids) != 2
            or not all(isinstance(tag, str) and tag for tag in tags)):
        raise RuntimeError("parallel_2x7b selection/config evidence is incomplete or inconsistent")
    return results_dir / "absolute_model_tournament_config.json"


def _business_choice(_results_dir: Path, number: int = 8) -> OperatorChoice:
    """Manager at 16K plus unique sequential workers. Not tournament-ranked."""
    from farm import config
    from farm.recipes import get

    recipe = get("crew-business")
    tags = tuple(config.MODELS[model_id].tag for model_id in recipe.models)
    if (recipe.slots.get("manager") != "coder-7b" or len(recipe.slots) != 7
            or len(tags) != 7 or "alpha_review" not in recipe.slots):
        raise RuntimeError("work crew must be a 7B manager plus three coder/reviewer pairs")
    return OperatorChoice(
        number, "experimental", "farm/experimental:business_crew", tags,
        "Work crew - 7B Coder manager, three 4B/3B coder/reviewer pairs",
        _recipe_chat_context(recipe), "manual_experimental",
        "Manual only; 7B manager at 16K staffs three pairs: Alpha (Qwen 3.5+Gemma), "
        "Beta (Polaris+Llama), Gamma (xLAM+Coder 3B). No Qwen 3. Sequential on 16 GB. "
        "Not tournament-ranked.",
        tuple(recipe.slots), "experimental", False, True,
        ("completion", "read", "write", "review"),
        available=True, resolver_valid=True, residency="sequential",
    )


def required_resident_tags(choice: OperatorChoice) -> tuple[str, ...]:
    """Return the tags that must be pinned before a route can start."""
    tags = tuple(getattr(choice, "tags", ()) or ())
    if getattr(choice, "residency", "concurrent") == "sequential" and tags:
        return tags[:1]
    return tags


def _pair_choice(number: int, route: str, recipe_id: str, display_name: str,
                 reason: str, residency: str) -> OperatorChoice:
    from farm import config
    from farm.recipes import get

    recipe = get(recipe_id)
    tags = tuple(config.MODELS[model_id].tag for model_id in recipe.models)
    if recipe.slots.get("builder") is None or recipe.slots.get("reviewer") is None or len(tags) != 2:
        raise RuntimeError(f"{recipe_id} must be a two-model builder/reviewer recipe")
    return OperatorChoice(
        number, "experimental", route, tags, display_name,
        _recipe_chat_context(recipe), "manual_experimental", reason,
        tuple(recipe.slots), "experimental", False, True,
        ("completion", "read", "write", "review"),
        available=True, resolver_valid=True, residency=residency,
    )


def _two_nine_choice(number: int = 7) -> OperatorChoice:
    return _pair_choice(
        number,
        "farm/experimental:qwen35_2x9b",
        "crew-qwen35-2x9b",
        "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (sequential, 32K each)",
        "Manual only; Q5 builder and Q4 reviewer swap sequentially. Both variants passed a "
        "bounded 32K fit smoke on the 16 GB GPU on 2026-09-07. Not tournament-ranked.",
        "sequential",
    )


def _parallel_choice(results_dir: Path) -> OperatorChoice:
    config_path = experimental_parallel_config(results_dir)
    config = _read(config_path)
    profile = next(item for item in config["profiles"] if item["id"] == "parallel_2x7b")
    arm = next(item for item in config["arms"] if item["id"] == "current::parallel_2x7b")
    tags = tuple(config["candidates"][model_id]["tag"] for model_id in arm["models"])
    return OperatorChoice(
        9, "experimental", "farm/experimental:parallel_2x7b", tags,
        "Experimental two-model 7B team - manual only", 16384, "manual_experimental",
        "Manual only; 540-row selection recorded 0/30 exact successes and 25 timeouts at 16K.",
        tuple(profile["slots"]), "experimental", False, True, ("completion", "read", "write", "review"),
        available=True, resolver_valid=True,
    )


def operator_choices(results_dir: Path) -> tuple[OperatorChoice, ...]:
    """Return the shared catalog, failing closed if its evidence has gone stale."""
    results_dir = Path(results_dir)
    qwen36, qwen38 = _qwen_primary(results_dir)
    primary = (
        OperatorChoice(
            1, "primary", "farm/auto", (), "Auto - fastest qualified option", None,
            "recommended", "Virtual route: selects the fastest qualified primary option.", (),
            "policy", False, False, ("completion",),
        ),
        qwen36,
        *_recipe_primary(results_dir),
    )
    experimental = (
        qwen38,
        _two_nine_choice(7),
        _business_choice(results_dir, 8),
        _pair_choice(
            9, "farm/experimental:qwen35_9b_q5", "crew-qwen35-9b-q5",
            "Qwen 3.5 9B Q5 + Qwen 3.5 4B (concurrent, 8K each)",
            "Manual only; 9B Q5 builder with a 4B reviewer. Not tournament-ranked.",
            "concurrent"),
        _pair_choice(
            10, "farm/experimental:coder14_4b", "crew-coder-14b",
            "Qwen 2.5 Coder 14B Q4 + Qwen 3.5 4B (sequential)",
            "Manual only; 14B coder builder at 16K plus a 4B reviewer at 8K. "
            "Load smoke passed; not tournament-ranked.",
            "sequential"),
        _pair_choice(
            11, "farm/experimental:qwen3_14b_q5", "crew-qwen3-14b",
            "Qwen 3 14B Q5 + Qwen 3.5 4B (sequential, 8K each)",
            "Manual only; 14B Q5 builder plus a 4B reviewer. Load smoke passed; "
            "not tournament-ranked.",
            "sequential"),
        _pair_choice(
            12, "farm/experimental:qwen35_dual9b", "crew-qwen35-dual9b",
            "Dual 9B - Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4 (concurrent, 8K each)",
            "Manual only; concurrent Q5 builder and Q4 reviewer fit on 16 GB with quantization.",
            "concurrent"),
    )
    choices = primary + experimental
    if ([choice.number for choice in primary] != [1, 2, 3, 4, 5]
            or [choice.number for choice in experimental] != [6, 7, 8, 9, 10, 11, 12]
            or len({choice.route for choice in choices}) != len(choices)):
        raise RuntimeError("operator catalog numbering or routes are inconsistent")
    return choices


def operating_choices(results_dir: Path, *, base_choices=None) -> tuple[OperatorChoice, ...]:
    """Explicit slower modes; never replace the stable numbered choices here."""
    from li.operating_registry import load_operating_profile
    root = Path(results_dir).resolve().parent
    path = root / "config/operating_profiles_v1.json"
    if not path.exists():
        return ()
    registry = _read(path)
    bases = {choice.route: choice for choice in (base_choices if base_choices is not None else operator_choices(results_dir))}
    variants = []
    for entry in registry.get("profiles", []):
        profile = load_operating_profile(entry["id"], root=root)
        base = bases.get(profile.base_route)
        if base is None:
            continue
        if base.tags != (profile.model,):
            raise RuntimeError("operating profile differs from catalog model identity")
        name = "Qwen 3.8" if base.number == 6 else "Qwen 3.6"
        variants.append(replace(base, route="farm/operating:" + profile.id,
            display_name=f"{name} - {profile.context_tokens // 1024}K reasoning (slower)", num_ctx=profile.context_tokens,
            num_batch=profile.num_batch,
            status="measured_operating_profile", evidence_level="bounded_live",
            reason="Larger context with thinking enabled; first visible answers can take tens of seconds.",
            recommended=False, manual_only=True, resolver_valid=True))
    return tuple(variants)


def all_operator_choices(results_dir: Path) -> tuple[OperatorChoice, ...]:
    base = operator_choices(results_dir)
    return (*base, *operating_choices(results_dir, base_choices=base))


def choice_by_key(results_dir: Path, value: str | int) -> OperatorChoice | None:
    """Look up a choice by stable number, friendly name, or exact route."""
    choices = operator_choices(results_dir)
    if isinstance(value, int):
        return next((choice for choice in choices if choice.number == value), None)
    if not isinstance(value, str):
        return None
    if value.isascii() and value.isdecimal():
        number = int(value)
        if str(number) == value:
            return next((choice for choice in choices if choice.number == number), None)
    folded = value.casefold()
    return next((choice for choice in choices
                 if choice.route == value or choice.display_name.casefold() == folded), None)


def auto_candidates(results_dir: Path, task_type: str) -> tuple[OperatorChoice, ...]:
    """Return only non-virtual primary choices; experimental routes never enter Auto."""
    del task_type
    return tuple(choice for choice in operator_choices(results_dir)
                 if choice.group == "primary" and choice.route != "farm/auto"
                 and not choice.manual_only)
