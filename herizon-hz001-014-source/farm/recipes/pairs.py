"""Arms 3-7 -- two models.  The question every one of them asks is the same:
**where should the intelligence sit?**

Arms 3/4 spend both slots on mid models (SPEC class C3: two 7Bs vs one 14B at
roughly equal VRAM).  Arms 5/6/7 are deliberately asymmetric (class C4) and
differ only in which end of the pipeline gets the big model -- routing, building,
or judging.  Holding the topology fixed and moving the capability is the only way
to answer "is judgment or generation the expensive half?", which is the finding
the whole hierarchy design later depends on.
"""
from __future__ import annotations

import asyncio

from farm import config
from farm.recipes import prompts
from farm.recipes.base import (Agent, Recipe, RunContext, gather_agents, ok_results,
                               route_of, verdict_of)


class Arm03(Recipe):
    """ARM 3 -- 2x mid: builder + critic (different lineages).

    ONE QUESTION: is an INDEPENDENT critic worth a whole second model's VRAM?
    COMPARE AGAINST: arm 2 (same review, same model) and arm 1 (no review)."""

    id = "arm03"
    name = "2x7B builder + critic"
    question = "is an independent critic worth a second model's VRAM?"
    compare_to = ("arm02", "arm01", "arm10")
    residency = "concurrent"
    default_slots = {"builder": config.ANCHOR_7B, "critic": "qwen3-8b"}
    distinct_roles = (("builder", "critic"),)

    async def execute(self, ctx: RunContext) -> str:
        builder = Agent(ctx, "builder", self.slots["builder"], prompts.BUILDER)
        draft = await builder.work(ctx.prompt, phase="build")

        critic = Agent(ctx, "critic", self.slots["critic"], prompts.CRITIC)
        review = await critic.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}",
                                    "SOLUTION SUBMITTED BY ANOTHER ENGINEER", draft),
            phase="critique", max_steps=max(6, ctx.max_steps // 2))
        passed = verdict_of(review)
        ctx.note("critic_verdict", passed)
        if passed is not False:
            return draft

        fixed = await builder.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}\n\nYour solution was reviewed.",
                                    "DEFECTS THE REVIEWER FOUND", review),
            phase="repair", max_steps=max(6, ctx.max_steps // 2))
        ctx.note("repair_ran", True)
        return fixed or draft


class Arm04(Recipe):
    """ARM 4 -- 2x mid parallel panel with CROSS review.

    ONE QUESTION: does independent solution diversity beat a single stronger pass?
    COMPARE AGAINST: arm 1 (one 14B at similar VRAM) and arm 9 (a panel with a
    dedicated third-model reviewer).

    Selection is cross-review, never self-review: each member judges the OTHER's
    answer, and the winner is picked mechanically from those scores.  A panel
    that lets a member grade itself is not a panel, it is SPEC 9.3 with extra steps."""

    id = "arm04"
    name = "2x7B parallel panel"
    question = "does solution diversity beat single-model quality?"
    compare_to = ("arm01", "arm09", "arm15")
    residency = "concurrent"
    default_slots = {"solver_a": config.ANCHOR_7B, "solver_b": "qwen3-8b"}
    distinct_roles = (("solver_a", "solver_b"),)

    async def execute(self, ctx: RunContext) -> str:
        a = Agent(ctx, "solver_a", self.slots["solver_a"], prompts.SOLVER)
        b = Agent(ctx, "solver_b", self.slots["solver_b"], prompts.SOLVER)
        results = await gather_agents([
            a.work(ctx.prompt, phase="solve-a"),
            b.work(ctx.prompt, phase="solve-b"),
        ])
        answers = dict(ok_results(results, ["solver_a", "solver_b"], ctx, "solve"))
        if not answers:
            return ""
        if len(answers) == 1:
            ctx.note("panel_degraded", "only one solver survived")
            return next(iter(answers.values()))

        # cross review: a judges b, b judges a
        ja = Agent(ctx, "cross_judge_a", self.slots["solver_a"], prompts.REVIEWER_NO_TOOLS)
        jb = Agent(ctx, "cross_judge_b", self.slots["solver_b"], prompts.REVIEWER_NO_TOOLS)
        reviews = await gather_agents([
            ja.say(_judge_prompt(ctx.prompt, answers["solver_b"]), phase="cross-judge-b"),
            jb.say(_judge_prompt(ctx.prompt, answers["solver_a"]), phase="cross-judge-a"),
        ])
        got = dict(ok_results(reviews, ["score_b", "score_a"], ctx, "cross-judge"))
        scores = {"solver_a": _score(got.get("score_a", "")),
                  "solver_b": _score(got.get("score_b", ""))}
        ctx.note("cross_review_scores", scores)
        winner = max(scores, key=lambda k: (scores[k], k == "solver_a"))
        ctx.note("panel_winner", winner)
        return answers[winner]


def _judge_prompt(task: str, solution: str) -> str:
    return prompts.with_prior_work(
        f"TASK THE ENGINEER WAS GIVEN:\n{task}", "THEIR SOLUTION (not yours)", solution)


def _score(text: str) -> float:
    """SCORE: n out of a reviewer reply; PASS/FAIL as the fallback signal."""
    import re
    m = re.findall(r"\bSCORE\s*:\s*(\d+(?:\.\d+)?)", text or "", re.I)
    if m:
        return max(0.0, min(10.0, float(m[-1])))
    v = verdict_of(text)
    return 7.0 if v else (2.0 if v is False else 5.0)


# --------------------------------------------------------------------------
# C4 -- asymmetric pairs.  Same two model sizes, three different placements.
# --------------------------------------------------------------------------
class Arm05(Recipe):
    """ARM 5 -- small router -> large worker.

    ONE QUESTION: what does the MINIMUM orchestration overhead cost, and does a
    cheap classifier in front of a good worker buy anything at all?
    COMPARE AGAINST: arm 1 / a bare large worker -- arm 5 minus that difference
    is the price of the router.  Also the baseline for arm 8 (router -> worker ->
    coder): if arm 8 does not beat arm 5, the extra hop is pure overhead."""

    id = "arm05"
    name = "7B+4B small router -> large worker"
    question = "what does minimal orchestration cost, and does routing pay for itself?"
    compare_to = ("arm01", "arm08", "arm18")
    residency = "concurrent"
    default_slots = {"router": config.ANCHOR_SMALL_B, "worker": config.ANCHOR_7B}
    distinct_roles = (("router", "worker"),)

    async def execute(self, ctx: RunContext) -> str:
        router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER,
                       temperature=0.0, thinking=False,
                       response_schema=prompts.ROUTE_JSON_SCHEMA)
        data, raw = await router.json_say(
            f"Classify this task.\n\nTASK:\n{ctx.prompt}", phase="route",
            required=("route", "confidence"), max_tokens=400)
        route, conf = route_of(data)
        ctx.note("route", {"route": route, "confidence": conf,
                           "difficulty": data.get("difficulty"),
                           "needs_tools": data.get("needs_tools"),
                           "rationale": data.get("rationale"), "parsed": bool(data)})

        system = _system_for_route(route)
        worker = Agent(ctx, "worker", self.slots["worker"], system)
        brief = ctx.prompt
        if route:
            brief = (f"{ctx.prompt}\n\n[router: classified as {route} "
                     f"(confidence {conf:.2f})]")
        return await worker.work(brief, phase="solve")


