"""RECIPES -- the 25 arms plus the 5 TDR variants, keyed by arm id.

This is the tournament's manifest and the gateway's model list (SPEC 8: PyCharm
picks a "model" and thereby picks an ARCHITECTURE).  Ids are canonical:
`arm01`..`arm25`, plus `arm01-tdr`, `arm05-tdr`, `arm08-tdr`, `arm19-tdr`,
`arm23-tdr` (SPEC 4.1 names exactly those five bases).

Instances, not classes: every arm is stateless (all mutable run state lives in
`RunContext`), so one instance can serve the whole tournament and the registry
doubles as the place where the slot fill for a given tournament pass is decided.
Re-running the same topology with different lineages is
`RECIPES['arm10'].with_slots(critic='llama-3b')` -- SPEC 2's error-diversity
sweep is a one-line change per arm, not a rewrite.
"""
from __future__ import annotations

from farm.recipes.base import Recipe, RecipeResult, SelfCertificationError  # re-export
from farm.recipes.baselines import BASELINES
from farm.recipes.escalation import Arm24
from farm.recipes.pairs import Arm03, Arm04, Arm05, Arm06, Arm07
from farm.recipes.sequential import Arm21, Arm22, Arm23
from farm.recipes.single import Arm01, Arm02
from farm.recipes.sparse import Arm19, Arm20
from farm.recipes.swarms import Arm14, Arm15, Arm16, Arm17, Arm18
from farm.recipes.tdr import TDR, Arm25
from farm.recipes.trios import Arm08, Arm09, Arm10, Arm11, Arm12, Arm13

#: SPEC 4.1 -- the bases the TDR modifier is layered onto.
TDR_BASES: tuple[str, ...] = ("arm01", "arm05", "arm08", "arm19", "arm23")

_ARMS: list[Recipe] = [
    *BASELINES,
    Arm01(), Arm02(), Arm03(), Arm04(), Arm05(), Arm06(), Arm07(), Arm08(),
    Arm09(), Arm10(), Arm11(), Arm12(), Arm13(), Arm14(), Arm15(), Arm16(),
    Arm17(), Arm18(), Arm19(), Arm20(), Arm21(), Arm22(), Arm23(), Arm24(),
    Arm25(),
]

RECIPES: dict[str, Recipe] = {}
for _r in _ARMS:
    if _r.id in RECIPES:
        raise RuntimeError(f"duplicate arm id {_r.id!r} in the registry")
    RECIPES[_r.id] = _r

for _base_id in TDR_BASES:
    _tdr = TDR(RECIPES[_base_id], max_rounds=3)
    if _tdr.id in RECIPES:
        raise RuntimeError(f"duplicate arm id {_tdr.id!r} in the registry")
    RECIPES[_tdr.id] = _tdr

#: SPEC 10.4 -- the 11 reporting classes.  The 25 are what RUNS; the 11 are how
#: results are REPORTED.  A class wins nothing; a point on the Pareto front does.
CLASSES: dict[str, dict] = {
    # C0 is NOT one of SPEC 10.4's eleven competitor classes.  It is the control
    # group: single models with no orchestration, which every competitor class is
    # measured against.  Kept in the same map so no arm is class-less, but
    # reported separately -- a control that "wins" an axis means the orchestration
    # cost more than it bought, which is a finding about the arms, not a win.
    "C0":  {"name": "single-model controls (denominators)",
            "arms": ("base-3b", "base-4b", "base-gemma4b", "base-7b", "base-8b",
                     "base-iquest", "base-polaris", "base-qwen35", "base-xlam"),
            "control": True,
            "question": "what does each model achieve with no orchestration at all?"},
    "C1":  {"name": "single large, high quant", "arms": ("arm01",),
            "question": "does one strong model just win?"},
    "C2":  {"name": "single large + self-repair", "arms": ("arm02",),
            "question": "is a second opinion from itself enough?"},
    "C3":  {"name": "twin mid", "arms": ("arm03", "arm04"),
            "question": "two 7Bs vs one 14B at equal VRAM"},
    "C4":  {"name": "asymmetric pair", "arms": ("arm05", "arm06", "arm07"),
            "question": "where should the intelligence sit?"},
    "C5":  {"name": "hierarchy", "arms": ("arm08", "arm12"),
            "question": "does tiered escalation pay for its orchestration overhead?"},
    "C6":  {"name": "panel", "arms": ("arm09", "arm15"),
            "question": "does solution diversity beat single-model quality?"},
    "C7":  {"name": "critic/validator chain", "arms": ("arm10", "arm11"),
            "question": "does an LLM critic beat a test suite? (pairs against C9)"},
    "C8":  {"name": "small swarm", "arms": ("arm13", "arm14", "arm16", "arm17", "arm18"),
            "question": "is maximum concurrency ever right on 16 GB?"},
    "C9":  {"name": "test-driven repair",
            "arms": ("arm25",) + tuple(f"{b}-tdr" for b in TDR_BASES),
            "question": "tests as the critic -- the cheap-token hypothesis"},
    "C10": {"name": "sequential / on-demand", "arms": ("arm21", "arm22", "arm23"),
            "question": "residency vs swapping; the daemon shape"},
    "C11": {"name": "local->cloud escalation", "arms": ("arm19", "arm20", "arm24"),
            "question": "sparse arm + the full production hierarchy"},
}


def dense_arms() -> list[str]:
    """Ids admissible to the dense leaderboard.  SPEC 4.2: sparse never averages in."""
    return [i for i, r in RECIPES.items() if r.dense]


def sparse_arms() -> list[str]:
    return [i for i, r in RECIPES.items() if not r.dense]


def classes_of(arm_id: str) -> list[str]:
    return [c for c, meta in CLASSES.items() if arm_id in meta["arms"]]


def get(arm_id: str) -> Recipe:
    if arm_id in RECIPES:
        return RECIPES[arm_id]
    from farm.recipes.crew import CREW_RECIPES
    if arm_id in CREW_RECIPES:
        return CREW_RECIPES[arm_id]
    raise KeyError(
        f"unknown arm {arm_id!r}; known: {sorted(set(RECIPES) | set(CREW_RECIPES))}"
    ) from None


def manifest() -> list[dict]:
    """One row per arm -- what the gateway lists and the report indexes."""
    return [{
        "id": r.id, "name": r.name, "question": r.question,
        "compare_to": list(r.compare_to), "residency": r.residency,
        "dense": r.dense, "models": r.models, "slots": dict(r.slots),
        "classes": classes_of(r.id),
    } for r in RECIPES.values()]


__all__ = ["RECIPES", "CLASSES", "TDR_BASES", "TDR", "Recipe", "RecipeResult",
           "SelfCertificationError", "dense_arms", "sparse_arms", "classes_of",
           "get", "manifest"]

if __name__ == "__main__":
    import json
    print(json.dumps(manifest(), indent=2))
