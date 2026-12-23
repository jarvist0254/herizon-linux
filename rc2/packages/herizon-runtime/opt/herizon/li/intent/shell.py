"""Typed plan → broker execute → postcondition → receipt — HZ-061, ARCHITECTURE §5.1/§3.2.

``IntentShell.execute`` is the only place in the lane where an effect is attempted.
Every step runs in this order:

1. **idempotency** — a step already recorded for this ``request_key`` replays its
   stored receipt and the effect is not run again;
2. **cancellation** — once ``CANCEL_REQUESTED`` is set no new effect is admitted, the
   step in flight is drained, and the truthful terminal state is set;
3. **policy** — :func:`li.hz.policy.policy_for_step` from the *declared* effect, then
   the authority's own ``covers``/``behavior_fault``, then the §5.2 concrete-preview
   requirement for a ``Consequential`` step;
4. **current target identity** — the observer re-reads the target.  No index is
   consulted at any point in this order, so a vanished or substituted target is
   refused *before* the broker is reached and no side effect can be attempted;
5. **broker** — the shared :class:`li.capabilities.broker.CapabilityBroker` validates
   the action schema, the task / request-key / requester / target-root identity and
   its own allowlist, then executes through the injected adapter.  This module neither
   edits nor bypasses it, and it never re-implements those checks: step 4 is an
   additional *current-state* gate, not a substitute for the broker's schema gate;
6. **post-read** — the observer re-reads the current target *and* the adapter's own
   persisted record; the §5.1 postcondition is evaluated against that observation and
   the adapter's recorded target identity, and only a match may set ``PASS``.

A denial at 3 or 4 therefore produces a receipt with ``effect_state="none"`` without
ever calling the broker, which is what makes "no side effect was attempted" a provable
claim rather than an expectation.

Truthfulness rules, each with a test:

* a step whose postcondition is not observed is ``UNCERTAIN`` with
  ``effect_state="uncertain"`` and execution **stops** — no auto-retry, no next step;
* a denied step yields a receipt with ``effect_state="none"``, the structured fault in
  ``error``, verification ``FAIL``, and nothing was attempted;
* an interrupted step (the adapter began the effect and then failed to report back)
  is ``UNCERTAIN`` with a ``reconciliation_ref`` — never ``FAIL`` claiming nothing
  happened, never ``PASS``;
* a re-played step returns the stored receipt and runs nothing;
* anything needing a real device, VM or network stays ``NOT_CHECKED``.

The shell performs no I/O of its own: it imports no module that can write a file,
spawn a process or open a socket, and it is handed the target's current identity by
the injected observer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from li.capabilities.action_contracts import ACTION_SCHEMA_VERSION
from li.capabilities.broker import CapabilityDecision, CapabilityRequest
from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import IntentRequest, Plan, PlanStep
from li.hz.policy import Authority, PolicyClass, policy_for_step
from li.hz.receipt import RECEIPT_SCHEMA_VERSION, ActionReceipt, VerificationOutcome
from li.hz.values import stable_id
from li.intent.planner import (
    PlannerError,
    ResolvedCandidate,
    TargetIdentity,
    compile_plan,
    digest64,
    parse_postcondition,
)
from li.intent.resolver import Inventory, Resolution, resolve

__all__ = [
    "EXECUTE_STATES",
    "ExecuteResult",
    "IntentShell",
    "ReceiptLedger",
    "StepOutcome",
    "broker_fault",
    "build_action_payload",
    "granted_root",
    "plan_for_selection",
    "relative_document",
]

#: Terminal states, in ``li/work_store.py``'s vocabulary: ``completed`` is §3's
#: ``SUCCEEDED``.  A nonterminal state is never returned by ``execute``.
EXECUTE_STATES: tuple[str, ...] = (
    "completed",
    "partial",
    "failed",
    "uncertain",
    "cancelled",
)

Clock = Callable[[], str]

#: The only capability with an action-contract shape in this build; every other id
#: is either a broker read inventory or refused by the broker's own allowlist.
ACTION_CAPABILITIES: frozenset[str] = frozenset({"files.open"})

#: The broker's ``availability`` strings mapped to stable structured codes.
_BROKER_CODES: Mapping[str, tuple[str, str, str]] = {
    "offline": ("UNAVAILABLE", "HZ_OFFLINE", "intent.retry_online"),
    "not_allowlisted": ("DENIED", "HZ_CAPABILITY_NOT_ALLOWLISTED", "registry.publish"),
    "handler_missing": ("UNAVAILABLE", "HZ_HANDLER_MISSING", "registry.republish"),
    "invalid_args": ("DENIED", "HZ_ACTION_SCHEMA_REJECTED", "planner.recompile"),
    "identity_mismatch": ("DENIED", "HZ_ACTION_IDENTITY_MISMATCH", "task.rebind"),
    "identity_collision": ("DENIED", "HZ_TASK_IDENTITY_COLLISION", "task.rebind"),
    "unavailable": ("UNAVAILABLE", "HZ_CAPABILITY_UNAVAILABLE", "adapter.bind"),
    "unauthorized": ("DENIED", "HZ_TARGET_AUTHORIZATION_DENIED", "authority.grant"),
    "conflict": ("DENIED", "HZ_ADMISSION_CONFLICT", "operator.review"),
    "error": ("UNAVAILABLE", "HZ_ADAPTER_FAILED_CLOSED", "operator.review"),
}
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ABS_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/)")


def _fold(value: str) -> str:
    return value.replace("\\", "/").rstrip("/").lower()


def _is_absolute(target: str) -> bool:
    return bool(_ABS_RE.match(target))


def granted_root(target: str, authority: Authority) -> str | None:
    """The authority's own granted root covering ``target``, or ``None``.

    A step with no bound root cannot become an action: the alternative would be to
    invent a scope, which §4.1 forbids.
    """
    if not _is_absolute(target):
        return None
    folded = _fold(target)
    best: str | None = None
    for granted in authority.allowed_roots:
        head = _fold(granted)
        if not head:
            continue
        if folded == head or folded.startswith(head + "/"):
            if best is None or len(head) > len(_fold(best)):
                best = granted
    return best


def relative_document(target: str, root: str) -> str:
    """The registered-root-relative path the action contract demands."""
    head, tail = _fold(root), _fold(target)
    if not head or not tail.startswith(head + "/"):
        raise PlannerError("target is not inside the granted root")
    relative = target[len(root.rstrip("/\\")) :].strip("/\\").replace("\\", "/")
    if not relative or ".." in relative.split("/") or ":" in relative:
        raise PlannerError("the relative document path is not clean")
    return relative


def _hex64_of_prefixed(value: str) -> str:
    text = (value or "").split(":", 1)[-1]
    if not _HEX64.match(text):
        raise PlannerError("precondition digest is not a sha256 hex digest")
    return text


def broker_fault(decision: CapabilityDecision, step: PlanStep) -> CapabilityFault:
    """Translate a broker denial into the §5.5 structured fault."""
    state, code, next_action = _BROKER_CODES.get(
        decision.availability, ("UNAVAILABLE", "HZ_BROKER_DENIED", "operator.review")
    )
    return CapabilityFault(
        state=AvailabilityState[state],
        capability=step.capability,
        code=code,
        reason=decision.reason[:400],
        owner="HEZ",
        next_action=next_action,
        message="The capability broker did not allow that step, so it was not done.",
        evidence_refs=(step.target,),
    )


def build_action_payload(
    step: PlanStep,
    *,
    task_id: str,
    authority: Authority,
    identity: TargetIdentity,
    request_key: str,
    action_id: str,
    root: str,
    requester_id: str,
) -> dict[str, object]:
    """The ``herizon.action/v1`` payload the broker's own parser validates.

    Every field is a reference or a measured value: no field here can hold a command,
    an argv vector or an executable path.
    """
    if step.capability not in ACTION_CAPABILITIES:
        raise PlannerError(
            f"{step.capability} has no action-contract shape in this build"
        )
    document = relative_document(step.target, root)
    if not step.precondition_digest:
        raise PlannerError("an action needs the plan-time precondition digest")
    root_id = stable_id("root", _fold(root))
    return {
        "schema_version": ACTION_SCHEMA_VERSION,
        "action_id": action_id,
        "task_id": task_id,
        "request_key": request_key,
        "capability_id": step.capability,
        "requester": {"kind": "operator_ui", "id": requester_id},
        "authority": {
            "reference": authority.authority_id,
            "root_id": root_id,
            "effect": "read_open",
        },
        "target": {
            "root_id": root_id,
            "root_binding_digest": digest64(["root-binding", _fold(root)]),
            "document_ref": document,
            "selection_id": stable_id("sel", step.step_id, document),
            "app_id": stable_id("app", step.capability),
            "app_binding_digest": digest64(["app-binding", step.capability, step.target]),
            # A synthetic binding digest: no Authenticode/executable was verified in
            # this offline slice, so any receipt built on it is evidence about the
            # *plan*, never about a real signed binary.
            "executable_sha256": digest64(["synthetic-binding", step.capability]),
        },
        "precondition": {
            "sha256": _hex64_of_prefixed(step.precondition_digest),
            "bytes": int(identity.size),
            "mtime_ns": str(identity.mtime_ns),
            "file_identity": stable_id("fid", _fold(root), document),
        },
        "timeout_ms": max(500, min(30_000, int(step.timeout_seconds) * 1000)),
    }


class ReceiptLedger:
    """Where a completed step's receipt is kept so the same key cannot re-run it.

    Process-local by default; the durable owner stays ``li/work_store.py``.  A caller
    wanting durability passes its own object with ``get``/``put``.
    """

    def __init__(self) -> None:
        self._stored: dict[str, ActionReceipt] = {}

    def get(self, key: str) -> ActionReceipt | None:
        return self._stored.get(key)

    def put(self, key: str, receipt: ActionReceipt) -> None:
        if key in self._stored:
            raise PlannerError(f"receipt for {key} is already stored; a step is recorded once")
        self._stored[key] = receipt

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._stored))


@dataclass(frozen=True)
class StepOutcome:
    """One step's truth: what was observed, and what it proved."""

    step_id: str
    verification: VerificationOutcome
    effect_state: str
    observed: bool
    replayed: bool
    detail: str = ""


