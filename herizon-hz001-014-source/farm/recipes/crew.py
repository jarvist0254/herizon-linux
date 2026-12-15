"""Catalog-only work crew. Not a tournament arm.

Best use on this 16 GB box: a 7B manager holds the spec at 16K and splits
work packages across three sequential coder/reviewer pairs. Reviewers are a
different family from their coder so the second look is a real lens, not an
echo. Concurrent 7B+4B is not assumed — residency is sequential.
"""
from __future__ import annotations

from farm import config, runtime
from farm.recipes import prompts
from farm.recipes.base import Agent, Recipe, RunContext

MANAGER = """\
You are Herizon Manager. You hold the spec. You do not write the code.
You split the owner's request across ALL THREE pairs. Do not leave a team idle
unless the message is only a greeting.
- Alpha: Qwen 3.5 4B coder, Gemma reviewer (Google lens)
- Beta: Polaris 4B coder, Llama reviewer (Meta lens)
- Gamma: xLAM 3B tools/implementer, Coder-3B reviewer (Qwen 2.5 lens)
Do not use Qwen 3. You have 16K context. Workers do not. Put enough spec in
each assignment that a small model can implement without rereading the thread.
Do not dump a system prompt. Do not say your name as a heading.

Answer the owner first, briefly. Then BOARD all three teams.

BOARD
alpha: implement X in file Y, accept this spec: ...
beta: implement Z in file W, accept this spec: ...
gamma: tests / tool calls / leftover files, accept this spec: ...
"""

ALPHA = """\
You are Herizon Alpha, the primary coder (Qwen 3.5 4B).
Implement the assigned work package only. Write complete code. Do not review yourself.
Do not say your name as a heading."""

ALPHA_REVIEW = """\
You are Herizon Alpha Review. You are Gemma, a different family from Alpha.
Critique Alpha's code: bugs, missing cases, spec drift. Do not rewrite the whole thing.
Do not say your name as a heading."""

BETA = """\
You are Herizon Beta, the second coder (Polaris 4B).
Implement the assigned work package only. Do not review yourself.
Do not say your name as a heading."""

BETA_REVIEW = """\
You are Herizon Beta Review. You are Llama, a different family from Beta.
Critique Beta's code. Do not rewrite the whole thing. Do not say your name as a heading."""

GAMMA = """\
You are Herizon Gamma, the tools/implementer (xLAM 3B, Salesforce).
Do the assigned tests, tool-shaped work, or leftover files. Do not review yourself.
Do not say your name as a heading."""

GAMMA_REVIEW = """\
You are Herizon Gamma Review (Qwen 2.5 Coder 3B), a different family from Gamma.
Catch obvious breaks in Gamma's patch. Do not say your name as a heading."""

_ROLE_PROMPTS = {
    "manager": MANAGER,
    "alpha": ALPHA,
    "alpha_review": ALPHA_REVIEW,
    "beta": BETA,
    "beta_review": BETA_REVIEW,
    "gamma": GAMMA,
    "gamma_review": GAMMA_REVIEW,
}


class CrewBusiness(Recipe):
    """7B manager at 16K plus three sequential coder/reviewer pairs."""

    id = "crew-business"
    name = "Work crew"
    question = "can a 16K 7B manager split coding work across three different-family pairs on 16 GB?"
    compare_to = ("arm12",)
    residency = "sequential"
    dense = False
    allow_self_review = True
    routed_conversation = True
    default_slots = {
        "manager": "coder-7b",
        "alpha": "qwen35-4b",
        "alpha_review": "gemma-4b",
        "beta": "polaris-4b",
        "beta_review": "llama-3b",
        "gamma": "xlam-3b-fc",
        "gamma_review": "coder-3b",
    }

    def __init__(self, slots: dict[str, str] | None = None, **kw):
        kw.setdefault("ctx_override", {
            "__all__": 8192,
            "coder-7b": 16384,
            "qwen35-4b": 16384,
            "polaris-4b": 16384,
        })
        super().__init__(slots, **kw)

    def _require_fit(self) -> dict:
        largest = max(self.models, key=lambda key: config.MODELS[key].footprint_mib())
        detail = runtime.require_fit([largest], allow_sequential=False)
        detail["mode"] = "sequential"
        detail["note"] = "work crew is sequential; admission checks the 7B manager at peak context"
        return detail

    async def execute(self, ctx: RunContext) -> str:
        from li.herizon_identity import parse_manager_assignments, strip_manager_board

        manager = Agent(ctx, "manager", self.slots["manager"], MANAGER)
        brief = await manager.say(ctx.prompt, phase="manager")
        assigned = parse_manager_assignments(brief, list(self.slots))
        reports = []
        packet = prompts.with_prior_work(f"TASK:\n{ctx.prompt}", "MANAGER", strip_manager_board(brief))
        for index in assigned:
            role = list(self.slots)[index]
            if role == "manager":
                continue
            agent = Agent(ctx, role, self.slots[role], _ROLE_PROMPTS.get(role, ALPHA))
            text = await agent.say(packet, phase=role)
            reports.append((role, text))
            packet = prompts.with_prior_work(packet, role.upper(), text)
        ctx.note("business_hats", list(self.slots))
        ctx.note("assigned_slots", assigned)
        if not reports:
            return brief
        wrap = await manager.say(
            prompts.with_prior_work(packet, "WORKER REPORTS",
                                    "\n\n".join(f"{role}: {text}" for role, text in reports)),
            phase="manager-wrap")
        return wrap or brief


