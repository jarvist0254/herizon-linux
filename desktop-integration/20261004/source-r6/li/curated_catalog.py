"""Small evidence-backed catalog shared by every Local Intelligence client."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class CuratedChoice:
    number: int
    group: str
    route: str
    tags: tuple[str, ...]
    display_name: str
    num_ctx: int | None
    status: str
    reason: str | None


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"curated catalog evidence is unreadable: {path.name}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"curated catalog evidence is not an object: {path.name}")
    return value


def _jsonl(path: Path) -> list[dict]:
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"curated catalog evidence is unreadable: {path.name}") from exc
    if not all(isinstance(row, dict) for row in rows):
        raise RuntimeError(f"curated catalog evidence contains a non-object row: {path.name}")
    return rows


def _qwen_choice(results_dir: Path) -> CuratedChoice:
    selection = _read(results_dir / "qwen27b_16k_head_to_head_selection.json")
    config = _read(results_dir / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json")
    winner = selection.get("winner")
    arms = selection.get("arms")
    if (not isinstance(winner, dict) or winner.get("arm") != "current::qwen36-q3-16k"
            or not isinstance(arms, dict) or winner != {"arm": winner["arm"], **arms.get(winner["arm"], {})}
            or winner.get("rows") != 30 or winner.get("exact_successes") != 22):
        raise RuntimeError("sealed Qwen winner evidence is missing or inconsistent")
    profiles = {item.get("id"): item for item in config.get("profiles", [])
                if isinstance(item, dict)}
    profile = profiles.get("qwen36-q3-16k")
    candidates = config.get("candidates")
    slots = profile.get("slots") if isinstance(profile, dict) else None
    candidate_id = slots.get("worker") if isinstance(slots, dict) else None
    candidate = candidates.get(candidate_id) if isinstance(candidates, dict) else None
    tag = candidate.get("tag") if isinstance(candidate, dict) else None
    if (not isinstance(tag, str) or profile.get("context") != 16384
            or candidate.get("resident_admitted") is not True):
        raise RuntimeError("sealed Qwen winner configuration is missing or inconsistent")
    return CuratedChoice(
        1, "family_models", "farm/current:qwen36-q3-16k", (tag,),
        "Qwen3.6 27B Q3 - Qwen winner", 16384, "sealed_winner",
        "Sealed 16K head-to-head winner: 22/30 exact successes.",
    )


def _profile_tag(config: dict, profile_id: str) -> str:
    profiles = {item.get("id"): item for item in config.get("profiles", [])
                if isinstance(item, dict)}
    profile = profiles.get(profile_id)
    slots = profile.get("slots") if isinstance(profile, dict) else None
    candidate_id = slots.get("worker") if isinstance(slots, dict) else None
    candidates = config.get("candidates")
    candidate = candidates.get(candidate_id) if isinstance(candidates, dict) else None
    tag = candidate.get("tag") if isinstance(candidate, dict) else None
    if not isinstance(tag, str) or not tag:
        raise RuntimeError(f"profile {profile_id} has no exact candidate tag")
    return tag


def _gemma_choice(results_dir: Path) -> CuratedChoice:
    selection = _read(results_dir / "absolute_recipe_selection.json")
    config = _read(results_dir / "absolute_model_tournament_config.json")
    rows = _jsonl(results_dir / "absolute_model_tournament.jsonl")
    manifest = selection.get("selection_manifest_hash")
    if (selection.get("row_count") != 540 or len(rows) != 540 or not manifest
            or config.get("selection_manifest_hash") != manifest
            or any(row.get("selection_manifest_hash") != manifest for row in rows)):
        raise RuntimeError("absolute tournament evidence is incomplete or manifest-mismatched")
    groups: dict[str, list[dict]] = {}
    for row in rows:
        profile_id = str(row.get("profile_id") or "")
        if profile_id.startswith("single::") and "gemma" in profile_id.lower():
            groups.setdefault(profile_id, []).append(row)
    if not groups or any(len(group) != 30 for group in groups.values()):
        raise RuntimeError("Gemma family tournament coverage is incomplete")

    def rank(item: tuple[str, list[dict]]) -> tuple:
        profile_id, group = item
        exact = sum(row.get("success") is True for row in group)
        partial = sum(float(row.get("partial") or 0.0) for row in group)
        wall = sum(float(row.get("wall_s") or 0.0) for row in group)
        peak = sum(float(row.get("vram_peak_mib") or 0.0) for row in group) / len(group)
        return (-exact, -partial, wall, peak, profile_id)

    profile_id, group = sorted(groups.items(), key=rank)[0]
    expected = "single::sakamakismile/gemma-4-12B-coder-fable5-composer2.5-GGUF"
    if profile_id != expected:
        raise RuntimeError(f"current Gemma family leader changed to {profile_id}")
    partial = round(sum(float(row.get("partial") or 0.0) for row in group), 4)
    context_failures = sum(row.get("ctx_outcome") != "OK" for row in group)
    return CuratedChoice(
        2, "family_models", "ollama:" + _profile_tag(config, profile_id),
        (_profile_tag(config, profile_id),), "Gemma 4 12B - Gemma measured leader",
        32768, "family_measured_leader",
        f"Best measured Gemma partial score ({partial}); 0/30 exact and "
        f"{context_failures} context failures, so it is not tournament-qualified.",
    )


def _mistral_choice(results_dir: Path) -> CuratedChoice:
    selection = _read(results_dir / "absolute_research_34b_selection.json")
    receipt = _read(results_dir / "absolute_research_34b_pull_receipt.json")
    admitted = selection.get("admitted")
    outcomes = receipt.get("outcomes")
    if (not isinstance(admitted, list) or len(admitted) != 1
            or not isinstance(outcomes, list) or len(outcomes) != 1
            or selection.get("selection_manifest_hash") != receipt.get("manifest_hash")):
        raise RuntimeError("Mistral family selection evidence is incomplete or mismatched")
    selected = admitted[0]
    outcome = outcomes[0]
    if (not isinstance(selected, dict) or not isinstance(outcome, dict)
            or selected.get("repo_id") != outcome.get("manifest_id")
            or outcome.get("status") != "ready" or not isinstance(outcome.get("tag"), str)):
        raise RuntimeError("Mistral family pull receipt does not match its selection")
    tag = outcome["tag"]
    return CuratedChoice(
        3, "family_models", "ollama:" + tag, (tag,),
        "Mistral Devstral 34B - retained Mistral representative", 4096,
        "family_representative",
        "Sole selected Mistral; not tournament-ranked. 4K is measured OK; 16K silently offloaded.",
    )


def _recipe_choices(results_dir: Path) -> tuple[CuratedChoice, ...]:
    policy = _read(results_dir / "routing_policy.json")
    from farm.routing_policy import fit

    source_rows = (_jsonl(results_dir / "tournament.jsonl")
                   + _jsonl(results_dir / "baselines.jsonl"))
    current = asdict(fit(source_rows))
    if policy != current:
        raise RuntimeError("routing_policy.json is stale relative to its current source rows")
    domain_routes = {rule.get("domain"): str(rule.get("arm"))
                     for rule in policy.get("rules", []) if isinstance(rule, dict)}
    expected = {
        "coding": "12", "debugging": "25", "operations": "25",
        "refactoring": "25", "repo_understanding": "6", "testing": "12",
    }
    if domain_routes != expected or str(policy.get("default_arm")) != "25":
        raise RuntimeError("current fitted recipe winners differ from the curated decision")
    if any(rule.get("confidence") != "WEAK" for rule in policy.get("rules", [])):
        raise RuntimeError("recipe evidence labels no longer match current policy confidence")

    from farm import config
    from farm.recipes import get

    def tags_for(arm_id: str) -> tuple[str, ...]:
        recipe = get(arm_id)
        return tuple(config.MODELS[model_id].tag for model_id in recipe.models)

    polaris = "hf.co/mradermacher/Polaris-V1-GGUF:Q4_K_M"
    expected_tags = {
        "arm25": ("qwen3.5:4b",),
        "arm12": (polaris, "qwen3.5:4b", "qwen2.5-coder:3b-instruct-q4_K_M"),
        "arm06": (polaris, "qwen3.5:4b"),
    }
    for arm_id, tags in expected_tags.items():
        if tags_for(arm_id) != tags:
            raise RuntimeError(f"{arm_id} runtime components changed")
    reason = "Selected by the current fitted routing policy; confidence is WEAK."
    return (
        CuratedChoice(4, "winning_recipes", "farm/arm:arm25", expected_tags["arm25"],
                      "Test-driven repair loop - default winner", None,
                      "winning_recipe_weak", reason),
        CuratedChoice(5, "winning_recipes", "farm/arm:arm12", expected_tags["arm12"],
                      "Router plus two specialists - coding/testing winner", None,
                      "winning_recipe_weak", reason),
        CuratedChoice(6, "winning_recipes", "farm/arm:arm06", expected_tags["arm06"],
                      "Builder to reviewer - repository winner", None,
                      "winning_recipe_weak", reason),
    )


def curated_choices(results_dir: Path) -> tuple[CuratedChoice, ...]:
    """Return the stable operator catalog, or fail closed on stale evidence."""
    results_dir = Path(results_dir)
    choices = (_qwen_choice(results_dir), _gemma_choice(results_dir),
               _mistral_choice(results_dir), *_recipe_choices(results_dir))
    numbers = [choice.number for choice in choices]
    routes = [choice.route for choice in choices]
    if numbers != list(range(1, 7)) or len(set(routes)) != 6:
        raise RuntimeError("curated catalog numbering or routes are inconsistent")
    return choices


def choice_by_number(results_dir: Path, number: int) -> CuratedChoice | None:
    return next((choice for choice in curated_choices(results_dir)
                 if choice.number == number), None)


def retained_tags(results_dir: Path) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tag for choice in curated_choices(results_dir)
                               for tag in choice.tags))

