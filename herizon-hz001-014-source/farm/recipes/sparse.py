"""Arms 19-20 -- sparse MoE, quarantined from the dense leaderboard.

SPEC 4.2, and this is the whole reason these two live in their own module:
**3B activated is not 3B stored.** A 30B-A3B model activates ~3B parameters per
token but the other 27B still has to exist somewhere, and on a 16 GB card that
somewhere is system RAM across PCIe.  So these arms answer a different question
from every other arm in the tournament:

  dense  -- how much capability can 16 GB of RESIDENT weights produce?
  sparse -- how much capability can 16 GB + offload produce while activating few
            parameters per token?

Two consequences, both enforced here rather than left to the report:

1. `dense = False`.  The flag rides on the RecipeResult, so a row cannot be
   averaged into the dense front by a later script that forgot the rule.
2. Two extra mandatory instruments -- PCIe rx/tx and PER-CORE CPU -- via
   `base.SparseProbe`, wired by the envelope because `dense=False`.  Without
   them a sparse arm can look spectacular on active-parameter count and be
   unusable on this box, and the operator's binding constraint is "do not hammer
   the CPU."  A sparse result reported without the probe is not a weaker result;
   it is an uninterpretable one.

VRAM honesty: `moe-30b-a3b` is ~18.5 GiB of weights against 16.3 GiB total. It
CANNOT be resident. `require_fit` will refuse it, and that refusal is the correct
first datapoint, not a bug to route around -- so these arms let the VRAMError
propagate rather than quietly downgrading.
"""
from __future__ import annotations

from farm.recipes import prompts
from farm.recipes.base import Agent, Recipe, RunContext


class _Sparse(Recipe):
    dense = False
    residency = "sequential"       # it cannot be co-resident with anything

    def repair_model(self) -> str:
        return self.slots["moe"]


class Arm19(_Sparse):
    """ARM 19 -- sparse MoE, single agent, no tools.

    ONE QUESTION: does low ACTIVE-parameter count buy real capability on a card
    that cannot hold the model?
    COMPARE AGAINST: arm 1 (dense single large) -- but ONLY as a cross-class
    note, never averaged. The comparison that matters is arm 19 vs arm 20: same
    weights, with and without a tool loop."""

    id = "arm19"
    name = "sparse MoE single agent"
    question = "does active-parameter count survive contact with PCIe?"
    compare_to = ("arm20", "arm01")
    default_slots = {"moe": "moe-30b-a3b"}

    async def execute(self, ctx: RunContext) -> str:
        ctx.note("sparse_class", "SPEC 4.2 -- never averaged into the dense leaderboard")
        agent = Agent(ctx, "moe", self.slots["moe"], prompts.BUILDER)
        return await agent.work(ctx.prompt, phase="solve")


class Arm20(_Sparse):
    """ARM 20 -- sparse MoE driving an agentic tool loop.

    ONE QUESTION: is a partially offloaded MoE usable for TERMINAL work, where
    every tool result re-runs the prompt through the expert-routing machinery?
    COMPARE AGAINST: arm 19 (same model, single shot). The delta is what expert
    movement costs when the context is rewritten twenty times instead of once --
    which is exactly the workload the sparse model cards are sold on and never
    measured against."""

    id = "arm20"
    name = "sparse MoE agentic tool loop"
    question = "does an offloaded MoE survive a 20-step tool loop?"
    compare_to = ("arm19", "arm05", "arm08")
    default_slots = {"moe": "moe-30b-a3b"}

    async def execute(self, ctx: RunContext) -> str:
        ctx.note("sparse_class", "SPEC 4.2 -- never averaged into the dense leaderboard")
        agent = Agent(ctx, "moe", self.slots["moe"], prompts.BUILDER)
        answer = await agent.work(ctx.prompt, phase="agent-loop",
                                  max_steps=ctx.max_steps)
        # Steps are the load-bearing number for this arm: PCIe cost scales with
        # the number of forward passes, not with the number of output tokens.
        steps = sum(int(getattr(s, "steps", 0) or 0) for s in ctx.stats)
        ctx.note("tool_loop_steps", steps)
        return answer
