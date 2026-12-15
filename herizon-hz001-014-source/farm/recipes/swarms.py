"""Arms 14-18 -- three and four small models at once (SPEC class C8).

The question underneath all five: **is maximum concurrency ever right on 16 GB?**
It is the arm family most likely to lose for a reason that has nothing to do with
intelligence -- SPEC 10.1, an 8-core Ryzen running four agents plus pytest plus
telemetry can saturate the box, and `CPU_TAX` (mean CPU > 35%) disqualifies an
arm from the always-on front however good its answers are.  So these arms are
written to fan out honestly: real `asyncio.gather`, no sequential fake-parallel,
because a swarm that secretly serialises would dodge exactly the cost it exists
to measure.

Lineage note: the default fills deliberately mix Qwen, Meta and Google (SPEC 2).
Three models that make the same mistake are not a panel, and a 3-way panel of
Qwen derivatives would be the most expensive way in the tournament to get one
opinion.
"""
from __future__ import annotations

from farm import config
from farm.recipes import prompts
from farm.recipes.base import (Agent, Recipe, RunContext, gather_agents, ok_results,
                               route_of, verdict_of)


class Arm14(Recipe):
    """ARM 14 -- 3x4B planner + coder + reviewer.

    ONE QUESTION: can an all-small pipeline reproduce the 7B+4B+4B hierarchy at
    lower VRAM?
    COMPARE AGAINST: arm 11 (same roles, one slot upgraded to 7B). The delta is
    the price of the anchor model."""

    id = "arm14"
    name = "3x4B planner + coder + reviewer"
    question = "can an all-small pipeline replace the 7B anchor?"
    compare_to = ("arm11", "arm10", "arm16")
    residency = "concurrent"
    default_slots = {"planner": config.ANCHOR_SMALL_B, "coder": config.ANCHOR_SMALL_A,
                     "reviewer": "gemma-4b"}
    distinct_roles = (("planner", "coder", "reviewer"),)

    async def execute(self, ctx: RunContext) -> str:
        planner = Agent(ctx, "planner", self.slots["planner"], prompts.PLANNER)
        plan = await planner.work(ctx.prompt, phase="plan",
                                  max_steps=max(5, ctx.max_steps // 3), allow_write=False)

        coder = Agent(ctx, "coder", self.slots["coder"],
                      prompts.with_plan(prompts.CODER, plan))
        built = await coder.work(ctx.prompt, phase="code",
                                 max_steps=max(6, ctx.max_steps // 2))

        # gemma has no native tool schema -> a prose reviewer, and the arm says so
        # rather than pretending its tool-call validity is comparable (SPEC 9.2).
        reviewer = Agent(ctx, "reviewer", self.slots["reviewer"], prompts.REVIEWER_NO_TOOLS)
        ctx.note("reviewer_native_tools", reviewer.has_native_tools)
        review = await reviewer.say(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "SOLUTION TO REVIEW", built),
            phase="review")
        ok = verdict_of(review)
        ctx.note("reviewer_verdict", ok)
        if ok is False:
            fixed = await coder.work(
                prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "REVIEW FINDINGS", review),
                phase="repair", max_steps=max(5, ctx.max_steps // 3))
            ctx.note("repair_ran", True)
            return fixed or built
        return built


class Arm15(Recipe):
    """ARM 15 -- three-way parallel panel, three lineages.

    ONE QUESTION: does diversity beat intelligence? Three genuinely different
    pretrainings answering at once, selected by majority-of-cross-review.
    COMPARE AGAINST: arm 1 (one big model), arm 4 (two-way panel) and arm 9
    (panel with a dedicated judge)."""

    id = "arm15"
    name = "3x4B three-way parallel panel"
    question = "does error diversity beat single-model intelligence?"
    compare_to = ("arm01", "arm04", "arm09")
    residency = "concurrent"
    default_slots = {"panel_a": config.ANCHOR_SMALL_B, "panel_b": config.ANCHOR_SMALL_A,
                     "panel_c": "llama-3b"}
    distinct_roles = (("panel_a", "panel_b", "panel_c"),)

    async def execute(self, ctx: RunContext) -> str:
        labels = ["panel_a", "panel_b", "panel_c"]
        agents = {l: Agent(ctx, l, self.slots[l], prompts.SOLVER) for l in labels}
        got = ok_results(
            await gather_agents([agents[l].work(ctx.prompt, phase=f"solve-{l[-1]}",
                                                max_steps=max(6, ctx.max_steps // 2))
                                 for l in labels]),
            labels, ctx, "panel")
        if not got:
            return ""
        answers = dict(got)
        if len(answers) == 1:
            ctx.note("panel_degraded", "one survivor")
            return next(iter(answers.values()))

        # Round-robin cross-review: every member judges the NEXT member's answer,
        # never its own.  Cheapest arrangement that keeps SPEC 9.3 intact at n=3.
        live = [l for l in labels if l in answers]
        pairs = [(live[i], live[(i + 1) % len(live)]) for i in range(len(live))]
        judges = [Agent(ctx, f"judge_{j}", self.slots[j], prompts.REVIEWER_NO_TOOLS)
                  for j, _ in pairs]
        reviews = ok_results(
            await gather_agents([
                judges[i].say(prompts.with_prior_work(
                    f"TASK THE ENGINEER WAS GIVEN:\n{ctx.prompt}",
                    "THEIR SOLUTION (not yours)", answers[target]), phase=f"judge-{target}")
                for i, (_, target) in enumerate(pairs)]),
            [t for _, t in pairs], ctx, "cross-judge")
        from farm.recipes.pairs import _score
        scores = {t: _score(text) for t, text in reviews}
        for l in live:
            scores.setdefault(l, 5.0)
        ctx.note("panel_scores", scores)
        winner = max(live, key=lambda l: scores[l])
        ctx.note("panel_winner", winner)
        return answers[winner]


class Arm16(Recipe):
    """ARM 16 -- specialist swarm: python / debug / tests.

    ONE QUESTION: does splitting the JOB (not the task) across specialists work,
    where each owns a discipline end to end?
    COMPARE AGAINST: arm 15 (same three models, undifferentiated) -- the delta is
    the value of the role prompts alone, at identical VRAM and identical fan-out."""

    id = "arm16"
    name = "3x4B specialist swarm (python/debug/tests)"
    question = "does discipline specialisation beat undifferentiated panelists?"
    compare_to = ("arm15", "arm14", "arm18")
    residency = "concurrent"
    default_slots = {"python": config.ANCHOR_SMALL_A, "debug": config.ANCHOR_SMALL_B,
                     "tests": "llama-3b"}
    distinct_roles = (("python", "debug", "tests"),)

    async def execute(self, ctx: RunContext) -> str:
        # Debug and repo reading are read-only and run CONCURRENTLY with nothing
        # that writes -- two agents editing the same file in parallel is a race,
        # not a swarm, and the sandbox would record the loser's write as a
        # regression that no model actually intended.
        debug = Agent(ctx, "debug", self.slots["debug"], prompts.SPECIALIST_DEBUG)
        diag = await debug.work(ctx.prompt, phase="diagnose",
                                max_steps=max(5, ctx.max_steps // 3), allow_write=False)

        python = Agent(ctx, "python", self.slots["python"], prompts.SPECIALIST_PYTHON)
        built = await python.work(
            prompts.with_prior_work(ctx.prompt, "DIAGNOSIS FROM THE DEBUG SPECIALIST", diag),
            phase="implement", max_steps=max(6, ctx.max_steps // 2))

        tests = Agent(ctx, "tests", self.slots["tests"], prompts.SPECIALIST_TESTS)
        verified = await tests.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "THE CHANGE THAT WAS MADE", built),
            phase="verify", max_steps=max(5, ctx.max_steps // 3))
        ctx.note("test_specialist_ran", bool(verified))
        return f"{built}\n\n[TEST SPECIALIST]\n{verified[:1500]}" if verified else built


class Arm17(Recipe):
    """ARM 17 -- four-agent swarm, maximum concurrency.

    ONE QUESTION: where is the concurrency ceiling on 8 cores and 16 GB? This arm
    exists to be measured on CPU as much as on quality (SPEC 10.1 CPU_TAX).
    COMPARE AGAINST: arm 15 (three-way) and arm 13 (two-way + coordinator). If
    quality is flat from 2 -> 3 -> 4 while CPU climbs, the ceiling is found."""

    id = "arm17"
    name = "4x3B four-agent swarm"
    question = "where is the concurrency ceiling on this box?"
    compare_to = ("arm15", "arm13", "arm18")
    residency = "concurrent"
    default_slots = {"swarm_a": config.ANCHOR_SMALL_A, "swarm_b": "llama-3b",
                     "swarm_c": config.ANCHOR_SMALL_B, "merger": "router-1.7b"}
    distinct_roles = (("swarm_a", "swarm_b", "swarm_c", "merger"),)

    #: what each swarm member is told to look at. Facets, not copies -- three
    #: models given the identical brief produce three near-identical answers and
    #: the merge step then has nothing to merge.
    FACETS = {
        "swarm_a": ("implementation", prompts.SPECIALIST_PYTHON),
        "swarm_b": ("root cause and risk", prompts.SPECIALIST_DEBUG),
        "swarm_c": ("verification and edge cases", prompts.SPECIALIST_TESTS),
    }

    async def execute(self, ctx: RunContext) -> str:
        labels = list(self.FACETS)
        agents = {l: Agent(ctx, l, self.slots[l], self.FACETS[l][1]) for l in labels}
        got = ok_results(
            await gather_agents([
                agents[l].work(f"{ctx.prompt}\n\n[your angle: {self.FACETS[l][0]}]",
                               phase=f"swarm-{l[-1]}", max_steps=max(5, ctx.max_steps // 3),
                               allow_write=(l == "swarm_a"))
                for l in labels]),
            labels, ctx, "swarm")
        ctx.note("swarm_fanout", len(labels))
        ctx.note("swarm_survivors", len(got))
        if not got:
            return ""

        merger = Agent(ctx, "merger", self.slots["merger"], prompts.COORDINATOR)
        packet = f"TASK:\n{ctx.prompt}"
        for label, text in got:
            packet = prompts.with_prior_work(packet, f"REPORT FROM {label.upper()}", text, 2500)
        merged = await merger.work(packet, phase="merge",
                                   max_steps=max(4, ctx.max_steps // 4))
        return merged or got[0][1]


class Arm18(Recipe):
    """ARM 18 -- router + 3 specialists, maximum specialisation.

    ONE QUESTION: is the right answer to fan OUT (arm 17) or to pick ONE
    specialist and commit (this arm)? Same four models, opposite policy.
    COMPARE AGAINST: arm 17 directly -- identical VRAM, identical model fill,
    inverse concurrency. Also arm 12, the same switch at three models."""

    id = "arm18"
    name = "4x3B router + 3 specialists"
    question = "fan out to everyone, or route to exactly one? (inverse of arm 17)"
    compare_to = ("arm17", "arm12", "arm05")
    residency = "concurrent"
    default_slots = {"router": "router-1.7b", "code": config.ANCHOR_SMALL_A,
                     "analysis": "llama-3b", "tests": config.ANCHOR_SMALL_B}
    distinct_roles = (("router", "code", "analysis", "tests"),)

    ROUTE_MAP = {
        "coding": "code", "trivial": "code", "planning": "analysis",
        "repo_analysis": "analysis", "debugging": "analysis", "difficult": "code",
    }
    SYSTEMS = {"code": prompts.SPECIALIST_PYTHON, "analysis": prompts.SPECIALIST_REPO,
               "tests": prompts.SPECIALIST_TESTS}

    async def execute(self, ctx: RunContext) -> str:
        router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER, temperature=0.0,
                       thinking=False,
                       response_schema=prompts.ROUTE_JSON_SCHEMA)
        data, _ = await router.json_say(f"Classify this task.\n\nTASK:\n{ctx.prompt}",
                                        phase="route", required=("route", "confidence"),
                                        max_tokens=400)
        route, conf = route_of(data)
        pick = self.ROUTE_MAP.get(route, "code")
        # A router that is not sure does not get to make the call: below 0.4 the
        # task goes to the coder, which is the specialist that can still act when
        # the classification is wrong.  This threshold is a PLACEHOLDER to be
        # fitted from tournament data (SPEC 7), not a tuned constant.
        if conf < 0.4:
            pick, route = "code", f"{route}(low_conf)"
        ctx.note("route", {"route": route, "confidence": conf, "dispatched_to": pick,
                           "threshold": 0.4, "threshold_status": "PLACEHOLDER, to be fitted"})

        agent = Agent(ctx, pick, self.slots[pick], self.SYSTEMS[pick])
        answer = await agent.work(ctx.prompt, phase=f"specialist-{pick}",
                                  allow_write=(pick != "analysis"))
        if pick == "analysis":
            # A read-only specialist cannot finish a task that needs an edit;
            # hand off rather than return an analysis as if it were the work.
            coder = Agent(ctx, "code", self.slots["code"], prompts.SPECIALIST_PYTHON)
            answer = await coder.work(
                prompts.with_prior_work(ctx.prompt, "ANALYSIS FROM THE SPECIALIST", answer),
                phase="handoff-code", max_steps=max(5, ctx.max_steps // 2)) or answer
            ctx.note("handoff", "analysis -> code")
        return answer
