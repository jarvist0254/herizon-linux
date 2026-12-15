"""Herizon Intent Shell — HZ-061 (ARCHITECTURE §5.1, §5.2, §3.2).

One dependency direction, so nothing can reach an effect by a shorter route::

    li/intent/shell.py  ->  li/intent/resolver.py  ->  li/intent/planner.py
             \\                     \\                      \\
              -> li/capabilities/broker.py   (called, never edited)
              -> li/hz/*                     (frozen vocabulary: imported, not redefined)

* :mod:`li.intent.resolver` — outcome → candidates, ambiguity *detected*;
* :mod:`li.intent.planner` — candidates → ``li.hz.plan.Plan`` of typed ``PlanStep``;
* :mod:`li.intent.shell` — plan → broker execute → postcondition → ``ActionReceipt``;
* :mod:`li.intent.fixtures` — the §G9 fault fixtures as data, shared with
  ``tests/hz/test_g9_offline_slice.py`` so the lane has exactly one set.

``fixtures`` is deliberately *not* re-exported here: building a fixture writes a
disposable workspace, and ``import li.intent`` must stay side-effect free.  Import it
by name — ``from li.intent import fixtures`` — and pass a ``tmp_path`` to
``fixtures.build(name, root)`` or ``fixtures._self_check(root)``.

A command line cannot be expressed anywhere in this package: no function accepts one,
no dataclass field holds one, and the observation grammar is closed.
"""
from li.intent.planner import (
    BANNED_ARGUMENT_KEYS,
    POSTCONDITION_CHECKS,
    PlannerError,
    ResolvedCandidate,
    TargetIdentity,
    build_postcondition,
    checked_arguments,
    compile_plan,
    compile_step,
    digest64,
    parse_postcondition,
    selection_fault,
)
from li.intent.resolver import (
    CAPABILITY_SCOPES,
    SOURCE_CLASSES,
    TRUSTED_SOURCES,
    CapabilityRegistry,
    FileIntelligence,
    IndexRow,
    Inventory,
    InventoryRow,
    RegistryEntry,
    Resolution,
    ResolverError,
    resolve,
)
from li.intent.shell import (
    EXECUTE_STATES,
    ExecuteResult,
    IntentShell,
    ReceiptLedger,
    StepOutcome,
    broker_fault,
    build_action_payload,
    plan_for_selection,
)

__all__ = [
    "BANNED_ARGUMENT_KEYS",
    "POSTCONDITION_CHECKS",
    "CAPABILITY_SCOPES",
    "SOURCE_CLASSES",
    "TRUSTED_SOURCES",
    "EXECUTE_STATES",
    "CapabilityRegistry",
    "ExecuteResult",
    "FileIntelligence",
    "IndexRow",
    "IntentShell",
    "Inventory",
    "InventoryRow",
    "PlannerError",
    "ReceiptLedger",
    "RegistryEntry",
    "Resolution",
    "ResolvedCandidate",
    "ResolverError",
    "StepOutcome",
    "TargetIdentity",
    "broker_fault",
    "build_action_payload",
    "build_postcondition",
    "checked_arguments",
    "compile_plan",
    "compile_step",
    "digest64",
    "parse_postcondition",
    "plan_for_selection",
    "resolve",
    "selection_fault",
]
