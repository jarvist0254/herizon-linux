"""Parallel model routing, serialized effects — ARCHITECTURE.md §6 (HZ-064).

§6's closing rule: *"Model routing may be parallel; effects remain serialized by the
capability broker and durable store."*  This module implements the first half and makes
the second half impossible from here: :func:`fan_out` runs heads concurrently and
returns their envelopes in the *declared* order, whatever order they finished in.

There is deliberately no ``fan_out_effects``.  Heads are read-only reasoning stages, so
the only sequence an effect may come from is the plan the broker already serializes;
:func:`effect_sequence` projects that order out of a :class:`~li.hz.plan.Plan` and never
invokes anything.

Reuses instead of forking (§12): the declared-order, rejection-recording shape of
:func:`li.smart_router.select_route` (which likewise never loads a model and never
changes state) and the ``lane`` vocabulary of
:class:`li.hz.envelope.HeadEnvelope`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Sequence

from li.hz.envelope import HeadEnvelope, HeadName
from li.hz.plan import EffectClass, Plan

__all__ = [
    "EFFECT_SERIALIZATION_OWNER",
    "MAX_PARALLEL_HEADS",
    "FanOutError",
    "HeadOutcome",
    "effect_sequence",
    "fan_out",
    "lanes_of",
]

#: §6 allows parallel *routing*; the cap exists so a fan-out cannot become a
#: resource-admission bypass (PyRe owns admission, HZ-065).
MAX_PARALLEL_HEADS = 8

#: Who may serialize effects.  Named so a test can assert this module is not it.
EFFECT_SERIALIZATION_OWNER = "li/capabilities/broker.py + li/work_store.py"


class FanOutError(RuntimeError):
    """A head raised.  The report is refused rather than delivered half-built."""


@dataclass(frozen=True)
class HeadOutcome:
    """One head's slot: the envelope it produced, the error it raised, its position."""

    index: int
    head: HeadName
    envelope: HeadEnvelope | None = None
    error: BaseException | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.head, HeadName):
            raise FanOutError("a head outcome must name a HeadName")
        if (self.envelope is None) == (self.error is None):
            raise FanOutError("a head outcome carries either an envelope or an error")

    @property
    def ok(self) -> bool:
        return self.error is None


def _run_one(index: int, head: object, envelope: object) -> HeadOutcome:
    try:
        produced = head.run(envelope)  # type: ignore[attr-defined]
    except BaseException as exc:  # noqa: BLE001 - re-raised in declared order
        return HeadOutcome(index, head.name, None, exc)  # type: ignore[attr-defined]
    return HeadOutcome(index, head.name, produced, None)  # type: ignore[attr-defined]


def fan_out(heads: Sequence[object], envelope: object) -> tuple[HeadEnvelope, ...]:
    """Run every head, returning envelopes in *declared* order.

    ``heads`` order is the contract: the result is index-aligned with the input even
    when the threads finish in the opposite order.  Nothing here executes — a head
    receives a :class:`~li.heads.base.HeadInput`, whose payload allowlist rejects any
    callable, adapter, broker, client or handler, and
    :func:`li.heads.base.assert_effect_free_signature` has already rejected a ``run``
    that could take one.
    """
    from li.heads.base import (  # local import: routing is a dependency of the runner
        HeadContractError,
        HeadInput,
        assert_effect_free_signature,
    )

    if not isinstance(envelope, HeadInput):
        raise FanOutError("fan_out takes a HeadInput as its second argument")
    collected = tuple(heads)
    for head in collected:
        assert_effect_free_signature(head)
    if not collected:
        return ()
    workers = min(MAX_PARALLEL_HEADS, len(collected))
    if workers == 1:
        outcomes = [_run_one(index, head, envelope) for index, head in enumerate(collected)]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_run_one, index, head, envelope)
                for index, head in enumerate(collected)
            ]
            # ``as_completed`` is what would leak completion order into the result;
            # reading each submitted future in submission order is what keeps it stable.
            outcomes = [future.result() for future in futures]
    outcomes = sorted(outcomes, key=lambda item: item.index)
    for outcome in outcomes:
        if not outcome.ok:
            error = outcome.error
            if isinstance(error, HeadContractError):
                # A §6 contract breach is the API-level answer; keep its type intact.
                raise error
            raise FanOutError(
                f"{outcome.head.value} failed: {type(error).__name__}: {error}"
            ) from error
    return tuple(outcome.envelope for outcome in outcomes)


def lanes_of(envelopes: Sequence[HeadEnvelope]) -> dict[str, str]:
    """Which lane *would* carry inference for each envelope in this report."""
    return {env.head.value: env.lane for env in envelopes}


def effect_sequence(plan: Plan) -> tuple[tuple[str, str], ...]:
    """The order effects must later be serialized in.  A read-only projection.

    ``NONE`` steps are observation, not effect, and are dropped; every remaining
    ``(step_id, effect)`` pair is reported so a caller can see exactly what the broker
    would have to serialize.  This function never runs anything.
    """
    if not isinstance(plan, Plan):
        raise TypeError("effect_sequence takes a typed Plan")
    return tuple(
        (step.step_id, step.effect.value)
        for step in plan.steps
        if step.effect is not EffectClass.NONE
    )
