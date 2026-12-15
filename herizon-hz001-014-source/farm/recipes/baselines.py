"""Single-model controls -- the denominators every multi-agent claim needs.

PLAN Phase 4 requires raw single-model runs before any architecture is credited
with anything: "better than a 7B alone" is meaningless until a 7B alone has been
measured on the same 30 tasks with the same tools and the same grader.

They are arm 1's topology (one agent, one tool loop) with a different model in
the slot, so the only variable between `base-7b` and `arm01` is model size --
which is exactly the comparison the tournament exists to make.

These are also what the gateway serves as `farm/fast` and `farm/coder`: an IDE
user asking for "just the coder, no orchestration" wants precisely the control
arm, and pointing both at the same object means the number the tournament
produces describes the thing PyCharm actually runs.
"""
from __future__ import annotations

from farm.recipes.single import Arm01

#: model key -> (arm id, human name).  Ordered cheapest first.
BASELINE_SLATE: dict[str, tuple[str, str]] = {
    "coder-3b":   ("base-3b",      "single 3B coder"),
    "qwen3-4b":   ("base-4b",      "single 4B (thinking)"),
    "gemma-4b":   ("base-gemma4b", "single 4B (sliding-window, no tools)"),
    "coder-7b":   ("base-7b",      "single 7B coder -- THE anchor control"),
    "qwen3-8b":   ("base-8b",      "single 8B (reasoning)"),
    "iquest-7b":  ("base-iquest",  "single 7B, fourth lineage, CLI-agent targeted"),
    "polaris-4b": ("base-polaris", "single 4B NEGATIVE CONTROL -- claim under test"),
    "qwen35-4b":  ("base-qwen35",  "single 4B -- polaris's own base, the control's control"),
    "xlam-3b-fc": ("base-xlam",    "single 3B TOOL-CALL SPECIALIST"),
}


#: What each control is the denominator FOR -- the arms whose claim is
#: "better than this model alone".
COMPARE_TO: dict[str, tuple[str, ...]] = {
    "coder-7b":   ("arm05", "arm08", "arm10", "arm25", "arm03"),
    "coder-3b":   ("arm17", "arm18", "arm16"),
    "qwen3-4b":   ("arm14", "arm15", "arm05"),
    "gemma-4b":   ("arm12", "arm16"),
    "qwen3-8b":   ("arm03", "arm04"),
    "iquest-7b":  ("base-7b",),
    "polaris-4b": ("base-qwen35",),
    "qwen35-4b":  ("base-polaris",),
    "xlam-3b-fc": ("base-3b", "arm18"),
}


def build_baselines() -> list:
    """One control arm per model.  Built from Arm01 so the topology is identical
    and the only thing that changes is which weights answer."""
    out = []
    for model_key, (arm_id, name) in BASELINE_SLATE.items():
        r = Arm01({"worker": model_key}, id=arm_id, name=name)
        # Controls, not competitors -- but they still name what they are the
        # denominator FOR.  An empty compare_to would say "this number stands
        # alone", and the entire point of a control is that it does not.
        r.question = f"what does {model_key} achieve with no orchestration at all?"
        r.compare_to = COMPARE_TO.get(model_key, ("arm01",))
        out.append(r)
    return out


BASELINES = build_baselines()