def _system_for_route(route: str) -> str:
    return {
        "debugging": prompts.SPECIALIST_DEBUG,
        "repo_analysis": prompts.SPECIALIST_REPO,
        "planning": prompts.PLANNER,
        "trivial": prompts.BUILDER,
    }.get(route, prompts.BUILDER)


class Arm06(Recipe):
    """ARM 6 -- small builder -> large reviewer.

    ONE QUESTION: is JUDGMENT the expensive half? Generate cheaply, spend the
    capability on deciding whether the cheap output is right.
    COMPARE AGAINST: arm 7, which is this arm's mirror image (capability in the
    planner instead of the reviewer).  Arm 6 vs arm 7 at identical VRAM is the
    cleanest read in the tournament on where intelligence belongs."""

    id = "arm06"
    name = "7B+4B small builder -> large reviewer"
    question = "is judgment the expensive half? (mirror of arm 7)"
    compare_to = ("arm07", "arm05", "arm03")
    residency = "concurrent"
    default_slots = {"builder": config.ANCHOR_SMALL_B, "reviewer": config.ANCHOR_7B}
    distinct_roles = (("builder", "reviewer"),)

    async def execute(self, ctx: RunContext) -> str:
        builder = Agent(ctx, "builder", self.slots["builder"], prompts.BUILDER)
        draft = await builder.work(ctx.prompt, phase="build")

        reviewer = Agent(ctx, "reviewer", self.slots["reviewer"], prompts.CRITIC)
        review = await reviewer.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}",
                                    "SOLUTION SUBMITTED BY A JUNIOR ENGINEER", draft),
            phase="review", max_steps=max(6, ctx.max_steps // 2))
        passed = verdict_of(review)
        ctx.note("reviewer_verdict", passed)
        if passed is not False:
            return draft
        # The expensive model found the defect; it also repairs it -- the cheap
        # builder already demonstrated it cannot see the problem.
        fixed = await reviewer.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}\n\nRepair the defects you found.",
                                    "YOUR REVIEW", review),
            phase="repair", max_steps=max(6, ctx.max_steps // 2))
        ctx.note("repair_by", "reviewer")
        return fixed or draft


class Arm07(Recipe):
    """ARM 7 -- large planner -> small executor.

    ONE QUESTION: is REASONING the expensive half? Concentrate capability in the
    plan and let a cheap model type.
    COMPARE AGAINST: arm 6 (its mirror) and arm 11 (same idea plus a validator)."""

    id = "arm07"
    name = "7B+4B large planner -> small executor"
    question = "is reasoning the expensive half? (mirror of arm 6)"
    compare_to = ("arm06", "arm11", "arm21")
    residency = "concurrent"
    default_slots = {"planner": config.ANCHOR_7B, "executor": config.ANCHOR_SMALL_B}
    distinct_roles = (("planner", "executor"),)

    async def execute(self, ctx: RunContext) -> str:
        planner = Agent(ctx, "planner", self.slots["planner"], prompts.PLANNER)
        plan = await planner.work(ctx.prompt, phase="plan",
                                  max_steps=max(6, ctx.max_steps // 2),
                                  allow_write=False)
        ctx.note("plan_chars", len(plan))
        executor = Agent(ctx, "executor", self.slots["executor"],
                         prompts.with_plan(prompts.EXECUTOR, plan))
        return await executor.work(ctx.prompt, phase="execute")
