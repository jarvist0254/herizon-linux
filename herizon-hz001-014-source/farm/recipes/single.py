"""Arms 1-2 -- one large model, with and without a second opinion from itself.

These two are the control group.  Every multi-model arm in the tournament has to
beat arm 1 at equal VRAM before "collaboration" means anything, and has to beat
arm 2 before "a SECOND model" means anything -- because arm 2 buys a review pass
for zero extra VRAM.
"""
from __future__ import annotations

from farm.recipes import prompts
from farm.recipes.base import Agent, Recipe, RunContext, verdict_of


class Arm01(Recipe):
    """ARM 1 -- single 14B agent.

    ONE QUESTION: does maximum intelligence per invocation just win?
    COMPARE AGAINST: everything. This is the denominator of the whole tournament,
    and specifically against arm 3/4 (two 7Bs at roughly the same VRAM)."""

    id = "arm01"
    name = "single 14B"
    question = "does maximum intelligence per invocation just win?"
    compare_to = ("arm03", "arm04", "arm25")
    residency = "concurrent"
    default_slots = {"worker": "coder-14b"}

    async def execute(self, ctx: RunContext) -> str:
        worker = Agent(ctx, "worker", self.slots["worker"], prompts.BUILDER)
        return await worker.work(ctx.prompt, phase="solve")


class Arm02(Recipe):
    """ARM 2 -- 14B builder -> self-review -> repair.

    ONE QUESTION: is a second opinion from ITSELF enough, or does the second
    opinion have to come from a different lineage?
    COMPARE AGAINST: arm 1 (no review at all) and arm 3 (the review comes from a
    different model).  Arm 2 minus arm 1 is the value of reviewing; arm 3 minus
    arm 2 is the value of *independence*.

    This arm is the ONE sanctioned exception to SPEC 9.3: self-review is the
    treatment under test, not an accident.  It is flagged in notes so no report
    can mistake it for a validated result -- the external grader still rules."""

    id = "arm02"
    name = "14B builder -> self-review -> repair"
    question = "is a second opinion from itself enough?"
    compare_to = ("arm01", "arm03", "arm25")
    residency = "concurrent"
    allow_self_review = True
    default_slots = {"worker": "coder-14b"}

    async def execute(self, ctx: RunContext) -> str:
        ctx.note("self_certified_review", True)
        ctx.note("spec_9_3_exception",
                 "self-review is this arm's treatment; grading remains external")
        key = self.slots["worker"]
        builder = Agent(ctx, "builder", key, prompts.BUILDER)
        draft = await builder.work(ctx.prompt, phase="build")

        reviewer = Agent(ctx, "self-reviewer", key, prompts.SELF_REVIEW)
        review = await reviewer.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "YOUR OWN SOLUTION", draft),
            phase="self-review", max_steps=max(6, ctx.max_steps // 2))
        passed = verdict_of(review)
        ctx.note("self_review_verdict", passed)
        if passed is not False:
            return draft

        repairer = Agent(ctx, "repairer", key, prompts.REPAIR)
        fixed = await repairer.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "DEFECTS FOUND IN REVIEW", review),
            phase="repair", max_steps=max(6, ctx.max_steps // 2))
        ctx.note("repair_ran", True)
        return fixed or draft