@dataclass(frozen=True)
class ExecuteResult:
    """The whole plan's outcome, with one receipt per step the shell recorded."""

    plan_id: str
    task_id: str
    request_key: str
    state: str
    step_ids: tuple[str, ...] = ()
    receipts: tuple[ActionReceipt, ...] = ()
    outcomes: tuple[StepOutcome, ...] = ()
    replayed: tuple[str, ...] = ()
    stopped_at: str | None = None
    cancellation_requested: bool = False
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.state not in EXECUTE_STATES:
            raise PlannerError(f"state must be one of {EXECUTE_STATES}")
        for name in ("step_ids", "receipts", "outcomes", "replayed", "notes"):
            if type(getattr(self, name)) is not tuple:
                raise PlannerError(f"{name} must be a tuple")
        if any(not isinstance(r, ActionReceipt) for r in self.receipts):
            raise PlannerError("receipts must be ActionReceipt")
        if any(not isinstance(o, StepOutcome) for o in self.outcomes):
            raise PlannerError("outcomes must be StepOutcome")
        if not (len(self.step_ids) == len(self.receipts) == len(self.outcomes)):
            raise PlannerError("every recorded step needs a step id, a receipt and an outcome")
        if any(
            sid != o.step_id
            for sid, o in zip(self.step_ids, self.outcomes)
        ):
            raise PlannerError("outcome step ids must line up with the recorded ids")
        if self.state in ("completed", "partial", "cancelled") and any(
            o.verification is VerificationOutcome.UNCERTAIN for o in self.outcomes
        ):
            raise PlannerError("an uncertain step makes the plan uncertain, never completed")
        if self.state == "completed" and any(
            o.verification is not VerificationOutcome.PASS for o in self.outcomes
        ):
            raise PlannerError("a completed plan requires every step to be observed")
        if self.state == "completed" and not self.receipts:
            raise PlannerError("a completed plan with no receipts is a lie")

    def receipt_for(self, step_id: str) -> ActionReceipt | None:
        try:
            index = self.step_ids.index(step_id)
        except ValueError:
            return None
        return self.receipts[index]

    @property
    def all_observed(self) -> bool:
        return bool(self.receipts) and all(o.observed for o in self.outcomes)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "plan_id": self.plan_id,
            "task_id": self.task_id,
            "request_key": self.request_key,
            "state": self.state,
            "step_ids": list(self.step_ids),
            "stopped_at": self.stopped_at,
            "cancellation_requested": self.cancellation_requested,
            "replayed": list(self.replayed),
            "notes": list(self.notes),
            "receipts": [r.to_public_dict() for r in self.receipts],
        }


