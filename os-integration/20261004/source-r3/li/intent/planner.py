"""Compile a resolved candidate into ``li.hz.plan.Plan`` — HZ-061, ARCHITECTURE §5.1/§5.2.

Dependency direction inside this package is one-way::

    shell.py  ->  planner.py  <-  resolver.py

so ``planner`` must never import ``resolver`` (``resolver`` calls
:func:`compile_plan`).  The types that both halves need — the confirmed
:class:`TargetIdentity` and the :class:`ResolvedCandidate` — are therefore owned
here.

The planner is the module that makes a command line *unconstructable*:

* a :class:`PlanStep` (frozen contract in ``li/hz/plan.py``) has no field that can
  hold one, and this module adds none;
* :func:`checked_arguments` accepts only argument names the capability registry
  declared, and only scalar values, and rejects the banned keys and shell
  metacharacters outright (:data:`BANNED_ARGUMENT_KEYS`);
* :func:`build_postcondition` emits a bounded machine grammar
  (:data:`POSTCONDITION_CHECKS`) — free text, and therefore a command line, cannot
  be expressed in it;
* the resulting step's ``target`` is validated by :class:`li.hz.plan.PlanStep`
  itself, which rejects a target that names a shell.

Nothing in this module touches the filesystem, a network or a model: it is a pure
function of the candidate it was handed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Mapping, Sequence

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import (
    EffectClass,
    IntentRequest,
    Plan,
    PlanStep,
    PrivilegeClass,
    Reversibility,
)
from li.hz.policy import PolicyClass, policy_for_step
from li.hz.values import canonical_digest, stable_id

__all__ = [
    "BANNED_ARGUMENT_KEYS",
    "COMMAND_SHAPED_KEYS",
    "POSTCONDITION_CHECKS",
    "PlannerError",
    "ResolvedCandidate",
    "TargetIdentity",
    "build_postcondition",
    "checked_arguments",
    "compile_candidate",
    "compile_plan",
    "compile_step",
    "digest64",
    "parse_postcondition",
    "selection_fault",
]

#: Argument names that would turn a typed step into a command line.  Any of these,
#: in any case, anywhere in a step's arguments is refused rather than sanitised.
BANNED_ARGUMENT_KEYS: frozenset[str] = frozenset(
    {
        "cmd",
        "command",
        "commandline",
        "eval",
        "execute",
        "exe",
        "executable",
        "expr",
        "invocation",
        "program",
        "run",
        "script",
        "shell",
        "argv",
        "args",
        "arguments",
        "powershell",
        "bash",
        "sh",
        "zsh",
        "stdin",
        "subprocess",
    }
)

#: The names that would *be* a command line.  ``li/hz/plan.py`` legitimately owns a
#: field called ``arguments`` (the typed slot mapping), so it is guarded by the
#: declared-slot rule in :func:`checked_arguments` rather than by name.
COMMAND_SHAPED_KEYS: frozenset[str] = frozenset(
    {
        "argv",
        "bash",
        "cmd",
        "command",
        "command_line",
        "commandline",
        "eval",
        "execute",
        "exe",
        "executable",
        "expr",
        "invocation",
        "powershell",
        "program",
        "run",
        "script",
        "shell",
        "sh",
        "subprocess",
        "zsh",
    }
)

#: Anything that looks like shell syntax inside an argument *value* is refused too.
_SHELL_SYNTAX_RE = re.compile(r"(?:&&|\|\||;|\||`|\$\(|>>?|<<|\\n|\r|\n|\bsudo\b)", re.I)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_INT_RE = re.compile(r"^(?:0|[1-9][0-9]{0,18})$")
_CLAUSE_SEP = " && "
#: The target is named once, before this separator, and every clause after it applies
#: to that same target — so a long absolute path cannot blow the 500 char bound and a
#: clause cannot introduce a second target behind the plan's back.
_TARGET_SEP = " :: "

#: The complete observation grammar the Intent Shell verifier understands.  A
#: target is a registered reference *or* an absolute path, so the check names are
#: deliberately not path-specific.
POSTCONDITION_CHECKS: tuple[str, ...] = (
    "target.exists",
    "target.absent",
    "target.readable",
    "target.digest",
    "target.bytes",
)
_VALUELESS_CHECKS = frozenset({"target.exists", "target.absent", "target.readable"})
#: Characters that would let a clause carry shell structure or a second command.
#: Backslash is *not* among them: ``li/hz/plan.py`` accepts a Windows absolute path.
_FORBIDDEN_TARGET_CHARS = frozenset(" \t\r\n&|;<>`$*?!'\"")


class PlannerError(ValueError):
    """A plan could not be compiled without inventing scope, a target or a command."""


@dataclass(frozen=True)
class TargetIdentity:
    """What a *current* re-read of a target showed (never an index row).

    ``digest`` is 64 lowercase hex of the current bytes, ``size`` the current byte
    count and ``mtime_ns`` a decimal string, so the same observation can be placed
    in the action-contract precondition without a second read.
    """

    target: str
    exists: bool
    digest: str = ""
    size: int = 0
    mtime_ns: str = "0"
    readable: bool = False
    is_directory: bool = False
    observed_via: str = "current-read"

    def __post_init__(self) -> None:
        if not isinstance(self.target, str) or not self.target.strip():
            raise PlannerError("target is required")
        if type(self.exists) is not bool or type(self.readable) is not bool:
            raise PlannerError("exists/readable must be bool")
        if self.exists and not _HEX64_RE.match(self.digest or ""):
            raise PlannerError("an existing target needs a 64-hex digest")
        if type(self.is_directory) is not bool:
            raise PlannerError("is_directory must be bool")
        if isinstance(self.size, bool) or not isinstance(self.size, int) or self.size < 0:
            raise PlannerError("size must be a non-negative int")
        if not _INT_RE.match(str(self.mtime_ns)):
            raise PlannerError("mtime_ns must be an unsigned decimal string")

    @property
    def precondition_digest(self) -> str:
        return f"sha256:{self.digest}" if self.digest else ""

    def to_public_dict(self) -> dict[str, object]:
        return {
            "target": self.target,
            "exists": self.exists,
            "digest": self.digest,
            "size": self.size,
            "mtime_ns": str(self.mtime_ns),
            "readable": self.readable,
            "is_directory": self.is_directory,
            "observed_via": self.observed_via,
        }


@dataclass(frozen=True)
class ResolvedCandidate:
    """One winner-shaped answer from the resolver: capability + exact target + slots.

    ``arguments`` are the only thing that may reach the adapter, and
    :func:`checked_arguments` re-validates them at compile time — a candidate built
    by hand cannot smuggle a command line past the planner.
    """

    capability: str
    capability_version: str
    target: str
    effect: EffectClass
    privilege: PrivilegeClass
    reversibility: Reversibility
    arguments: Mapping[str, object] = field(default_factory=dict)
    observation_checks: tuple[str, ...] = ("target.exists", "target.readable")
    identity: TargetIdentity | None = None
    #: The postimage the postcondition must observe.  Empty means "unchanged from the
    #: identity this step was planned from", which is the honest expectation for a
    #: read (§5: a preview is evidence about a plan, not proof of the later effect).
    expected_digest: str = ""
    score: int = 0
    matched_terms: tuple[str, ...] = ()
    origin: str = "registry"
    accepted_args: tuple[str, ...] = ()
    compensation: str | None = None
    idempotent: bool = True
    timeout_seconds: int = 5

    def __post_init__(self) -> None:
        if not isinstance(self.capability, str) or not self.capability.strip():
            raise PlannerError("capability is required")
        if not isinstance(self.capability_version, str) or not self.capability_version.strip():
            raise PlannerError("capability_version is required (versioned registry, §5.4)")
        if not isinstance(self.effect, EffectClass) or not isinstance(
            self.privilege, PrivilegeClass
        ) or not isinstance(self.reversibility, Reversibility):
            raise PlannerError("effect/privilege/reversibility must be hz enums")
        if not isinstance(self.accepted_args, tuple) or any(
            not isinstance(a, str) or not a for a in self.accepted_args
        ):
            raise PlannerError("accepted_args must be a tuple of declared argument names")
        if not isinstance(self.observation_checks, tuple) or not self.observation_checks:
            raise PlannerError("observation_checks must be a non-empty tuple")
        for check in self.observation_checks:
            if check not in POSTCONDITION_CHECKS:
                raise PlannerError(f"unknown observation check {check!r}")
        if isinstance(self.identity, TargetIdentity):
            if self.identity.target != self.target:
                raise PlannerError("candidate identity was observed for a different target")

    @property
    def candidate_id(self) -> str:
        return f"{self.capability}@{self.target}"


def digest64(value: object) -> str:
    """A bare 64-hex digest (the action contract rejects a ``sha256:`` prefix)."""
    return canonical_digest(value).split(":", 1)[1]


def checked_arguments(
    candidate: ResolvedCandidate, declared: Sequence[str] | None = None
) -> dict[str, object]:
    """The typed-argument gate: declared names only, scalars only, never a command."""
    allowed = tuple(declared if declared is not None else candidate.accepted_args)
    for name in allowed:
        if name in BANNED_ARGUMENT_KEYS or name.lower() in BANNED_ARGUMENT_KEYS:
            raise PlannerError(f"capability declares a banned argument name {name!r}")
    arguments = dict(candidate.arguments or {})
    for name in arguments:
        if not isinstance(name, str) or not name.strip():
            raise PlannerError("argument names must be non-empty strings")
        if name in BANNED_ARGUMENT_KEYS or name.lower() in BANNED_ARGUMENT_KEYS:
            raise PlannerError(
                f"argument {name!r} is refused: a typed step cannot carry a command line"
            )
        if name not in allowed:
            raise PlannerError(
                f"argument {name!r} is not declared by {candidate.capability}; "
                "the planner may not invent slots"
            )
    for name, value in arguments.items():
        if isinstance(value, bool) or isinstance(value, (int, float, str)) or value is None:
            pass
        elif isinstance(value, (list, tuple)) and all(
            isinstance(item, (str, int)) and not isinstance(item, bool) for item in value
        ):
            raise PlannerError(
                f"argument {name!r} looks like an argv vector; only scalar slots are typed"
            )
        else:
            raise PlannerError(f"argument {name!r} must be a scalar slot value")
        if isinstance(value, str):
            if _SHELL_SYNTAX_RE.search(value):
                raise PlannerError(
                    f"argument {name!r} contains shell syntax and is refused, not sanitised"
                )
            if value.lower().startswith(("cmd:", "powershell:", "sh:", "bash:", "&")):
                raise PlannerError(f"argument {name!r} names a shell and is refused")
    return arguments


def build_postcondition(
    checks: Sequence[str],
    target: str,
    *,
    digest: str = "",
    min_bytes: int | None = None,
) -> str:
    """One machine-checkable string, from the bounded grammar and nothing else.

    Shape::

        "<target> :: <check>[=<expected>] [&& <check>[=<expected>]]*"

    The target is named once so a long absolute path cannot push the string past the
    contract's 500 character bound, and a clause can never introduce a second target.
    """
    if not checks:
        raise PlannerError("a step needs at least one observation check")
    if not isinstance(target, str) or not target.strip():
        raise PlannerError("postcondition needs a target")
    if any(char in _FORBIDDEN_TARGET_CHARS for char in target):
        raise PlannerError(
            "postcondition target carries whitespace or shell syntax and is refused"
        )
    if _TARGET_SEP in target:
        raise PlannerError("postcondition target may not contain the clause separator")
    clauses: list[str] = []
    for check in checks:
        if check not in POSTCONDITION_CHECKS:
            raise PlannerError(f"unknown observation check {check!r}")
        if check == "target.digest":
            if not _HEX64_RE.match(digest or ""):
                raise PlannerError("target.digest needs the 64-hex identity it was planned from")
            clauses.append(f"{check}={digest}")
        elif check == "target.bytes":
            if min_bytes is None or min_bytes < 0:
                raise PlannerError("target.bytes needs a non-negative lower bound")
            clauses.append(f"{check}=>={int(min_bytes)}")
        else:
            clauses.append(check)
    text = target + _TARGET_SEP + _CLAUSE_SEP.join(clauses)
    if len(text) > 500:
        raise PlannerError(
            f"postcondition exceeds the 500 character bound ({len(text)} for {target!r})"
        )
    return text


def parse_postcondition(text: str) -> tuple[tuple[str, str, str], ...]:
    """``((check, target, expected), ...)``; anything outside the grammar raises."""
    if not isinstance(text, str) or not text.strip():
        raise PlannerError("postcondition is required")
    if len(text) > 500:
        raise PlannerError("postcondition exceeds the 500 character bound")
    if _TARGET_SEP not in text:
        raise PlannerError("postcondition must name one target followed by the clause list")
    target, _, clause_list = text.partition(_TARGET_SEP)
    target = target.strip()
    if not target or any(char in _FORBIDDEN_TARGET_CHARS for char in target):
        raise PlannerError(f"postcondition target {target!r} is not a bare target")
    parsed: list[tuple[str, str, str]] = []
    for clause in clause_list.split(_CLAUSE_SEP):
        clause = clause.strip()
        if not clause:
            raise PlannerError("postcondition has an empty clause")
        check, _, expected = clause.partition("=")
        check = check.strip()
        if check not in POSTCONDITION_CHECKS:
            raise PlannerError(f"postcondition check {check!r} is unknown")
        expected = expected.strip()
        if check in _VALUELESS_CHECKS:
            if expected:
                raise PlannerError(f"{check} takes no expectation")
        elif check == "target.digest":
            if not _HEX64_RE.match(expected):
                raise PlannerError("target.digest needs a 64-hex expectation")
        elif check == "target.bytes":
            comparison = ">=" if expected.startswith(">=") else "="
            number = expected[2:] if comparison == ">=" else expected
            if not _INT_RE.match(number):
                raise PlannerError("target.bytes needs a non-negative integer expectation")
            expected = f"{comparison}{int(number)}"
        parsed.append((check, target, expected))
    if not parsed:
        raise PlannerError("postcondition has no clauses")
    return tuple(parsed)


def selection_fault(
    capability: str, candidates: Sequence[str], reason: str = ""
) -> CapabilityFault:
    """The §5.2 'request target selection' refusal, with every tied candidate."""
    ordered = tuple(sorted({c for c in candidates if c}))
    if not ordered:
        raise PlannerError("NEEDS_SELECTION requires candidates")
    return CapabilityFault(
        state=AvailabilityState.NEEDS_SELECTION,
        capability=capability,
        code="HZ_INTENT_AMBIGUOUS_TARGET",
        reason=reason or "two or more candidates tie on score; none may be silently picked",
        owner="HEZ",
        next_action="operator.select_target",
        message="More than one target matches. Pick one and it will be planned exactly.",
        candidates=ordered,
        evidence_refs=ordered,
    )


def compile_step(request: IntentRequest, candidate: ResolvedCandidate) -> PlanStep:
    """One fully typed step.  Every §5.1 field is required, none is invented."""
    arguments = checked_arguments(candidate)
    if candidate.identity is None:
        raise PlannerError(
            f"{candidate.capability} has no current target identity; "
            "an index row alone may not be planned (stale index rule)"
        )
    effecting = candidate.effect in (
        EffectClass.LOCAL_WRITE,
        EffectClass.PROCESS,
        EffectClass.EXTERNAL,
    )
    compensation = candidate.compensation
    if effecting and candidate.reversibility is Reversibility.IRREVERSIBLE and not compensation:
        raise PlannerError("an IRREVERSIBLE effecting step must name a compensation or be denied")
    postcondition = build_postcondition(
        candidate.observation_checks,
        candidate.target,
        digest=candidate.expected_digest or candidate.identity.digest,
        min_bytes=candidate.identity.size,
    )
    step_id = stable_id("step", request.request_id, candidate.capability, candidate.target)
    return PlanStep(
        step_id=step_id,
        capability=candidate.capability,
        capability_version=candidate.capability_version,
        target=candidate.target,
        arguments=arguments,
        privilege=candidate.privilege,
        effect=candidate.effect,
        reversibility=candidate.reversibility,
        postcondition=postcondition,
        precondition_digest=candidate.identity.precondition_digest,
        timeout_seconds=max(1, min(30, int(candidate.timeout_seconds))),
        compensation=compensation,
    )


def compile_candidate(request: IntentRequest, candidate: ResolvedCandidate) -> Plan:
    """A single-step plan for the winner."""
    return compile_plan(request, (candidate,))


def compile_plan(
    request: IntentRequest,
    candidates: Sequence[ResolvedCandidate],
    *,
    selection: CapabilityFault | None = None,
    ambiguities: tuple[str, ...] = (),
) -> Plan:
    """An ordered :class:`Plan`; ``selection``/``ambiguities`` are carried verbatim."""
    if selection is not None and tuple(candidates):
        raise PlannerError("a NEEDS_SELECTION plan carries no executable steps yet")
    steps: list[PlanStep] = []
    ordered: list[str] = []
    for candidate in candidates:
        step = compile_step(request, candidate)
        if step.step_id in ordered:
            raise PlannerError(f"duplicate step {step.step_id} compiled from distinct candidates")
        depends_on = tuple(ordered[-1:]) if ordered else ()
        if depends_on:
            step = replace(step, depends_on=depends_on)
        steps.append(step)
        ordered.append(step.step_id)
    steps_tuple = tuple(steps)
    plan_id = stable_id(
        "plan",
        request.request_id,
        [
            [s.step_id, s.capability, s.capability_version, s.target, canonical_json_args(s)]
            for s in steps_tuple
        ],
        None if selection is None else selection.to_public_dict(),
        tuple(ambiguities),
    )
    return Plan(
        plan_id=plan_id,
        request_id=request.request_id,
        steps=steps_tuple,
        ambiguities=tuple(ambiguities),
        selection=selection,
        objective_digest=digest64(
            [request.objective, request.channel, request.locale, request.request_id]
        ),
    )


def canonical_json_args(step: PlanStep) -> dict[str, object]:
    """The step's typed slots in wire form (used for the plan identity digest)."""
    return {k: step.arguments[k] for k in sorted(step.arguments)}


def policy_of(step: PlanStep) -> PolicyClass:
    """Re-export so callers classify from the declared effect, never a label.

    The authority/id guard itself lives in :mod:`li.intent.resolver` — the planner
    never sees an authority, so it can neither widen one nor be tricked into it.
    """
    return policy_for_step(step)
