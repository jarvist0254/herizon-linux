"""Linux service adapter and the CLI lifecycle port, behind an injected runner.

HARD boundary, and the reason this module exists in its current shape: **the suite
never executes service control.**  ``docs/portfolio/LINUX_SPEC.md`` gives "Linux
adapters cover ... package/service operations and recovery" and "Keep a narrow
privileged boundary for system operations", and ARCHITECTURE's registry section
requires that an unsupported operation return a structured refusal.  So:

* every command is an **argv tuple**, never a shell string -- ``li/hz/plan.py``'s
  ``PlanStep.__post_init__`` refuses a target that names a shell (``cmd:``,
  ``powershell:``, ``sh:``, ``bash:``) and the same rule is applied to argv here;
* read-only observations (``systemctl show``, ``is-active``) are dispatched through
  the injected :data:`Runner`;
* a *mutating* plan is never dispatched at all.  :meth:`LinuxServiceAdapter.execute`
  refuses it with ``SERVICE_EXECUTION_REFUSED`` before it looks at the runner, so no
  caller -- including production wiring -- can start a unit through this object; and
* the default runner is :class:`RecordingCommandRunner`, which only records.  The
  real runner refuses to be constructed without an operator token, so
  ``tests/hz/test_linux_adapters.py`` can assert that no real runner exists anywhere
  in the suite.

``LinuxLifecyclePort`` is the ported CLI seam: ``li/cli.py:121-160`` defines
``_PowerLifecyclePort`` with exactly ``tournament_pids``, ``resident``,
``validate_choice``, ``load``, ``unload`` and ``release_all``, and injects it into
``li/operator_service.py:435`` ``LifecycleController(port, state_path, choices=...)``.
That injection point is the seam; this class satisfies it without ``/mnt/c``,
``cmd.exe`` or ``nvidia-smi`` (all of which ``li/power.py`` hardcodes at lines 26-65),
and it degrades to a ``partial`` receipt rather than a false ``loaded`` when no
backend client was wired.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from li.hz.availability import OWNER_PLATFORM, AvailabilityState, CapabilityFault
from li.hz.plan import EffectClass, PrivilegeClass, Reversibility
from li.integrations.linux.devices import FACET_SERVICE, facet_fault
from li.integrations.linux.platform import PlatformInfo, SystemView

SERVICE_CAPABILITY = "linux.service"
SERVICE_EXECUTION_REFUSED_CODE = "SERVICE_EXECUTION_REFUSED"
SERVICE_MANAGER_NOT_CHECKED_CODE = "SERVICE_MANAGER_NOT_CHECKED"
SERVICE_NEXT_ACTION = "service.request_privileged_authority"
LIFECYCLE_BACKEND_MISSING_CODE = "LIFECYCLE_BACKEND_NOT_WIRED"

#: The literal operator token.  Passing it is a human decision, never a default.
OPERATOR_AUTHORIZATION_TOKEN = "operator:herizon:linux:service-control"

_UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@:._\-]{0,127}$")
#: Shell vocabulary that must never appear inside one argv element.  Because argv is
#: passed as a list with ``shell=False``, this is a belt-and-braces refusal: a caller
#: cannot smuggle a command line through a "unit name".
_SHELL_METACHARACTERS = ";|&<>$`*?\"'\\"
_FORBIDDEN_ARGV_CHARS = re.compile(
    "[" + re.escape(_SHELL_METACHARACTERS) + r"\x00-\x1f\x7f]"
)
_READ_ONLY_VERBS: frozenset[str] = frozenset(
    {"status", "show", "is-active", "is-enabled", "list-units", "list-unit-files",
     "cat", "get-default", "list-dependencies", "exists"}
)
_MUTATING_VERBS: frozenset[str] = frozenset(
    {"start", "stop", "restart", "reload", "enable", "disable", "mask", "unmask",
     "daemon-reload", "set-default", "kill", "reset-failed", "edit"}
)


class CommandArgumentError(ValueError):
    """The requested argv could not be built safely."""


class ServiceExecutionRefused(CommandArgumentError):
    """A dispatch was asked for on a verb that changes live state.

    ``observe`` returns a :class:`CommandResult`, so the refusal has to travel as an
    exception; :attr:`fault` carries the same structured refusal a caller would get
    from :meth:`LinuxServiceAdapter.execute`.
    """

    def __init__(self, fault: CapabilityFault) -> None:
        super().__init__(fault.reason)
        self.fault = fault


@dataclass(frozen=True)
class CommandResult:
    """One recorded (or, in production, observed) invocation result."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    source: str = "recorded"

    def __post_init__(self) -> None:
        argv = tuple(self.argv)
        if not argv or any(not isinstance(part, str) or not part for part in argv):
            raise ValueError("argv must be a non-empty tuple of non-empty strings")
        if isinstance(self.returncode, bool) or not isinstance(self.returncode, int):
            raise ValueError("returncode must be an int")
        object.__setattr__(self, "argv", argv)

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def to_public_dict(self) -> dict[str, object]:
        return {
            "argv": list(self.argv),
            "returncode": self.returncode,
            "source": self.source,
            "stdout_bytes": len(self.stdout.encode("utf-8")),
            "stderr": self.stderr.strip()[:200],
        }