class IntentShell:
    """Admits typed steps to the broker and reports only what was observed."""

    VERSION = "intent-shell/v1"

    def __init__(
        self,
        *,
        task_id: str | None = None,
        ledger: ReceiptLedger | None = None,
        ai_enabled: bool = True,
        offline: bool = False,
        requester_id: str | None = None,
    ) -> None:
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip()):
            raise PlannerError("task_id must be a non-empty string when given")
        if requester_id is not None and (
            not isinstance(requester_id, str) or not requester_id.strip()
        ):
            raise PlannerError("requester_id must be a non-empty string when given")
        self._task_id = task_id.strip() if task_id else None
        self._requester_id = requester_id or stable_id("caller", "intent-shell")
        self._ledger = ledger if ledger is not None else ReceiptLedger()
        self._ai_enabled = bool(ai_enabled)
        self._offline = bool(offline)
        self._cancel_requested = False
        self._cancel_reason = ""
        self._admit_hook = None

    # -- front end -------------------------------------------------------------
    def resolve(
        self,
        request: IntentRequest,
        registry: object,
        inventory: Inventory,
        authority: Authority | None = None,
        *,
        ai_enabled: bool | None = None,
        offline: bool | None = None,
    ) -> Resolution:
        """One entry point onto :func:`li.intent.resolver.resolve` (§12)."""
        return resolve(
            request,
            registry,  # type: ignore[arg-type]
            inventory,
            authority,
            ai_enabled=self._ai_enabled if ai_enabled is None else bool(ai_enabled),
            offline=self._offline if offline is None else bool(offline),
        )

    # -- cancellation ----------------------------------------------------------
    def request_cancellation(self, reason: str = "operator") -> None:
        """``CANCEL_REQUESTED``: stop admitting new effects, then drain (§3)."""
        if not self._cancel_requested:
            self._cancel_requested = True
            self._cancel_reason = reason or "operator"

    @property
    def cancellation_requested(self) -> bool:
        return self._cancel_requested

    def on_admit(self, hook: Callable[[("IntentShell"), PlanStep], None] | None) -> None:
        """Seam invoked just before a step is admitted (models an async cancel)."""
        self._admit_hook = hook

    # -- execution -------------------------------------------------------------
    def execute(
        self,
        plan: Plan,
        broker: object,
        authority: Authority,
        observer: object,
        clock: Clock,
        *,
        request_key: str | None = None,
    ) -> ExecuteResult:
        """Run a typed plan, emitting one :class:`ActionReceipt` per plan step.

        A step that was never admitted — because the plan stopped — is still recorded,
        as ``effect_state="none"`` with :attr:`VerificationOutcome.UNVERIFIED`.  No
        step is ever left without a receipt, and no un-run step is ever reported as
        having run.
        """
        if not isinstance(plan, Plan):
            raise TypeError("plan must be li.hz.plan.Plan")
        if plan.selection is not None:
            raise PlannerError(
                "a NEEDS_SELECTION plan has no steps to execute; the operator must "
                "select a target first (§5.2)"
            )
        if not plan.steps:
            raise PlannerError("an empty plan cannot be executed")
        if not isinstance(authority, Authority):
            raise TypeError("authority must be li.hz.policy.Authority")
        if broker is None or not callable(getattr(broker, "request", None)):
            raise TypeError("broker must expose request(CapabilityRequest)")
        if observer is None or not callable(getattr(observer, "current_identity", None)):
            raise TypeError("observer must expose current_identity(target)")
        if not callable(clock):
            raise TypeError("clock must be a callable returning an ISO-8601 string")

        task_id = self._task_id or authority.task_id
        key = request_key or stable_id("rk", task_id, plan.plan_id)
        step_ids: list[str] = []
        receipts: list[ActionReceipt] = []
        outcomes: list[StepOutcome] = []
        replayed: list[str] = []
        notes: list[str] = []
        stopped_at: str | None = None
        cancelled = False

        for step in plan.steps:
            ledger_key = stable_id("ledger", key, step.step_id)
            stored = self._ledger.get(ledger_key)
            if stored is not None:
                # Same key: the stored receipt *is* the answer; the effect is not re-run.
                replayed.append(step.step_id)
                step_ids.append(step.step_id)
                receipts.append(stored)
                outcomes.append(
                    StepOutcome(
                        step_id=step.step_id,
                        verification=stored.verification,
                        effect_state=stored.effect_state,
                        observed=stored.verification is VerificationOutcome.PASS,
                        replayed=True,
                        detail="replayed from the receipt ledger; effect not re-run",
                    )
                )
                continue

            started_at = clock()
            if self._cancel_requested:
                cancelled = True
                stopped_at = step.step_id
                fault = CapabilityFault(
                    state=AvailabilityState.UNAVAILABLE,
                    capability=step.capability,
                    code="HZ_CANCEL_REQUESTED_NOT_DISPATCHED",
                    reason=f"cancellation was requested ({self._cancel_reason}) before this "
                    "step was admitted",
                    owner="HEZ",
                    next_action="operator.resume",
                    message="Cancelled before that step started, so it was not done.",
                    evidence_refs=(step.target,),
                )
                receipt, outcome = self._refused(
                    step,
                    task_id=task_id,
                    key=key,
                    salt="not-dispatched",
                    started_at=started_at,
                    finished_at=clock(),
                    fault=fault,
                    verification=VerificationOutcome.UNVERIFIED,
                    detail="CANCEL_REQUESTED: effect not admitted",
                )
                step_ids.append(step.step_id)
                receipts.append(receipt)
                outcomes.append(outcome)
                notes.append(f"{step.step_id}: not admitted (CANCEL_REQUESTED)")
                break

            if self._admit_hook is not None:
                self._admit_hook(self, step)

            refusal = self._policy_refusal(step, plan, authority)
            if refusal is not None:
                stopped_at = step.step_id
                receipt, outcome = self._refused(
                    step,
                    task_id=task_id,
                    key=key,
                    salt="refused",
                    started_at=started_at,
                    finished_at=clock(),
                    fault=refusal,
                    verification=VerificationOutcome.FAIL,
                    detail=f"refused before dispatch: {refusal.code}",
                )
                step_ids.append(step.step_id)
                receipts.append(receipt)
                outcomes.append(outcome)
                notes.append(f"{step.step_id}: denied ({refusal.code}), nothing was attempted")
                break

            receipt, outcome = self._run_step(
                step,
                broker=broker,
                authority=authority,
                observer=observer,
                task_id=task_id,
                key=key,
                ledger_key=ledger_key,
                started_at=started_at,
                clock=clock,
                notes=notes,
            )
            step_ids.append(step.step_id)
            receipts.append(receipt)
            outcomes.append(outcome)
            if not outcome.observed:
                stopped_at = step.step_id
                break

        terminal_now = len(step_ids)
        for step in plan.steps[terminal_now:]:
            # One receipt per step, always: a step that was never admitted is
            # recorded as no effect and unverified, not left as a silent gap.
            receipt, outcome = self._refused(
                step,
                task_id=task_id,
                key=key,
                salt="not-admitted",
                started_at=clock(),
                finished_at=clock(),
                fault=CapabilityFault(
                    state=AvailabilityState.UNAVAILABLE,
                    capability=step.capability,
                    code="HZ_PLAN_STOPPED_NOT_DISPATCHED",
                    reason=f"execution stopped at {stopped_at}, so this step was never "
                    "admitted and no effect was attempted",
                    owner="HEZ",
                    next_action="operator.review",
                    message="The plan stopped before this step, so it was not done.",
                    evidence_refs=(step.target,),
                ),
                verification=VerificationOutcome.UNVERIFIED,
                detail=f"not admitted: execution stopped at {stopped_at}",
            )
            step_ids.append(step.step_id)
            receipts.append(receipt)
            outcomes.append(outcome)
            notes.append(f"{step.step_id}: never admitted (plan stopped at {stopped_at})")

        terminal = self._terminal_state(outcomes, cancelled=cancelled)
        return ExecuteResult(
            plan_id=plan.plan_id,
            task_id=task_id,
            request_key=key,
            state=terminal,
            step_ids=tuple(step_ids),
            receipts=tuple(receipts),
            outcomes=tuple(outcomes),
            replayed=tuple(replayed),
            stopped_at=stopped_at,
            cancellation_requested=self._cancel_requested,
            notes=tuple(notes),
        )

    # -- internals -------------------------------------------------------------
    def _terminal_state(self, outcomes: Sequence[StepOutcome], *, cancelled: bool) -> str:
        if not outcomes:
            return "failed"
        if any(o.verification is VerificationOutcome.UNCERTAIN for o in outcomes):
            return "uncertain"
        if cancelled:
            return "cancelled"
        observed = [o for o in outcomes if o.observed]
        if len(observed) == len(outcomes):
            return "completed"
        return "partial" if observed else "failed"

    def _policy_refusal(
        self, step: PlanStep, plan: Plan, authority: Authority
    ) -> CapabilityFault | None:
        """§5.2 gate.  A refusal here means the adapter is never reached."""
        policy = policy_for_step(step)
        covers = authority.covers(step)
        if covers is not None:
            return covers
        behaviour = authority.behavior_fault(policy, step)
        if behaviour is not None:
            return behaviour
        if policy is PolicyClass.CONSEQUENTIAL and not _has_preview(plan, step):
            return CapabilityFault(
                state=AvailabilityState.DENIED,
                capability=step.capability,
                code="HZ_PREVIEW_REQUIRED",
                reason="a Consequential step needs a concrete preview of the exact target "
                "before it may run (§5.2)",
                owner="HEZ",
                next_action="preview.render",
                message="That change needs a preview of exactly what it will do first.",
                evidence_refs=(step.target,),
            )
        return None

    def _refused(
        self,
        step: PlanStep,
        *,
        task_id: str,
        key: str,
        salt: str,
        started_at: str,
        finished_at: str,
        fault: CapabilityFault,
        verification: VerificationOutcome,
        detail: str,
        observation_refs: tuple[str, ...] = (),
    ) -> tuple[ActionReceipt, StepOutcome]:
        """A step that never ran: ``effect_state='none'``, never a claimed effect."""
        receipt = self._receipt(
            step,
            action_id=stable_id("action", key, step.step_id, salt),
            task_id=task_id,
            request_digest="sha256:" + digest64([key, step.step_id, salt]),
            effect_state="none",
            verification=verification,
            started_at=started_at,
            finished_at=finished_at,
            error=fault,
            observation_refs=observation_refs,
        )
        return receipt, StepOutcome(
            step_id=step.step_id,
            verification=verification,
            effect_state="none",
            observed=False,
            replayed=False,
            detail=detail,
        )

    def _run_step(
        self,
        step: PlanStep,
        *,
        broker: object,
        authority: Authority,
        observer: object,
        task_id: str,
        key: str,
        ledger_key: str,
        started_at: str,
        clock: Clock,
        notes: list[str],
    ) -> tuple[ActionReceipt, StepOutcome]:
        action_id = stable_id("action", ledger_key)
        # One idempotency key per step: the plan-level ``request_key`` names the whole
        # request, and §3 makes "same key, different payload" a conflict.
        step_request_key = stable_id("rk", key, step.step_id)
        # (4) a current re-read, always — the index is never consulted here.
        before = self._identity(observer, step.target)
        if before is None or not before.exists:
            notes.append(f"{step.step_id}: no current target; broker was not called")
            return self._refused(
                step,
                task_id=task_id,
                key=key,
                salt="absent",
                started_at=started_at,
                finished_at=clock(),
                fault=CapabilityFault(
                    state=AvailabilityState.UNAVAILABLE,
                    capability=step.capability,
                    code="HZ_TARGET_ABSENT_CURRENTLY",
                    reason="the target is not present on a current re-read; an index row "
                    "alone may not be acted on",
                    owner="HEZ",
                    next_action="workspace.reindex",
                    message="That target is not there now, so nothing was done.",
                    evidence_refs=(step.target,),
                ),
                verification=VerificationOutcome.FAIL,
                detail="stale index: current re-read found nothing; broker not called",
            )
        if step.precondition_digest and _hex64_of_prefixed(
            step.precondition_digest
        ) != before.digest:
            notes.append(f"{step.step_id}: current identity differs; broker was not called")
            return self._refused(
                step,
                task_id=task_id,
                key=key,
                salt="identity",
                started_at=started_at,
                finished_at=clock(),
                fault=CapabilityFault(
                    state=AvailabilityState.DENIED,
                    capability=step.capability,
                    code="HZ_TARGET_IDENTITY_MISMATCH",
                    reason="the current bytes differ from the identity the plan was compiled "
                    "against",
                    owner="HEZ",
                    next_action="intent.replan",
                    message="That is not the file the plan was made for, so it was left alone.",
                    evidence_refs=(step.target, before.precondition_digest),
                ),
                verification=VerificationOutcome.FAIL,
                detail="wrong target: identity mismatch before dispatch; broker not called",
            )

        root = granted_root(step.target, authority)
        payload: dict[str, object] | None = None
        document = ""
        if step.capability in ACTION_CAPABILITIES:
            if root is None:
                notes.append(f"{step.step_id}: no bound root; broker was not called")
                return self._refused(
                    step,
                    task_id=task_id,
                    key=key,
                    salt="no-root",
                    started_at=started_at,
                    finished_at=clock(),
                    fault=CapabilityFault(
                        state=AvailabilityState.DENIED,
                        capability=step.capability,
                        code="HZ_ROOT_NOT_BOUND",
                        reason="no granted root covers the target, so the action would need "
                        "an invented scope",
                        owner="HEZ",
                        next_action="authority.grant_root",
                        message="No selected folder covers that location, so it was not done.",
                        evidence_refs=(step.target,),
                    ),
                    verification=VerificationOutcome.FAIL,
                    detail="no bound root; the action was never built",
                )
            payload = build_action_payload(
                step,
                task_id=task_id,
                authority=authority,
                identity=before,
                request_key=step_request_key,
                action_id=action_id,
                root=root,
                requester_id=self._requester_id,
            )
            document = str(payload["target"]["document_ref"])  # type: ignore[index]
        # (5) the broker validates schema + identity + allowlist, then runs the adapter.
        request = CapabilityRequest(
            capability_id=step.capability,
            local_task_id=task_id,
            args={"action": payload} if payload is not None else dict(step.arguments),
            requester="operator_ui",
            requester_id=self._requester_id,
            request_key=step_request_key,
        )
        decision = broker.request(request)  # type: ignore[attr-defined]
        if not isinstance(decision, CapabilityDecision):
            raise PlannerError("broker returned a non-CapabilityDecision; refusing to guess")
        journal = self._journal(observer, action_id)
        if not decision.allowed:
            return self._after_denial(
                step,
                decision=decision,
                journal=journal,
                task_id=task_id,
                key=key,
                action_id=action_id,
                started_at=started_at,
                clock=clock,
                notes=notes,
            )
        data = dict(decision.result.data) if decision.result is not None else {}
        reported = str(data.get("request_digest") or "")
        if payload is not None and reported and _HEX64.match(reported):
            request_digest = "sha256:" + reported
        else:
            request_digest = "sha256:" + digest64(
                [key, step.step_id, action_id, reported or "no-digest"]
            )

        # (6) re-read the current target and the adapter's own record.
        after = self._identity(observer, step.target)
        unmet = _unmet_checks(parse_postcondition(step.postcondition), after)
        if journal is not None:
            acted = _journal_mismatch(journal, step.target, document)
            if acted:
                unmet.append(
                    f"the adapter recorded acting on {acted!r}, not the planned {step.target}"
                )
            state = str(journal.get("state") or "")
            if state and state not in ("observed", "already_present"):
                unmet.append(f"adapter journal state={state}")
        reported_state = str(data.get("state") or "")
        if reported_state and reported_state not in (
            "observed",
            "already_present",
            "prepared",
            "existing",
        ):
            unmet.append(f"broker reported state={reported_state}")
        observation_refs = _observation_refs(after, journal, action_id)

        if unmet:
            reconciliation = _reconciliation_ref(task_id, action_id, journal)
            notes.append(
                f"{step.step_id}: postcondition not observed ({'; '.join(unmet)[:180]})"
            )
            receipt = self._receipt(
                step,
                action_id=action_id,
                task_id=task_id,
                request_digest=request_digest,
                effect_state="uncertain",
                verification=VerificationOutcome.UNCERTAIN,
                started_at=started_at,
                finished_at=clock(),
                observation_refs=observation_refs,
                reconciliation_ref=reconciliation,
                error=CapabilityFault(
                    state=AvailabilityState.NOT_CHECKED,
                    capability=step.capability,
                    code="HZ_POSTCONDITION_NOT_OBSERVED",
                    reason="; ".join(unmet)[:400],
                    owner="HEZ",
                    next_action="reconcile.observe",
                    message="The effect was started but its postcondition was not observed, "
                    "so this is uncertain and nothing further was run.",
                    evidence_refs=(step.target, reconciliation),
                ),
            )
            return receipt, StepOutcome(
                step_id=step.step_id,
                verification=VerificationOutcome.UNCERTAIN,
                effect_state="uncertain",
                observed=False,
                replayed=False,
                detail="postcondition not observed; execution stopped, no auto-retry",
            )

        undo_ref = journal.get("undo_ref") if journal is not None else None
        receipt = self._receipt(
            step,
            action_id=action_id,
            task_id=task_id,
            request_digest=request_digest,
            effect_state="observed",
            verification=VerificationOutcome.PASS,
            started_at=started_at,
            finished_at=clock(),
            observation_refs=observation_refs,
            undo_ref=str(undo_ref) if isinstance(undo_ref, str) and undo_ref else None,
        )
        self._ledger.put(ledger_key, receipt)
        notes.append(f"{step.step_id}: postcondition observed on a current re-read")
        return receipt, StepOutcome(
            step_id=step.step_id,
            verification=VerificationOutcome.PASS,
            effect_state="observed",
            observed=True,
            replayed=False,
            detail="postcondition observed",
        )

    def _after_denial(
        self,
        step: PlanStep,
        *,
        decision: CapabilityDecision,
        journal: Mapping[str, object] | None,
        task_id: str,
        key: str,
        action_id: str,
        started_at: str,
        clock: Clock,
        notes: list[str],
    ) -> tuple[ActionReceipt, StepOutcome]:
        """Broker said no.  What the *adapter journal* says decides none vs uncertain."""
        began = journal is not None and str(journal.get("phase") or "") in (
            "dispatched",
            "admitted",
            "begun",
        )
        if began:
            # The effect started and never reported back.  §Persistence: a timeout
            # after submission is UNCERTAIN, never retry permission.
            reconciliation = _reconciliation_ref(task_id, action_id, journal)
            notes.append(f"{step.step_id}: the adapter began the effect and did not report")
            fault = CapabilityFault(
                state=AvailabilityState.NOT_CHECKED,
                capability=step.capability,
                code=_journal_code(journal) or "HZ_ACTION_INTERRUPTED",
                reason="the adapter recorded the effect as begun and then failed to report "
                f"its outcome (broker: {decision.reason[:200]})",
                owner="HEZ",
                next_action="reconcile.observe",
                message="That started and then was lost. It is uncertain, not failed: "
                "reconcile it before trying again.",
                evidence_refs=(step.target, reconciliation),
            )
            receipt = self._receipt(
                step,
                action_id=action_id,
                task_id=task_id,
                request_digest="sha256:" + digest64([key, step.step_id, "interrupted"]),
                effect_state="uncertain",
                verification=VerificationOutcome.UNCERTAIN,
                started_at=started_at,
                finished_at=clock(),
                observation_refs=_observation_refs(None, journal, action_id),
                reconciliation_ref=reconciliation,
                error=fault,
            )
            return receipt, StepOutcome(
                step_id=step.step_id,
                verification=VerificationOutcome.UNCERTAIN,
                effect_state="uncertain",
                observed=False,
                replayed=False,
                detail="interrupted after the effect began; reconciling, not retrying",
            )
        code = _journal_code(journal)
        if code and journal is not None:
            # The adapter refused *before* the effect and said why, in its own record.
            evidence = [step.target] + [
                str(item) for item in _journal_evidence(journal)
            ]
            fault = CapabilityFault(
                state=AvailabilityState.UNAVAILABLE,
                capability=step.capability,
                code=code,
                reason=str(journal.get("reason") or decision.reason)[:400],
                owner=str(journal.get("owner") or "PLATFORM"),
                next_action=str(journal.get("next_action") or "operator.review"),
                message="The adapter refused before the effect: nothing was changed.",
                evidence_refs=tuple(evidence[:6]),
            )
            notes.append(f"{step.step_id}: adapter refused at admission ({code})")
        else:
            fault = broker_fault(decision, step)
            notes.append(f"{step.step_id}: broker denied ({fault.code})")
        return self._refused(
            step,
            task_id=task_id,
            key=key,
            salt="denied",
            started_at=started_at,
            finished_at=clock(),
            fault=fault,
            verification=VerificationOutcome.FAIL,
            detail=f"refused before the effect ({fault.code})",
            observation_refs=_observation_refs(None, journal, action_id)
            if journal is not None
            else (),
        )

    @staticmethod
    def _identity(observer: object, target: str) -> TargetIdentity | None:
        identity = observer.current_identity(target)  # type: ignore[attr-defined]
        if identity is None:
            return None
        if not isinstance(identity, TargetIdentity):
            raise PlannerError("observer.current_identity must return a TargetIdentity or None")
        if _fold(identity.target) != _fold(target):
            raise PlannerError(
                "the observer reported an identity for a different target; re-reading "
                "something else can never confirm this step"
            )
        return identity

    @staticmethod
    def _journal(observer: object, action_id: str) -> Mapping[str, object] | None:
        reader = getattr(observer, "journal", None)
        if reader is None:
            return None
        record = reader(action_id)
        if record is None:
            return None
        if not isinstance(record, Mapping):
            raise PlannerError("observer.journal must return a mapping or None")
        return record

    def _receipt(
        self,
        step: PlanStep,
        *,
        action_id: str,
        task_id: str,
        request_digest: str,
        effect_state: str,
        verification: VerificationOutcome,
        started_at: str,
        finished_at: str,
        observation_refs: tuple[str, ...] = (),
        undo_ref: str | None = None,
        reconciliation_ref: str | None = None,
        error: CapabilityFault | None = None,
    ) -> ActionReceipt:
        return ActionReceipt(
            schema_version=RECEIPT_SCHEMA_VERSION,
            task_id=task_id,
            action_id=action_id,
            capability=step.capability,
            request_digest=request_digest,
            effect_state=effect_state,
            target_ref=step.target,
            started_at=started_at,
            finished_at=finished_at,
            observation_refs=observation_refs,
            undo_ref=undo_ref,
            reconciliation_ref=reconciliation_ref,
            error=error,
            verification=verification,
            verifier="intent-shell-observer",
            evidence_refs=(step.target, step.postcondition[:180]),
        )


