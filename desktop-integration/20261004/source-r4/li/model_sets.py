"""Declared local model/recipe sets; admission is attached by a later catalog loader."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class ModelSet:
    id: str
    tags: tuple[str, ...]
    num_ctx: int
    status: str


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


_QWEN_16K_IDS = ("qwen36-q3-16k", "qwen38-q2-16k")


def _sealed_qwen_documents(results_dir: Path) -> tuple[dict, dict]:
    """Return the matched post-final receipt/config pair, or empty documents."""
    config = _read(results_dir / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json")
    selection = _read(results_dir / "qwen27b_16k_head_to_head_selection.json")
    arms = selection.get("arms")
    winner = selection.get("winner")
    expected = {"current::" + profile_id for profile_id in _QWEN_16K_IDS}
    if (not isinstance(arms, dict) or set(arms) != expected or not isinstance(winner, dict)
            or winner.get("arm") not in expected):
        return {}, {}
    winner_arm = winner["arm"]
    if winner != {"arm": winner_arm, **arms.get(winner_arm, {})}:
        return {}, {}
    return config, selection


def receipt_catalog(results_dir: Path, loaded_tags: set[str] | None = None) -> list[dict]:
    """Project sealed Qwen receipts without inferring any model capability."""
    results_dir = Path(results_dir)
    loaded_tags = loaded_tags or set()
    config, selection = _sealed_qwen_documents(results_dir)
    if not config:
        return []
    profiles = {str(item.get("id")): item for item in config.get("profiles", [])
                if isinstance(item, dict) and item.get("id")}
    candidates = config.get("candidates") if isinstance(config.get("candidates"), dict) else {}
    winner_arm = selection["winner"]["arm"]
    entries: list[dict] = []
    for profile_id in _QWEN_16K_IDS:
        profile = profiles.get(profile_id)
        slots = profile.get("slots") if isinstance(profile, dict) else None
        candidate_id = slots.get("worker") if isinstance(slots, dict) else None
        candidate = candidates.get(candidate_id) if isinstance(candidate_id, str) else None
        tag = candidate.get("tag") if isinstance(candidate, dict) else None
        context = profile.get("context") if isinstance(profile, dict) else None
        vram = profile.get("peak_mib") if isinstance(profile, dict) else None
        if (not isinstance(tag, str) or not tag or not isinstance(context, int)
                or not isinstance(vram, int)):
            continue
        selected = winner_arm == "current::" + profile_id
        entries.append({
            "group": "admitted" if selected else "measured",
            "route": "farm/current:" + profile_id,
            "tag": tag,
            "display_name": profile_id,
            "context": context,
            "modalities": {"vision": "unknown"},
            "tool_support": "unknown",
            "measured_vram_mib": vram,
            "status": "admitted" if selected else "manual_measured",
            "loaded": tag in loaded_tags,
            # The receipt route is intentionally not promoted: current gateway
            # admission is owned by server.current_profiles, not this projection.
            "available": False,
            "reason": ("route_not_accepted_by_current_resolver" if selected
                       else "not_selected_by_sealed_receipt"),
        })
    return entries


def sealed_current_config(results_dir: Path, profile_id: str) -> Path | None:
    """Return the sealed config only for its winning selectable profile."""
    config, selection = _sealed_qwen_documents(Path(results_dir))
    if (config and selection.get("winner", {}).get("arm") == "current::" + profile_id
            and any(item.get("id") == profile_id for item in config.get("profiles", [])
                    if isinstance(item, dict))):
        return Path(results_dir) / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json"
    return None


def _complete_qwen_head_to_head_sets(results_dir: Path) -> dict[str, ModelSet]:
    """Return the two selectable Qwen sets only after a complete final receipt.

    The watcher writes its result only after the finalizer has exactly thirty
    rows from each arm.  Recheck that invariant here so a partial JSON file or
    a hand-written score cannot quietly become the operator's default.
    """
    config = _read(results_dir / "absolute_model_postfinal_qwen27b_16k_head_to_head_wsl_config.json")
    selection = _read(results_dir / "qwen27b_16k_head_to_head_selection.json")
    arms = selection.get("arms")
    winner = selection.get("winner")
    expected_arms = {"current::" + item for item in _QWEN_16K_IDS}
    if not isinstance(arms, dict) or set(arms) != expected_arms or not isinstance(winner, dict):
        return {}
    winner_arm = winner.get("arm")
    if winner_arm not in expected_arms:
        return {}
    for arm in expected_arms:
        receipt = arms.get(arm)
        if not isinstance(receipt, dict) or receipt.get("rows") != 30:
            return {}
    # The winner must be the unmodified aggregate for one of the two complete arms.
    if winner != {"arm": winner_arm, **arms[winner_arm]}:
        return {}

    candidates = config.get("candidates") if isinstance(config.get("candidates"), dict) else {}
    profiles = {str(item.get("id")): item for item in config.get("profiles", [])
                if isinstance(item, dict) and item.get("id")}
    output: dict[str, ModelSet] = {}
    for profile_id in _QWEN_16K_IDS:
        profile = profiles.get(profile_id)
        if not isinstance(profile, dict) or profile.get("status") != "ready":
            return {}
        if profile.get("context") != 16384 or (profile.get("budget_mib") or 99_999) > 13_700:
            return {}
        slots = profile.get("slots")
        candidate_id = slots.get("worker") if isinstance(slots, dict) else None
        candidate = candidates.get(candidate_id) if isinstance(candidate_id, str) else None
        tag = candidate.get("tag") if isinstance(candidate, dict) else None
        if not isinstance(tag, str) or not tag or candidate.get("resident_admitted") is not True:
            return {}
        output[profile_id] = ModelSet(
            id=profile_id, tags=(tag,), num_ctx=16384,
            status="admitted" if winner_arm == "current::" + profile_id else "manual_measured",
        )
    return output


def default_set(results_dir: Path) -> ModelSet | None:
    """Return the evidence-preferred single-model set for a bare `li` session."""
    catalog = load_catalog(results_dir)
    # A sealed, matched Qwen comparison is newer and quality-focused; it outranks
    # the legacy strict tournament selection (whose exact-success result was tied).
    for profile_id in _QWEN_16K_IDS:
        item = catalog.get(profile_id)
        if item and item.status == "admitted" and len(item.tags) == 1:
            return item
    for item in catalog.values():
        if item.status == "admitted" and len(item.tags) == 1:
            return item
    return None


def load_catalog(results_dir: Path) -> dict[str, ModelSet]:
    """Build exact-loadable sets from measured config, never from display labels.

    A profile becomes ``admitted`` only when a final selection and both source
    manifests agree.  Other ready measured profiles stay visible as experimental;
    no model is silently promoted merely because it exists on disk.
    """
    results_dir = Path(results_dir)
    profiles_doc = _read(results_dir / "absolute_recipe_profiles.json")
    config_doc = _read(results_dir / "absolute_model_tournament_config.json")
    selection_doc = _read(results_dir / "absolute_recipe_selection.json")
    manifest = profiles_doc.get("selection_manifest_hash")
    selection_valid = bool(manifest and config_doc.get("selection_manifest_hash") == manifest
                           and selection_doc.get("selection_manifest_hash") == manifest)
    admitted_ids: set[str] = set()
    if selection_valid:
        for key in ("overall", "commercial_alternative"):
            candidate = selection_doc.get(key)
            if isinstance(candidate, dict) and candidate.get("profile_id"):
                admitted_ids.add(str(candidate["profile_id"]))
    candidates = config_doc.get("candidates") if isinstance(config_doc.get("candidates"), dict) else {}
    config_profiles = {
        str(item.get("id")): item for item in config_doc.get("profiles", [])
        if isinstance(item, dict) and item.get("id")
    }
    out: dict[str, ModelSet] = {}
    for profile in profiles_doc.get("profiles", []):
        if not isinstance(profile, dict) or profile.get("status") != "ready" or not profile.get("id"):
            continue
        profile_id = str(profile["id"])
        measured_profile = config_profiles.get(profile_id) or {}
        slots = (measured_profile.get("slots") if isinstance(measured_profile.get("slots"), dict)
                 else profile.get("slots") if isinstance(profile.get("slots"), dict) else {})
        tags = []
        for slot_id in slots.values():
            item = candidates.get(str(slot_id))
            tag = item.get("tag") if isinstance(item, dict) else None
            if not isinstance(tag, str) or not tag:
                tags = []
                break
            tags.append(tag)
        if not tags:
            continue
        out[profile_id] = ModelSet(
            id=profile_id, tags=tuple(tags), num_ctx=int(profile.get("context") or 8192),
            status="admitted" if profile_id in admitted_ids else "experimental",
        )
    qwen38 = _read(results_dir / "qwen38_q2_postfinal_qualification.json")
    checks = qwen38.get("contexts") if isinstance(qwen38.get("contexts"), list) else []
    qwen38_eligible = (qwen38.get("verdict") == "eligible_at_tested_contexts"
                        and isinstance(qwen38.get("tag"), str)
                        and any(isinstance(row, dict)
                                and row.get("num_ctx_requested") == 16384
                                and row.get("num_ctx_effective") == 16384
                                and row.get("status") == "OK"
                                and (row.get("working_vram_mib") or 99_999) <= 13_700
                                for row in checks))
    if qwen38_eligible:
        out["qwen38-q2-16k"] = ModelSet(
            id="qwen38-q2-16k", tags=(str(qwen38["tag"]),), num_ctx=16384,
            status="manual_measured",
        )
    # This overwrites the preliminary Qwen 3.8-only qualification only when the
    # separate, matched 30-vs-30 final selection is complete and internally sound.
    sealed_qwen = _complete_qwen_head_to_head_sets(results_dir)
    out.update(sealed_qwen)
    # The generic tournament roster can contain the same exact Ollama tag as a
    # sealed one-model recipe.  Showing both makes the selector look like two
    # distinct choices despite loading identical weights and context; retain the
    # named sealed receipt route and preserve genuinely multi-model recipes.
    sealed_tags = {item.tags for item in sealed_qwen.values() if len(item.tags) == 1}
    for profile_id, item in tuple(out.items()):
        if profile_id not in sealed_qwen and len(item.tags) == 1 and item.tags in sealed_tags:
            del out[profile_id]
    return out