#: The command-runner seam.  Mirrors ``li/capabilities/action_runtime.py:64``
#: (``Runner = Callable[..., object]``) but states the result type.
Runner = Callable[[Sequence[str]], CommandResult]


@dataclass(frozen=True)
class RecordingCommandRunner:
    """The default :data:`Runner`.  It records; it cannot execute.

    ``responses`` maps the verb (argv[1] for ``systemctl``-shaped calls, else argv[0])
    to canned stdout so a test can drive parsing without a machine.
    """

    invocations: list[tuple[str, ...]] = field(default_factory=list)
    responses: Mapping[str, str] = field(default_factory=dict)
    returncode: int = 0

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        parts = tuple(str(part) for part in argv)
        if not parts or any(not part for part in parts):
            raise CommandArgumentError("argv must be non-empty strings")
        self.invocations.append(parts)
        stdout = self._response_for(parts)
        return CommandResult(
            argv=parts, returncode=self.returncode, stdout=stdout, source="recorded"
        )

    def _response_for(self, argv: tuple[str, ...]) -> str:
        """Resolve canned stdout: whole argv, then argv right-to-left, then "".

        Right-to-left means a caller can key on the verb (``"show"``, ``"is-active"``)
        without knowing the binary, and an unkeyed argv records as an empty -- not a
        fabricated -- result.
        """
        responses = dict(self.responses)
        exact = responses.get("\x1f".join(argv))
        if exact is not None:
            return str(exact)
        for part in reversed(argv):
            if part in responses:
                return str(responses[part])
        return ""

    @property
    def calls(self) -> tuple[tuple[str, ...], ...]:
        return tuple(self.invocations)

    def verbs(self) -> tuple[str, ...]:
        out: list[str] = []
        for parts in self.invocations:
            out.append(parts[1] if len(parts) > 1 else parts[0])
        return tuple(out)

    def clear(self) -> None:
        self.invocations.clear()


_REAL_RUNNER_CONSTRUCTIONS = 0


class RealExecutionRefused(PermissionError):
    """Raised instead of building a runner that could touch a live system."""


class RealCommandRunner:
    """The only class here that can spawn a process, and it will not open itself.

    Construction requires :data:`OPERATOR_AUTHORIZATION_TOKEN`, so an accidental
    ``RealCommandRunner()`` anywhere -- in the suite or in a caller that has not been
    given the token -- raises.  ``subprocess`` is imported *inside* ``__call__`` so
    importing this module cannot even bind the spawn machinery.
    """

    def __init__(self, *, operator_authorization: str | None = None, timeout_seconds: int = 30) -> None:
        global _REAL_RUNNER_CONSTRUCTIONS
        if operator_authorization != OPERATOR_AUTHORIZATION_TOKEN:
            # Deliberately before the counter: a refused construction never happened.
            raise RealExecutionRefused(
                "real command execution is not authorized in this context"
            )
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 0 < timeout_seconds <= 3600:
            raise ValueError("timeout_seconds must be an int in 1..3600")
        _REAL_RUNNER_CONSTRUCTIONS += 1
        self.timeout_seconds = timeout_seconds

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        parts = tuple(str(part) for part in argv)
        if not parts or any(not part for part in parts):
            raise CommandArgumentError("argv must be non-empty strings")
        import subprocess  # noqa: PLC0415 - bound only in the authorized execution path

        completed = subprocess.run(  # noqa: S603 - no shell, argv only
            list(parts),
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            check=False,
            shell=False,
        )
        return CommandResult(
            argv=parts,
            returncode=int(completed.returncode),
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            source="executed",
        )