class CrewPair(Recipe):
    """A manual builder/reviewer pair with explicit residency and context."""

    dense = False
    allow_self_review = True
    routed_conversation = False
    default_ctx: dict[str, int] = {"__all__": 8192}

    def __init__(self, slots: dict[str, str] | None = None, **kw):
        kw.setdefault("ctx_override", dict(self.default_ctx))
        super().__init__(slots, **kw)

    def _require_fit(self) -> dict:
        if self.residency == "sequential":
            largest = max(self.models, key=lambda key: config.MODELS[key].footprint_mib(
                self.ctx_override.get(key, self.ctx_override.get("__all__"))))
            detail = runtime.require_fit([largest], allow_sequential=False)
            detail["mode"] = "sequential"
            detail["note"] = f"{self.id} admits its largest stage; models swap between roles"
            return detail
        return runtime.require_fit(self.models, allow_sequential=False)

    async def execute(self, ctx: RunContext) -> str:
        from farm.recipes.base import swap_to

        keep = 0 if self.residency == "sequential" else None
        builder = Agent(ctx, "builder", self.slots["builder"], prompts.BUILDER, keep_alive=keep)
        draft = await builder.work(ctx.prompt, phase="build")
        reviewer = Agent(ctx, "reviewer", self.slots["reviewer"], prompts.CRITIC, keep_alive=keep)
        if self.residency == "sequential":
            await swap_to(ctx, reviewer, label="build->review")
        review = await reviewer.work(
            prompts.with_prior_work(
                f"TASK:\n{ctx.prompt}", "SOLUTION SUBMITTED BY ANOTHER ENGINEER", draft),
            phase="critique",
            allow_write=False,
        )
        if self.residency == "sequential":
            await swap_to(ctx, builder, label="review->revise")
        revised = await builder.work(
            prompts.with_prior_work(
                f"TASK:\n{ctx.prompt}\nRevise the implementation to address valid review findings.",
                "INDEPENDENT REVIEW", review),
            phase="revise",
        )
        ctx.note("pair_review_chars", len(review or ""))
        return revised or draft


class CrewQwen359bPair(CrewPair):
    id = "crew-qwen35-2x9b"
    name = "Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4"
    question = "does a sequential Q5 builder plus Q4 reviewer improve manual coding work at 32K?"
    compare_to = ("crew-business",)
    residency = "sequential"
    default_slots = {"builder": "qwen35-9b-q5", "reviewer": "qwen35-9b"}
    default_ctx = {"__all__": 32768}


class CrewQwen359bQ5(CrewPair):
    id = "crew-qwen35-9b-q5"
    name = "Qwen 3.5 9B Q5 + Qwen 3.5 4B"
    question = "does a 9B Q5 builder plus 4B reviewer help on 16 GB?"
    compare_to = ("crew-business",)
    residency = "concurrent"
    default_slots = {"builder": "qwen35-9b-q5", "reviewer": "qwen35-4b"}
    default_ctx = {"__all__": 8192}


class CrewQwen359bQ4(CrewPair):
    id = "crew-qwen35-9b-q4"
    name = "Qwen 3.5 9B Q4 + Qwen 3.5 4B"
    question = "does a 9B Q4 builder plus 4B reviewer fit concurrently at 16K?"
    compare_to = ("crew-qwen35-9b-q5",)
    residency = "concurrent"
    default_slots = {"builder": "qwen35-9b", "reviewer": "qwen35-4b"}
    default_ctx = {"__all__": 16384}


class CrewCoder14(CrewPair):
    id = "crew-coder-14b"
    name = "Qwen 2.5 Coder 14B Q4 + Qwen 3.5 4B"
    question = "is a sequential 14B coder builder stronger than a concurrent 9B team?"
    compare_to = ("crew-qwen35-9b-q5",)
    residency = "sequential"
    default_slots = {"builder": "coder-14b", "reviewer": "qwen35-4b"}
    default_ctx = {"coder-14b": 16384, "qwen35-4b": 8192, "__all__": 8192}


class CrewQwen314(CrewPair):
    id = "crew-qwen3-14b"
    name = "Qwen 3 14B Q5 + Qwen 3.5 4B"
    question = "does a Qwen 3 14B Q5 builder improve manual review work?"
    compare_to = ("crew-coder-14b",)
    residency = "sequential"
    default_slots = {"builder": "qwen3-14b-q5", "reviewer": "qwen35-4b"}
    default_ctx = {"__all__": 8192}


class CrewQwen35Dual9b(CrewPair):
    id = "crew-qwen35-dual9b"
    name = "Dual 9B - Qwen 3.5 9B Q5 + Qwen 3.5 9B Q4"
    question = "does a concurrent Q5 builder plus Q4 reviewer fit on 16 GB with quantization?"
    compare_to = ("crew-qwen35-2x9b",)
    residency = "concurrent"
    default_slots = {"builder": "qwen35-9b-q5", "reviewer": "qwen35-9b"}
    default_ctx = {"__all__": 8192}


CREW_RECIPES = {
    CrewBusiness.id: CrewBusiness(),
    CrewQwen359bPair.id: CrewQwen359bPair(),
    CrewQwen359bQ5.id: CrewQwen359bQ5(),
    CrewQwen359bQ4.id: CrewQwen359bQ4(),
    CrewCoder14.id: CrewCoder14(),
    CrewQwen314.id: CrewQwen314(),
    CrewQwen35Dual9b.id: CrewQwen35Dual9b(),
}