def plan_for_selection(
    request: IntentRequest, candidates: Sequence[ResolvedCandidate], candidate_id: str
) -> Plan:
    """Re-compile a NEEDS_SELECTION plan once the operator picked a candidate."""
    chosen = [c for c in candidates if c.candidate_id == candidate_id]
    if len(chosen) != 1:
        raise PlannerError(
            f"selection {candidate_id!r} must name exactly one of the offered candidates"
        )
    return compile_plan(request, tuple(chosen))


def _journal_mismatch(
    journal: Mapping[str, object], planned: str, relative: str
) -> str:
    """The adapter's own words about *what* it acted on, checked against the plan.

    A record may name the target as an absolute path or as the registered
    root-relative document; either spelling of the planned target is a match, and
    anything else is a substitution the observer must not bless with PASS.
    """
    acted = journal.get("target")
    if not isinstance(acted, str) or not acted.strip():
        return ""
    folded = _fold(acted)
    if folded == _fold(planned):
        return ""
    if relative and folded == _fold(relative):
        return ""
    if relative and folded.endswith("/" + _fold(relative)):
        return ""
    return acted


def _observation_refs(
    identity: TargetIdentity | None, journal: Mapping[str, object] | None, action_id: str
) -> tuple[str, ...]:
    refs: list[str] = []
    if identity is not None and identity.exists:
        refs.append(f"observed://target-identity/{identity.digest[:24]}")
        refs.append(f"observed://size/{identity.size}")
    else:
        refs.append("observed://no-current-target")
    if journal is not None:
        refs.append(f"observed://adapter-journal/{action_id[:24]}")
    return tuple(refs)