def real_runner_constructions() -> int:
    """How many authorized real runners exist.  The suite asserts this stays 0."""
    return _REAL_RUNNER_CONSTRUCTIONS


@dataclass(frozen=True)
class CommandPlan:
    """A declared invocation with the same fields a ``PlanStep`` carries."""

    argv: tuple[str, ...]
    capability: str
    effect: EffectClass
    privilege: PrivilegeClass
    reversibility: Reversibility
    postcondition: str
    read_only: bool
    unit: str = ""
    preview_only: bool = True

    def __post_init__(self) -> None:
        argv = tuple(self.argv)
        if not argv or any(not isinstance(part, str) or not part for part in argv):
            raise CommandArgumentError("argv must be non-empty strings")
        for part in argv:
            if _FORBIDDEN_ARGV_CHARS.search(part):
                raise CommandArgumentError("argv may not carry shell metacharacters")
        object.__setattr__(self, "argv", argv)
        if not isinstance(self.effect, EffectClass):
            raise ValueError("effect must be an EffectClass")
        if not isinstance(self.privilege, PrivilegeClass):
            raise ValueError("privilege must be a PrivilegeClass")
        if not isinstance(self.reversibility, Reversibility):
            raise ValueError("reversibility must be a Reversibility")
        if not isinstance(self.postcondition, str) or not self.postcondition.strip():
            raise ValueError("postcondition is required")
        if type(self.read_only) is not bool:
            raise ValueError("read_only must be bool")
        if not self.read_only and self.effect is EffectClass.READ:
            raise ValueError("a mutating plan may not claim a READ effect")
        if not isinstance(self.preview_only, bool):
            raise ValueError("preview_only must be bool")


#: The unit states ``parse_active`` may answer with.  Anything else is "unknown".
_ACTIVE_STATES: frozenset[str] = frozenset(
    {"active", "inactive", "failed", "activating", "deactivating"}
)


def check_unit(unit: str) -> str:
    """Validate a systemd unit name.  Anything else is refused before it becomes argv."""
    if not isinstance(unit, str) or not _UNIT_RE.match(unit):
        raise CommandArgumentError("unit name is not a safe single token")
    lowered = unit.lower()
    if ";" in lowered or "|" in lowered or "&" in lowered or "=" in lowered:
        raise CommandArgumentError("unit name may not carry separators")
    return unit


def parse_active(stdout: str) -> str:
    """``systemctl show -p ActiveState`` / ``is-active`` text to an explicit answer.

    ``ActiveState=active`` (property form, any casing) and the bare verb form are both
    understood; anything unrecognised is ``"unknown"`` rather than ``"inactive"``,
    because "not running" and "not known" are different operational facts.
    """
    text = (stdout or "").strip()
    if not text:
        return "unknown"
    lowered = text.lower()
    for token in ("active_state=", "activestate=", "sub_state=", "substate="):
        if token in lowered:
            tail = lowered.split(token, 1)[1].strip().split()
            if tail and tail[0] in _ACTIVE_STATES:
                return tail[0]
            return "unknown"
    last = lowered.splitlines()[-1].strip()
    return last if last in _ACTIVE_STATES else "unknown"


