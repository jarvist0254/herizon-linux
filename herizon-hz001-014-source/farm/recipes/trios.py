"""Arms 8-13 -- the 7B + 4B + 4B band.  This is the operator's headline shape,
and it gets NO privileged status (SPEC 0): six different topologies over the same
three slots, so that "the three-model farm works" can never be claimed without
saying *which* wiring of it worked.

All six carry identical VRAM cost.  Every difference between them is topology,
which is the only way the tournament can attribute a win to orchestration rather
than to capacity.
"""
from __future__ import annotations

from farm import config
from farm.recipes import prompts
from farm.recipes.base import (Agent, Recipe, RunContext, gather_agents, ok_results,
                               route_of, verdict_of)

_A7 = config.ANCHOR_7B
_SA = config.ANCHOR_SMALL_A
_SB = config.ANCHOR_SMALL_B


class Arm08(Recipe):
    """ARM 8 -- router -> worker -> coder.

    ONE QUESTION: does a LOCAL hierarchy (classify, then analyse, then implement)
    pay for its two extra hops?
    COMPARE AGAINST: arm 5 (router -> worker, one hop fewer). If arm 8 does not
    beat arm 5 the third stage is overhead, and the routing-policy tree in SPEC 7
    gets one level shallower."""

    id = "arm08"
    name = "7B+4B+4B router -> worker -> coder"
    question = "does a local hierarchy pay for its orchestration overhead?"
    compare_to = ("arm05", "arm12", "arm18")
    residency = "concurrent"
    default_slots = {"router": _SB, "worker": _A7, "coder": _SA}
    distinct_roles = (("router", "worker", "coder"),)

    async def execute(self, ctx: RunContext) -> str:
        router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER, temperature=0.0,
                       thinking=False,
                       response_schema=prompts.ROUTE_JSON_SCHEMA)
        data, _ = await router.json_say(f"Classify this task.\n\nTASK:\n{ctx.prompt}",
                                        phase="route", required=("route", "confidence"),
                                        max_tokens=400)
        route, conf = route_of(data)
        ctx.note("route", {"route": route, "confidence": conf,
                           "difficulty": data.get("difficulty")})

        worker = Agent(ctx, "worker", self.slots["worker"], prompts.PLANNER)
        analysis = await worker.work(
            f"{ctx.prompt}\n\n[router: {route}, confidence {conf:.2f}]",
            phase="analyse", max_steps=max(6, ctx.max_steps // 2), allow_write=False)

        coder = Agent(ctx, "coder", self.slots["coder"],
                      prompts.with_plan(prompts.CODER, analysis))
        out = await coder.work(ctx.prompt, phase="implement")
        # A 3B coder that produced nothing is a real outcome, but returning an
        # empty string would grade as silence rather than as a failed hand-off.
        return out or analysis


class Arm09(Recipe):
    """ARM 9 -- two solvers -> reviewer.

    ONE QUESTION: does a DEDICATED third reviewer beat the cross-review a
    two-model panel can do for free?
    COMPARE AGAINST: arm 4 (two solvers, cross-review, no third model) and
    arm 15 (three-way panel with no dedicated reviewer at all)."""

    id = "arm09"
    name = "7B+4B+4B two solvers -> reviewer"
    question = "does a dedicated reviewer beat free cross-review?"
    compare_to = ("arm04", "arm15", "arm13")
    residency = "concurrent"
    default_slots = {"solver_a": _A7, "solver_b": _SA, "reviewer": _SB}
    distinct_roles = (("solver_a", "solver_b", "reviewer"),)

    async def execute(self, ctx: RunContext) -> str:
        a = Agent(ctx, "solver_a", self.slots["solver_a"], prompts.SOLVER)
        b = Agent(ctx, "solver_b", self.slots["solver_b"], prompts.SOLVER)
        got = ok_results(await gather_agents([
            a.work(ctx.prompt, phase="solve-a"),
            b.work(ctx.prompt, phase="solve-b"),
        ]), ["solver_a", "solver_b"], ctx, "solve")
        if not got:
            return ""
        answers = dict(got)

        # The reviewer solved nothing, so it can rule on both without violating 9.3.
        reviewer = Agent(ctx, "reviewer", self.slots["reviewer"], prompts.CRITIC)
        packet = f"TASK:\n{ctx.prompt}"
        for label, text in got:
            packet = prompts.with_prior_work(packet, f"CANDIDATE {label.upper()}", text, 4000)
        packet += ("\n\nDecide which candidate is correct. Verify against the workspace. "
                   "Start your finish message with 'CHOICE: solver_a' or 'CHOICE: solver_b'.")
        ruling = await reviewer.work(packet, phase="review",
                                     max_steps=max(6, ctx.max_steps // 2))
        choice = _choice(ruling, list(answers))
        ctx.note("reviewer_choice", choice)
        ctx.note("reviewer_verdict", verdict_of(ruling))
        return answers.get(choice, got[0][1])


def _choice(text: str, labels: list[str]) -> str:
    import re
    m = re.findall(r"CHOICE\s*:\s*(\w+)", text or "", re.I)
    if m and m[-1].lower() in labels:
        return m[-1].lower()
    for lab in labels:                     # fall back to a bare mention
        if re.search(rf"\b{lab}\b", text or "", re.I):
            return lab
    return labels[0]


class Arm10(Recipe):
    """ARM 10 -- builder -> critic -> validator.

    ONE QUESTION: does an LLM critic plus an LLM validator beat a test suite?
    COMPARE AGAINST: arm 25 / any `*-tdr` variant. SPEC 10.4 pairs C7 against C9,
    and this arm is the C7 flagship: it is the most expensive way to check work
    that the tournament allows."""

    id = "arm10"
    name = "7B+4B+4B builder -> critic -> validator"
    question = "does an LLM critic chain beat a test suite? (C7 vs C9)"
    compare_to = ("arm25", "arm03", "arm11")
    residency = "concurrent"
    default_slots = {"builder": _A7, "critic": _SB, "validator": _SA}
    distinct_roles = (("builder", "critic", "validator"),)

    async def execute(self, ctx: RunContext) -> str:
        builder = Agent(ctx, "builder", self.slots["builder"], prompts.BUILDER)
        draft = await builder.work(ctx.prompt, phase="build")

        critic = Agent(ctx, "critic", self.slots["critic"], prompts.CRITIC)
        review = await critic.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "SOLUTION BY ANOTHER ENGINEER", draft),
            phase="critique", max_steps=max(5, ctx.max_steps // 3))
        ctx.note("critic_verdict", verdict_of(review))

        answer = draft
        if verdict_of(review) is False:
            answer = await builder.work(
                prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "DEFECTS TO FIX", review),
                phase="repair", max_steps=max(5, ctx.max_steps // 3)) or draft
            ctx.note("repair_ran", True)

        validator = Agent(ctx, "validator", self.slots["validator"], prompts.VALIDATOR)
        verdict = await validator.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "WHAT THE ENGINEER CLAIMS", answer),
            phase="validate", max_steps=max(5, ctx.max_steps // 3))
        ok = verdict_of(verdict)
        ctx.note("validator_status", ok)
        if ok is False:
            return f"{answer}\n\n[VALIDATOR: NOT_DONE]\n{verdict[:1200]}"
        return answer


class Arm11(Recipe):
    """ARM 11 -- planner -> executor -> validator.

    ONE QUESTION: does DECOMPOSED execution (plan, then do, then check) beat
    reviewing after the fact?
    COMPARE AGAINST: arm 10 (build first, criticise after) and arm 7 (same
    decomposition without the validator)."""

    id = "arm11"
    name = "7B+4B+4B planner -> executor -> validator"
    question = "does plan-then-execute beat build-then-review?"
    compare_to = ("arm10", "arm07", "arm14")
    residency = "concurrent"
    default_slots = {"planner": _A7, "executor": _SA, "validator": _SB}
    distinct_roles = (("planner", "executor", "validator"),)

    async def execute(self, ctx: RunContext) -> str:
        planner = Agent(ctx, "planner", self.slots["planner"], prompts.PLANNER)
        plan = await planner.work(ctx.prompt, phase="plan",
                                  max_steps=max(5, ctx.max_steps // 3), allow_write=False)
        ctx.note("plan_chars", len(plan))

        executor = Agent(ctx, "executor", self.slots["executor"],
                         prompts.with_plan(prompts.EXECUTOR, plan))
        done = await executor.work(ctx.prompt, phase="execute",
                                   max_steps=max(6, ctx.max_steps // 2))

        validator = Agent(ctx, "validator", self.slots["validator"], prompts.VALIDATOR)
        verdict = await validator.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}\n\nTHE PLAN WAS:\n{plan[:2500]}",
                                    "WHAT THE EXECUTOR CLAIMS", done),
            phase="validate", max_steps=max(5, ctx.max_steps // 3))
        ok = verdict_of(verdict)
        ctx.note("validator_status", ok)
        if ok is False:
            fixed = await executor.work(
                prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "VALIDATOR FINDINGS", verdict),
                phase="repair", max_steps=max(5, ctx.max_steps // 3))
            ctx.note("repair_ran", True)
            return fixed or done
        return done


class Arm12(Recipe):
    """ARM 12 -- router + two specialists.

    ONE QUESTION: does SKILL specialisation beat generalist capability at the
    same VRAM? The router picks which specialist owns the task outright.
    COMPARE AGAINST: arm 8 (same three slots wired as a pipeline instead of a
    switch) and arm 18 (the same idea with four smaller specialists)."""

    id = "arm12"
    name = "7B+4B+4B router + two specialists"
    question = "does skill specialisation beat generalist capability?"
    compare_to = ("arm08", "arm18", "arm16")
    residency = "concurrent"
    default_slots = {"router": _SB, "specialist_code": _A7, "specialist_repo": _SA}
    distinct_roles = (("router", "specialist_code", "specialist_repo"),)

    async def execute(self, ctx: RunContext) -> str:
        router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER, temperature=0.0,
                       thinking=False,
                       response_schema=prompts.ROUTE_JSON_SCHEMA)
        data, _ = await router.json_say(f"Classify this task.\n\nTASK:\n{ctx.prompt}",
                                        phase="route", required=("route", "confidence"),
                                        max_tokens=400)
        route, conf = route_of(data)
        # Low confidence routes to the STRONGER specialist, not to a coin flip.
        # That is the escalation controller's rule in miniature and it is why the
        # router prompt is forced to emit a calibrated number.
        pick = "specialist_repo" if (route == "repo_analysis" and conf >= 0.5) else "specialist_code"
        ctx.note("route", {"route": route, "confidence": conf, "dispatched_to": pick})
        system = (prompts.SPECIALIST_REPO if pick == "specialist_repo"
                  else prompts.SPECIALIST_PYTHON)
        agent = Agent(ctx, pick, self.slots[pick], system)
        return await agent.work(ctx.prompt, phase="specialist",
                                allow_write=(pick != "specialist_repo"))


class Arm13(Recipe):
    """ARM 13 -- two subagents -> coordinator (micro-swarm).

    ONE QUESTION: can a coordinator turn two weak parallel passes into one good
    answer, or does merging just launder two wrong answers into one?
    COMPARE AGAINST: arm 9 (same fan-out, but the third model REVIEWS instead of
    MERGING) and arm 17 (the same shape at four smaller models)."""

    id = "arm13"
    name = "7B+4B+4B two subagents -> coordinator"
    question = "does a coordinator merge subagents, or launder their errors?"
    compare_to = ("arm09", "arm17", "arm04")
    residency = "concurrent"
    default_slots = {"sub_a": _SA, "sub_b": _SB, "coordinator": _A7}
    distinct_roles = (("sub_a", "sub_b", "coordinator"),)

    async def execute(self, ctx: RunContext) -> str:
        a = Agent(ctx, "sub_a", self.slots["sub_a"], prompts.SPECIALIST_PYTHON)
        b = Agent(ctx, "sub_b", self.slots["sub_b"], prompts.SPECIALIST_DEBUG)
        got = ok_results(await gather_agents([
            a.work(f"{ctx.prompt}\n\n[your angle: implementation]", phase="sub-a",
                   max_steps=max(6, ctx.max_steps // 2)),
            b.work(f"{ctx.prompt}\n\n[your angle: root cause and risk]", phase="sub-b",
                   max_steps=max(6, ctx.max_steps // 2)),
        ]), ["sub_a", "sub_b"], ctx, "subagents")
        if not got:
            return ""

        coordinator = Agent(ctx, "coordinator", self.slots["coordinator"], prompts.COORDINATOR)
        packet = f"TASK:\n{ctx.prompt}"
        for label, text in got:
            packet = prompts.with_prior_work(packet, f"REPORT FROM {label.upper()}", text, 4000)
        ctx.note("coordinator_input_chars", len(packet))
        return await coordinator.work(packet, phase="coordinate",
                                      max_steps=max(6, ctx.max_steps // 2)) or got[0][1]
