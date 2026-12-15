"""Arms 21-23 -- residency as the variable (SPEC class C10).

The dense arms all assume co-residency.  These three buy quality with TIME
instead of VRAM: load a model, use it, evict it, load the next.  The tax is
`swap_s` and it is charged to the arm's wall clock, because an architecture that
hides its load latency is not describing the machine the operator uses.

**Eviction is asserted, never assumed.** `base.evict_all` reads
`runtime.loaded_models()` after the stop and raises `ResidencyError` if anything
is still resident.  An arm that claims to be sequential while its models stayed
loaded measured concurrent residency under a sequential label -- worse than no
datapoint, because it looks like a finding.

Arm 23 is the exception in the other direction: it PINS its router with
`keep_alive=-1` and the envelope deliberately skips `stop_all_models()` for it.
That is the always-on daemon shape, and evicting the router on exit would be
measuring a different architecture.
"""
from __future__ import annotations

from farm import config
from farm.recipes import prompts
from farm.recipes.base import (Agent, Recipe, RunContext, route_of, swap_to,
                               evict_all, verdict_of)


class Arm21(Recipe):
    """ARM 21 -- sequential large + small: plan -> UNLOAD -> execute.

    ONE QUESTION: is VRAM swapping cheaper than residency? The same topology as
    arm 7, run one model at a time.
    COMPARE AGAINST: arm 7 exactly. Identical roles, identical models, identical
    prompts -- the ONLY difference is residency, so (arm7 wall_s - arm21 wall_s)
    is the swap tax and (arm7 vram_peak - arm21 vram_peak) is what it bought."""

    id = "arm21"
    name = "sequential large + small (plan -> unload -> execute)"
    question = "is VRAM swapping cheaper than residency? (residency-only delta vs arm 7)"
    compare_to = ("arm07",)
    residency = "sequential"
    default_slots = {"planner": config.ANCHOR_7B, "executor": config.ANCHOR_SMALL_A}
    distinct_roles = (("planner", "executor"),)

    def _require_fit(self) -> dict:
        # Sequential by construction: admission only has to prove the LARGEST
        # single model fits, not the sum.  Asking for the sum would refuse an
        # arm whose entire premise is that it never holds both.
        from farm import runtime
        detail = runtime.require_fit([max(self.models,
                                          key=lambda k: config.MODELS[k].footprint_mib())])
        detail["mode"] = "sequential"
        detail["note"] = "arm is sequential by design; admission checks the largest model only"
        return detail

    async def execute(self, ctx: RunContext) -> str:
        planner = Agent(ctx, "planner", self.slots["planner"], prompts.PLANNER,
                        keep_alive=0)
        await evict_all(ctx, label="cold-start")
        plan = await planner.work(ctx.prompt, phase="plan",
                                  max_steps=max(5, ctx.max_steps // 3), allow_write=False)
        ctx.note("plan_chars", len(plan))

        executor = Agent(ctx, "executor", self.slots["executor"],
                         prompts.with_plan(prompts.EXECUTOR, plan), keep_alive=0)
        await swap_to(ctx, executor, label="plan->execute")
        return await executor.work(ctx.prompt, phase="execute")


class Arm22(Recipe):
    """ARM 22 -- sequential specialists: load the model appropriate to each phase.

    ONE QUESTION: what is the MAXIMUM quality obtainable in a fixed VRAM budget
    if you are willing to pay a swap per phase?
    COMPARE AGAINST: arm 12/16 (the same specialisation, held concurrent) and
    arm 21 (one swap instead of three). Three swaps is also the stress case for
    the swap-tax measurement itself."""

    id = "arm22"
    name = "sequential specialists"
    question = "max quality in fixed VRAM, if you pay a swap per phase"
    compare_to = ("arm21", "arm16", "arm12")
    residency = "sequential"
    default_slots = {"router": "router-0.6b", "analyst": config.ANCHOR_SMALL_B,
                     "coder": config.ANCHOR_7B, "tester": config.ANCHOR_SMALL_A}
    distinct_roles = (("router", "analyst", "coder", "tester"),)

    def _require_fit(self) -> dict:
        from farm import runtime
        detail = runtime.require_fit([max(self.models,
                                          key=lambda k: config.MODELS[k].footprint_mib())])
        detail["mode"] = "sequential"
        detail["note"] = "arm is sequential by design; admission checks the largest model only"
        return detail

    async def execute(self, ctx: RunContext) -> str:
        await evict_all(ctx, label="cold-start")

        router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER,
                       temperature=0.0, keep_alive=0, thinking=False,
                       response_schema=prompts.ROUTE_JSON_SCHEMA)
        data, _ = await router.json_say(f"Classify this task.\n\nTASK:\n{ctx.prompt}",
                                        phase="route", required=("route", "confidence"),
                                        max_tokens=400)
        route, conf = route_of(data)
        ctx.note("route", {"route": route, "confidence": conf})

        analyst = Agent(ctx, "analyst", self.slots["analyst"], prompts.SPECIALIST_DEBUG,
                        keep_alive=0)
        await swap_to(ctx, analyst, label="route->analyse")
        analysis = await analyst.work(f"{ctx.prompt}\n\n[router: {route}]", phase="analyse",
                                      max_steps=max(4, ctx.max_steps // 4), allow_write=False)

        coder = Agent(ctx, "coder", self.slots["coder"],
                      prompts.with_plan(prompts.CODER, analysis), keep_alive=0)
        await swap_to(ctx, coder, label="analyse->code")
        built = await coder.work(ctx.prompt, phase="code",
                                 max_steps=max(6, ctx.max_steps // 2))

        tester = Agent(ctx, "tester", self.slots["tester"], prompts.SPECIALIST_TESTS,
                       keep_alive=0)
        await swap_to(ctx, tester, label="code->test")
        verified = await tester.work(
            prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "THE CHANGE THAT WAS MADE", built),
            phase="verify", max_steps=max(4, ctx.max_steps // 4))
        ctx.note("phases", 4)
        return f"{built}\n\n[VERIFICATION]\n{verified[:1200]}" if verified else built


class Arm23(Recipe):
    """ARM 23 -- resident small router + on-demand large specialist. THE DAEMON.

    ONE QUESTION: what is the always-on shape? A tiny router pinned with
    keep_alive=-1 answers instantly and costs a few hundred MiB forever; the
    expensive model is loaded only when the router says it is needed.
    COMPARE AGAINST: arm 5 (same two roles, both resident) and arm 21 (nothing
    resident). This is the arm scored on S/Wh and on CPU_TAX rather than on
    S/GPU-min -- SPEC 6 says the factory winner and the daemon winner are allowed
    to differ, and this arm is the daemon candidate.

    The envelope does NOT call stop_all_models() for residency='hybrid': evicting
    the pinned router on exit would measure a cold-start architecture and report
    it as a daemon."""

    id = "arm23"
    name = "resident small router + on-demand large (daemon)"
    question = "what does the always-on daemon shape cost, and what does it save?"
    compare_to = ("arm05", "arm21", "arm18")
    residency = "hybrid"
    default_slots = {"router": "router-0.6b", "specialist": config.ANCHOR_7B}
    distinct_roles = (("router", "specialist"),)

    #: below this the router does not get to decide; the specialist is loaded.
    #: PLACEHOLDER -- SPEC 7 requires every threshold be fitted from tournament data.
    ESCALATE_BELOW = 0.55

    def pinned_models(self) -> list[str]:
        return [self.slots["router"]]

    def _require_fit(self) -> dict:
        from farm import runtime
        detail = runtime.require_fit(self.models)
        detail["hybrid"] = {"pinned": [self.slots["router"]],
                            "on_demand": [self.slots["specialist"]]}
        return detail

    async def execute(self, ctx: RunContext) -> str:
        router = Agent(ctx, "router", self.slots["router"], prompts.ROUTER,
                       temperature=0.0, keep_alive=-1, thinking=False,
                       response_schema=prompts.ROUTE_JSON_SCHEMA)
        await router.pin()
        ctx.note("router_pinned", {"model": self.slots["router"], "keep_alive": -1})

        data, _ = await router.json_say(f"Classify this task.\n\nTASK:\n{ctx.prompt}",
                                        phase="route", required=("route", "confidence"),
                                        max_tokens=400)
        route, conf = route_of(data)
        escalate = conf < self.ESCALATE_BELOW or route not in ("trivial",)
        ctx.note("route", {"route": route, "confidence": conf,
                           "escalated_to_specialist": escalate,
                           "threshold": self.ESCALATE_BELOW,
                           "threshold_status": "PLACEHOLDER, to be fitted (SPEC 7)"})

        if not escalate:
            # The whole daemon value proposition: a task the router is confident
            # is trivial never wakes the big model, so its VRAM cost stays zero.
            answer = await router.say(
                f"Answer this directly and briefly.\n\nTASK:\n{ctx.prompt}",
                phase="router-answers-directly")
            ctx.note("specialist_loaded", False)
            return answer

        specialist = Agent(ctx, "specialist", self.slots["specialist"], prompts.BUILDER,
                           keep_alive=0)
        answer = await specialist.work(
            f"{ctx.prompt}\n\n[router: {route}, confidence {conf:.2f}]", phase="specialist")
        # On-demand means on-demand: release the specialist, keep the router pinned.
        await specialist.evict()
        ctx.note("specialist_loaded", True)
        ctx.note("specialist_released", True)
        return answer