@dataclass(frozen=True)
class LinuxServiceAdapter:
    """``systemctl``-shaped adapter.  Read-only dispatch; mutations refused.

    A :class:`RealCommandRunner` is rejected at construction: this object may not even
    hold the machinery to touch a live system.
    """

    runner: RecordingCommandRunner | None = None
    system: SystemView | None = None
    platform: PlatformInfo | None = None
    capability: str = SERVICE_CAPABILITY

    def __post_init__(self) -> None:
        if isinstance(self.runner, RealCommandRunner):
            raise RealExecutionRefused("a service adapter may not hold a real command runner")
        if self.runner is not None and not isinstance(self.runner, RecordingCommandRunner):
            raise TypeError("runner must be a RecordingCommandRunner")

    @property
    def command_runner(self) -> RecordingCommandRunner:
        if self.runner is None:
            # The property returns a fresh double per instance, so an omitted argument
            # can never mean "the real thing".
            object.__setattr__(self, "runner", RecordingCommandRunner())
        return self.runner  # type: ignore[return-value]

    def manager_available(self) -> AvailabilityState:
        if self.platform is None:
            return AvailabilityState.NOT_CHECKED
        from li.integrations.linux.platform import INIT_SYSTEMD  # noqa: PLC0415

        return AvailabilityState.AVAILABLE if self.platform.init == INIT_SYSTEMD else AvailabilityState.UNAVAILABLE

    # -- argv builders ------------------------------------------------------- #

    def argv(self, verb: str, unit: str = "", *, flags: Sequence[str] = ()) -> tuple[str, ...]:
        if verb not in _READ_ONLY_VERBS | _MUTATING_VERBS:
            raise CommandArgumentError("unknown systemctl verb")
        parts = ["systemctl", *flags, verb]
        if unit:
            parts.append(check_unit(unit))
        elif verb not in ("daemon-reload", "set-default", "list-units", "list-unit-files", "get-default"):
            raise CommandArgumentError("this verb needs a unit")
        return tuple(parts)

    def plan(self, verb: str, unit: str = "", *, flags: Sequence[str] = ()) -> CommandPlan:
        read_only = verb in _READ_ONLY_VERBS
        return CommandPlan(
            argv=self.argv(verb, unit, flags=flags),
            capability=self.capability,
            effect=EffectClass.READ if read_only else EffectClass.PROCESS,
            privilege=PrivilegeClass.USER if read_only else PrivilegeClass.ELEVATED,
            reversibility=Reversibility.REVERSIBLE if read_only else Reversibility.COMPENSABLE,
            postcondition=(
                f"systemctl reports the expected state for {unit or verb}"
                if unit
                else f"systemctl {verb} completed"
            ),
            read_only=read_only,
            unit=check_unit(unit) if unit else "",
        )

    # -- the only dispatching operations ------------------------------------- #

    def observe(self, verb: str, unit: str = "") -> CommandResult:
        """A read-only dispatch.  A mutating verb here is a bug, so it is refused."""
        if verb not in _READ_ONLY_VERBS:
            raise ServiceExecutionRefused(self.refusal(verb, unit))
        plan = self.plan(verb, unit)
        return self.command_runner(plan.argv)

    def status(self, unit: str) -> str:
        result = self.observe("is-active", unit)
        return parse_active(result.stdout)

    # -- mutations: planned, never dispatched -------------------------------- #

    def plan_start(self, unit: str) -> CommandPlan:
        return self.plan("start", unit)

    def plan_stop(self, unit: str) -> CommandPlan:
        return self.plan("stop", unit)

    def plan_restart(self, unit: str) -> CommandPlan:
        return self.plan("restart", unit)

    def refusal(self, verb: str = "start", unit: str = "") -> CapabilityFault:
        return facet_fault(
            FACET_SERVICE,
            AvailabilityState.UNAVAILABLE,
            capability=self.capability,
            code=SERVICE_EXECUTION_REFUSED_CODE,
            reason=(
                f"{verb} {unit}".strip()
                + " changes live system state; this adapter only plans it"
            ),
            next_action=SERVICE_NEXT_ACTION,
            message=(
                "Changing a system service was not done. The plan is ready for an "
                "authorized operator."
            ),
            evidence_refs=("verb/" + (verb or "unknown"),),
        )

    def execute(self, plan: CommandPlan) -> CommandResult | CapabilityFault:
        """Read-only plans may run through the recorder; mutating plans cannot."""
        if not isinstance(plan, CommandPlan):
            raise TypeError("execute() takes a CommandPlan")
        if not plan.read_only:
            return self.refusal(plan.argv[1] if len(plan.argv) > 1 else "start", plan.unit)
        return self.command_runner(plan.argv)

    def unsupported_fault(self, *, reason: str) -> CapabilityFault:
        return facet_fault(
            FACET_SERVICE,
            AvailabilityState.NOT_CHECKED,
            capability=self.capability,
            code=SERVICE_MANAGER_NOT_CHECKED_CODE,
            reason=reason,
            next_action="platform.detect_init_system",
            message="The service manager for this system has not been identified.",
        )