def _unmet_checks(
    checks: Sequence[tuple[str, str, str]], identity: TargetIdentity | None
) -> list[str]:
    unmet: list[str] = []
    for check, target, expected in checks:
        if identity is None:
            unmet.append(f"{check}@{target}: no current observation")
            continue
        if check == "target.exists":
            ok = identity.exists
        elif check == "target.absent":
            ok = not identity.exists
        elif check == "target.readable":
            ok = identity.exists and identity.readable
        elif check == "target.digest":
            ok = identity.exists and identity.digest == expected
        else:  # target.bytes
            comparison, _, number = expected.partition("=")
            wanted = int(number)
            size = identity.size if identity.exists else -1
            ok = size >= wanted if comparison == ">=" else size == wanted
        if not ok:
            unmet.append(f"{check}={expected}@{target}" if expected else f"{check}@{target}")
    return unmet


def _journal_code(journal: Mapping[str, object] | None) -> str:
    if journal is None:
        return ""
    code = journal.get("code")
    return str(code) if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{4,64}", code) else ""


def _journal_evidence(journal: Mapping[str, object]) -> tuple[str, ...]:
    raw = journal.get("evidence")
    if isinstance(raw, (list, tuple)):
        return tuple(str(item)[:200] for item in raw)[:5]
    if isinstance(raw, str) and raw:
        return (raw[:200],)
    return ()


def _reconciliation_ref(
    task_id: str, action_id: str, journal: Mapping[str, object] | None
) -> str:
    if journal is not None:
        given = journal.get("reconciliation_ref")
        if isinstance(given, str) and given.strip():
            return given.strip()[:200]
    return f"reconcile://{task_id}/{action_id}"


def _has_preview(plan: Plan, step: PlanStep) -> bool:
    """A concrete preview of *this exact* target, from the plan's digital twin."""
    twin = plan.digital_twin
    if not isinstance(twin, Mapping):
        return False
    previews = twin.get("previews")
    if not isinstance(previews, Mapping):
        return False
    entry = previews.get(step.step_id)
    return (
        isinstance(entry, Mapping)
        and isinstance(entry.get("digest"), str)
        and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", str(entry["digest"])))
        and entry.get("target") == step.target
        and isinstance(entry.get("changes"), (list, tuple))
        and len(entry.get("changes") or ()) > 0  # type: ignore[arg-type]
    )
