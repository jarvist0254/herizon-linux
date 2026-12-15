"""Arm 24 -- the complete production hierarchy: local -> tests -> cloud.

ONE QUESTION for the whole arm: what is the CLOUD AVOIDANCE RATE of the best
local topology, and what does the residue actually cost?

SPEC 6 makes escalation avoidance a first-class result: a router that keeps 40%
of trivial work off a frontier model may be worth more than a stronger local
coder.  That number is only meaningful if escalation is EXPLICIT -- so this arm
records why it escalated and what it sent, and never calls the cloud implicitly.

The local half is a parameter, not a hardcode: `Arm24(base=RECIPES['arm10'])`.
The tournament's own winner fills that slot once the dense front is known, which
is why the default is only a placeholder and says so in `notes`.
"""
from __future__ import annotations

import os
from typing import Any

from farm import config
from farm.recipes import prompts
from farm.recipes.base import Agent, Recipe, RecipeError, RunContext
from farm.recipes.tdr import failure_digest, parse_pytest_failures, run_suite


class Arm24(Recipe):
    """ARM 24 -- winning local topology -> tests -> cloud.

    ONE QUESTION: with a real gate in front of it, how often does the cloud
    actually get called, and what did the local tier save?
    COMPARE AGAINST: the base arm alone (the CAR denominator) and arm 25 (the
    same gate with no cloud behind it). SPEC 10.4 class C11."""

    id = "arm24"
    name = "winning local topology -> tests -> cloud"
    question = "what is the cloud avoidance rate of the best local topology?"
    compare_to = ("arm25", "arm10", "arm05")
    residency = "concurrent"
    dense = True

    def __init__(self, base: Recipe | None = None, *, slots: dict[str, str] | None = None,
                 id: str | None = None, name: str | None = None,
                 prefer_cloud: str | None = None, test_target: str | None = None):
        from farm.recipes.trios import Arm10
        self.base = base or Arm10(slots)
        if not isinstance(self.base, Recipe):
            raise RecipeError(f"arm24 wraps a Recipe, got {type(self.base).__name__}")
        self.slots = dict(self.base.slots)
        self.ctx_override = dict(getattr(self.base, "ctx_override", {}) or {})
        self.residency = self.base.residency
        self.dense = self.base.dense
        self.allow_self_review = True     # the gate is pytest; the cloud is a tier
        self.prefer_cloud = prefer_cloud
        self.test_target = test_target
        if id:
            self.id = id
        if name:
            self.name = name

    @property
    def models(self) -> list[str]:
        return self.base.models

    def repair_model(self) -> str:
        return self.base.repair_model()

    def with_slots(self, **slots: str) -> "Arm24":
        return Arm24(self.base.with_slots(**slots), id=self.id, name=self.name,
                     prefer_cloud=self.prefer_cloud, test_target=self.test_target)

    def _require_fit(self) -> dict:
        return self.base._require_fit()

    async def execute(self, ctx: RunContext) -> str:
        ctx.note("local_base_arm", self.base.id)
        ctx.note("local_base_status",
                 "PLACEHOLDER until the dense Pareto front names a winner (SPEC 7)")
        answer = await self.base.execute(ctx)

        gate = await run_suite(ctx.sb, target=self.test_target)
        gate_note = {"passed": gate.passed, "failed": gate.failed, "errors": gate.errors,
                     "pass_rate": gate.pass_rate, "no_tests": gate.no_tests,
                     "tool_error": gate.error}
        ctx.note("local_gate", gate_note)

        if gate.green:
            ctx.note("escalated", False)
            ctx.note("escalation_reason", "local tier passed the test gate")
            ctx.note("cloud_avoided", True)
            return answer
        if gate.no_tests or (gate.error and not gate.output):
            # No gate means no evidence, and SPEC 8.1 forbids implicit cloud
            # calls. Absence of a test suite is not permission to spend money.
            ctx.note("escalated", False)
            ctx.note("escalation_reason",
                     "no usable test gate -- escalation requires evidence, not silence")
            ctx.note("cloud_avoided", None)
            return answer

        failures = parse_pytest_failures(gate.output)
        digest = failure_digest(failures, max_failures=8, max_chars=3000)
        reason = (f"local tier left {gate.failed} failed / {gate.errors} errors "
                  f"(pass_rate {gate.pass_rate})")
        ctx.note("escalation_reason", reason)

        cloud = _cloud_agent(ctx, self.prefer_cloud)
        if cloud is None:
            ctx.note("escalated", False)
            ctx.note("cloud_unavailable",
                     "no CLOUD_LADDER key present in os.environ (WSL does not inherit "
                     "the Windows-side keys) -- recorded, not silently skipped")
            return f"{answer}\n\n[ESCALATION BLOCKED] {reason}; no cloud key available."

        packet = prompts.with_prior_work(
            f"TASK:\n{ctx.prompt}\n\n{reason}", "WHAT THE LOCAL TIER PRODUCED", answer, 4000)
        packet += f"\n\n--- REMAINING TEST FAILURES ---\n{digest}\n--- END ---"
        ctx.note("cloud_payload_chars", len(packet))
        ctx.note("cloud_model", getattr(cloud.client, "label", None) or
                 getattr(cloud.client, "model_key", "cloud"))
        # These are row-contract facts, not a synonym for cloud avoidance. An
        # attempted provider call counts even when the provider then refuses it.
        ctx.note("escalations", 1)
        ctx.note("cloud_used", True)
        try:
            fixed = await cloud.work(packet, phase="cloud-escalation",
                                     max_steps=max(6, ctx.max_steps // 2))
        except Exception as e:
            ctx.note("escalated", False)
            ctx.note("cloud_error", f"{type(e).__name__}: {e}")
            # CAR conflates two opposite findings unless this is classified.
            # "We avoided the cloud because local sufficed" is a WIN.
            # "We could not reach the cloud" is an OUTAGE, and counting it as
            # avoidance would flatter every arm during a billing lapse.
            _m = str(e).lower()
            if "402" in _m or "insufficient balance" in _m or "quota" in _m:
                reason = "provider_billing"
            elif "401" in _m or "403" in _m or "api key" in _m or "auth" in _m:
                reason = "provider_auth"
            elif "429" in _m:
                reason = "provider_rate_limit"
            elif "timeout" in _m or "connect" in _m:
                reason = "provider_unreachable"
            else:
                reason = "provider_error"
            ctx.note("cloud_failure_class", reason)
            # NOT avoidance -- the escalation was attempted and denied.
            ctx.note("cloud_avoided", False)
            ctx.note("cloud_unavailable", True)
            return answer
        ctx.note("escalated", True)
        ctx.note("cloud_avoided", False)

        after = await run_suite(ctx.sb, target=self.test_target)
        ctx.note("post_escalation_gate",
                 {"passed": after.passed, "failed": after.failed,
                  "errors": after.errors, "pass_rate": after.pass_rate})
        return fixed or answer


class _CloudAgent(Agent):
    """An Agent whose client is a CloudClient. Same recording path as any local
    agent, so cloud tokens land in `stats` and cannot vanish from the cost row."""

    def __init__(self, ctx: RunContext, prefer: str | None):
        super().__init__(ctx, "cloud", "cloud", prompts.CLOUD_ESCALATION)
        self._prefer = prefer

    @property
    def client(self) -> Any:
        if self._client is None:
            from farm.client import CloudClient
            self._client = CloudClient(prefer=self._prefer)
        return self._client


def _cloud_agent(ctx: RunContext, prefer: str | None) -> _CloudAgent | None:
    """None when no ladder key is present. Recorded by the caller, never silent."""
    try:
        from farm.client import CloudClient
    except Exception as e:
        ctx.note("cloud_import_error", f"{type(e).__name__}: {e}")
        return None
    try:
        probe = CloudClient(prefer=prefer)
    except Exception as e:
        ctx.note("cloud_init_error", f"{type(e).__name__}: {e}")
        return None
    if not getattr(probe, "available", False):
        ctx.note("cloud_probe_reason", getattr(probe, "reason", "unavailable"))
        return None
    agent = _CloudAgent(ctx, prefer)
    agent._client = probe
    return agent