# --------------------------------------------------------------------------- #
# CLI lifecycle port (``li/cli.py`` ``_PowerLifecyclePort``)                    #
# --------------------------------------------------------------------------- #

#: The exact method names ``li/cli.py:121-160`` defines on its port.
LIFECYCLE_PORT_METHODS: tuple[str, ...] = (
    "tournament_pids",
    "resident",
    "validate_choice",
    "load",
    "unload",
    "release_all",
)


class LifecycleBackendUnavailable(RuntimeError):
    """No inference backend is wired, so a load cannot be performed."""


@dataclass(frozen=True)
class LinuxLifecyclePort:
    """The Linux answer to ``_PowerLifecyclePort``.

    ``client`` is the injected backend (production would wire an inference-runtime
    client); ``pid_probe`` replaces ``power.runner_pids()``.  With ``client=None``
    every load/unload raises :class:`LifecycleBackendUnavailable`, which
    ``LifecycleController._load`` already converts into a ``partial`` receipt carrying
    the exception name -- a truthful degradation with no crash loop.
    """

    client: object | None = None
    pid_probe: Callable[[], Sequence[str]] | None = None
    log: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)

    def _record(self, name: str, *args: object) -> None:
        self.log.append((name, args))

    def tournament_pids(self) -> tuple[str, ...]:
        if self.pid_probe is None:
            return ()
        return tuple(str(pid) for pid in self.pid_probe())

    def resident(self) -> tuple[str, ...]:
        self._record("resident")
        loaded = getattr(self.client, "loaded", None)
        if loaded is None:
            return ()
        return tuple(str(item.get("name", "")) for item in loaded())  # type: ignore[attr-defined]

    def validate_choice(self, choice: object) -> object | None:
        self._record("validate_choice", getattr(choice, "route", None))
        validator = getattr(self.client, "validate_choice", None)
        if validator is None:
            return None
        return validator(choice)

    def load(self, tag: str, *, num_ctx: int, force: bool = False, num_batch: int | None = None) -> object:
        self._record("load", tag, num_ctx, force, num_batch)
        if self.client is None:
            raise LifecycleBackendUnavailable("no inference runtime is wired for this host")
        if self.tournament_pids() and not force:
            raise RuntimeError("tournament ownership")
        up = getattr(self.client, "up", None)
        if up is None:
            raise LifecycleBackendUnavailable("wired backend cannot load a model")
        options: dict[str, object] = {"num_ctx": num_ctx}
        if num_batch is not None:
            options["num_batch"] = num_batch
        return up(tag, **options)  # type: ignore[operator]

    def unload(self, tag: str, *, force: bool = False) -> object:
        self._record("unload", tag, force)
        return self._down((tag,), force=force)

    def release_all(self, *, force: bool = False) -> object:
        self._record("release_all", force)
        return self._down(None, force=force)

    def _down(self, models: tuple[str, ...] | None, *, force: bool) -> object:
        if self.client is None:
            raise LifecycleBackendUnavailable("no inference runtime is wired for this host")
        if self.tournament_pids() and not force:
            raise RuntimeError("tournament ownership")
        down = getattr(self.client, "down", None)
        if down is None:
            raise LifecycleBackendUnavailable("wired backend cannot unload a model")
        return down(models=models)  # type: ignore[operator]


__all__ = [
    "LIFECYCLE_BACKEND_MISSING_CODE",
    "LIFECYCLE_PORT_METHODS",
    "OPERATOR_AUTHORIZATION_TOKEN",
    "RealCommandRunner",
    "RealExecutionRefused",
    "RecordingCommandRunner",
    "SERVICE_CAPABILITY",
    "SERVICE_EXECUTION_REFUSED_CODE",
    "SERVICE_MANAGER_NOT_CHECKED_CODE",
    "SERVICE_NEXT_ACTION",
    "CommandArgumentError",
    "CommandPlan",
    "CommandResult",
    "LinuxLifecyclePort",
    "LinuxServiceAdapter",
    "LifecycleBackendUnavailable",
    "Runner",
    "ServiceExecutionRefused",
    "check_unit",
    "parse_active",
    "real_runner_constructions",
]
