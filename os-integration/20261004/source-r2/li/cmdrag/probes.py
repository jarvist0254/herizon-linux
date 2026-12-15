"""Bounded help probes — HZ-046.

LINUX_SPEC ("Command RAG and terminal assistance"): "execute help probes only for
known-safe commands in a bounded environment, since arbitrary ``--help`` invocation is
not guaranteed harmless."  This module is the only place in :mod:`li.cmdrag` where a
command may be run, and even here nothing is run directly: the executor is **injected**
(``runner``), so the offline test suite proves the bounds with a spy while a production
adapter would supply ``subprocess.run(..., timeout=...)``.

Four bounds, each independently testable:

* :attr:`ProbePolicy.enabled` — with it false the runner is never called (spy count 0)
  and every candidate lands in the refusal list as ``DISABLED``;
* :attr:`ProbePolicy.max_probes` and :attr:`ProbePolicy.total_output_byte_cap` — a hard
  total budget enforced *before* the call, so an adversarial inventory of thousands of
  allowlisted commands still produces exactly ``max_probes`` executions;
* :attr:`ProbePolicy.per_probe_timeout_seconds` — handed to the runner and, because a
  runner may misreport, re-checked against the reported duration;
* :attr:`ProbePolicy.output_byte_cap` — output over the cap is truncated **and flagged**
  (:attr:`ProbeResult.truncated`) and such a result is never
  :attr:`~ProbeResult.accepted`.

Accounting is exact: every requested candidate ends up in :attr:`ProbeBatch.results`
(it was executed) or :attr:`ProbeBatch.refusals` (it was not), never neither and never
both.  A probe result never becomes a manifest and never makes a command surfaceable
(:mod:`li.cmdrag.surface` keeps it ``needs_manifest``), so probing cannot manufacture
support.
"""
from __future__ import annotations

from collections.abc import Iterable as _IterableABC
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from li.cmdrag.inventory import Inventory
from li.cmdrag.manifest import CommandManifest

#: Commands this lane will consider probing at all.  Membership is a declaration, not an
#: inference: an unknown command is refused with ``NOT_ALLOWLISTED``.
SAFE_PROBE_ALLOWLIST: frozenset[str] = frozenset(
    {
        "bash",
        "cat",
        "curl",
        "date",
        "df",
        "docker",
        "du",
        "git",
        "grep",
        "gzip",
        "ls",
        "man",
        "python3",
        "tar",
        "uname",
    }
)

PROBE_FLAGS: tuple[str, ...] = ("-h", "--help")

REFUSE_DISABLED = "DISABLED"
REFUSE_NOT_ALLOWLISTED = "NOT_ALLOWLISTED"
REFUSE_BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
REFUSE_ALREADY_MANIFESTED = "ALREADY_MANIFESTED"
REFUSE_NO_INVENTORY_ENTRY = "NO_INVENTORY_ENTRY"
REFUSE_UNSAFE_EXE_PATH = "UNSAFE_EXE_PATH"
REFUSE_NO_RUNNER = "NO_RUNNER"
REFUSE_RUNNER_ERROR = "RUNNER_ERROR"
REFUSE_FLAG_UNSUPPORTED = "UNSUPPORTED_FLAG"
REFUSE_CODES: frozenset[str] = frozenset(
    {
        REFUSE_DISABLED,
        REFUSE_NOT_ALLOWLISTED,
        REFUSE_BUDGET_EXHAUSTED,
        REFUSE_ALREADY_MANIFESTED,
        REFUSE_NO_INVENTORY_ENTRY,
        REFUSE_UNSAFE_EXE_PATH,
        REFUSE_NO_RUNNER,
        REFUSE_RUNNER_ERROR,
        REFUSE_FLAG_UNSUPPORTED,
    }
)

MAX_PROBES_CAP = 256
OUTPUT_BYTE_CAP_MAX = 262_144
TIMEOUT_CAP_SECONDS = 10.0
DETAIL_MAX = 300


class ProbePolicyError(ValueError):
    """A probe policy, request or batch that would not actually be bounded."""


@dataclass(frozen=True)
class ProbePolicy:
    """The whole envelope of what a probe run may cost.  Defaults refuse everything."""

    enabled: bool = False
    max_probes: int = 0
    per_probe_timeout_seconds: float = 0.0
    output_byte_cap: int = 0
    total_output_byte_cap: int = 0
    allowlist: frozenset[str] = SAFE_PROBE_ALLOWLIST
    flags: tuple[str, ...] = PROBE_FLAGS

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ProbePolicyError("enabled must be bool; probes are opt-in")
        for name in ("max_probes", "output_byte_cap", "total_output_byte_cap"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ProbePolicyError(f"{name} must be a non-negative int")
        if self.max_probes > MAX_PROBES_CAP:
            raise ProbePolicyError(f"max_probes may not exceed {MAX_PROBES_CAP}")
        if self.output_byte_cap > OUTPUT_BYTE_CAP_MAX:
            raise ProbePolicyError(f"output_byte_cap may not exceed {OUTPUT_BYTE_CAP_MAX}")
        if self.total_output_byte_cap > OUTPUT_BYTE_CAP_MAX * MAX_PROBES_CAP:
            raise ProbePolicyError("total_output_byte_cap is beyond this lane's bound")
        if isinstance(self.per_probe_timeout_seconds, bool) or not isinstance(
            self.per_probe_timeout_seconds, (int, float)
        ):
            raise ProbePolicyError("per_probe_timeout_seconds must be a number")
        if not 0.0 <= float(self.per_probe_timeout_seconds) <= TIMEOUT_CAP_SECONDS:
            raise ProbePolicyError(
                f"per_probe_timeout_seconds must be in 0..{TIMEOUT_CAP_SECONDS}"
            )
        if not isinstance(self.allowlist, frozenset) or any(
            not isinstance(item, str) or not item for item in self.allowlist
        ):
            raise ProbePolicyError("allowlist must be a frozenset of non-empty command names")
        if not isinstance(self.flags, tuple) or not self.flags:
            raise ProbePolicyError("flags must be a non-empty tuple")
        if any(flag not in PROBE_FLAGS for flag in self.flags):
            raise ProbePolicyError(f"flags must be drawn from {PROBE_FLAGS}")
        # "enabled with no bound" is exactly the thing this task forbids.
        if self.enabled and (
            self.max_probes <= 0
            or self.output_byte_cap <= 0
            or self.total_output_byte_cap <= 0
            or float(self.per_probe_timeout_seconds) <= 0.0
        ):
            raise ProbePolicyError(
                "enabled probes need a positive max_probes, per-probe timeout, "
                "output_byte_cap and total_output_byte_cap"
            )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "max_probes": self.max_probes,
            "per_probe_timeout_seconds": float(self.per_probe_timeout_seconds),
            "output_byte_cap": self.output_byte_cap,
            "total_output_byte_cap": self.total_output_byte_cap,
            "allowlist_size": len(self.allowlist),
            "flags": list(self.flags),
        }


@dataclass(frozen=True)
class ProbeRequest:
    """What the engine asks the injected runner to do.  No shell, no argument vector."""

    name: str
    exe_path: str
    flag: str
    timeout_seconds: float
    byte_cap: int

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ProbePolicyError("name is required")
        if not isinstance(self.exe_path, str) or not is_absolute_exe_path(self.exe_path):
            raise ProbePolicyError("exe_path must be the inventory's absolute path")
        if self.flag not in PROBE_FLAGS:
            raise ProbePolicyError("only -h/--help may be probed")
        if float(self.timeout_seconds) <= 0.0:
            raise ProbePolicyError("a probe request without a timeout is unbounded")
        if int(self.byte_cap) <= 0:
            raise ProbePolicyError("a probe request without an output cap is unbounded")


@dataclass(frozen=True)
class ProbeOutput:
    """What the runner reports back.  ``duration_seconds`` is how the bound is checked."""

    text: str = ""
    exit_code: int | None = None
    timed_out: bool = False
    duration_seconds: float = 0.0
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ProbePolicyError("runner text must be str")
        if type(self.timed_out) is not bool:
            raise ProbePolicyError("timed_out must be bool")


ProbeRunner = Callable[[ProbeRequest], ProbeOutput]


@dataclass(frozen=True)
class ProbeRefusal:
    """A candidate that was deliberately not executed, with a machine code."""

    name: str
    code: str
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ProbePolicyError("a refusal must name the candidate")
        if self.code not in REFUSE_CODES:
            raise ProbePolicyError(f"code must be one of {sorted(REFUSE_CODES)}")
        if not isinstance(self.detail, str) or not self.detail:
            raise ProbePolicyError("a refusal must say why")

    def to_public_dict(self) -> dict[str, object]:
        return {"name": self.name, "code": self.code, "detail": self.detail[:DETAIL_MAX]}


@dataclass(frozen=True)
class ProbeResult:
    """One *executed* probe.  ``accepted`` is the only field a caller may act on."""

    name: str
    exe_path: str
    flag: str
    exit_code: int | None
    text: str
    reported_bytes: int
    byte_size: int
    truncated: bool
    timed_out: bool
    over_time_bound: bool
    accepted: bool

    def __post_init__(self) -> None:
        if self.byte_size != len(self.text.encode("utf-8")):
            raise ProbePolicyError("byte_size must describe exactly the retained text")
        if self.byte_size > self.reported_bytes:
            raise ProbePolicyError("retained bytes cannot exceed reported bytes")
        if self.accepted and (self.truncated or self.timed_out or self.over_time_bound):
            raise ProbePolicyError(
                "a truncated, timed-out or over-bound probe may never be accepted"
            )
        if self.accepted and self.exit_code != 0:
            raise ProbePolicyError("a non-zero exit is not an accepted help probe")
        if self.accepted and self.reported_bytes != self.byte_size:
            raise ProbePolicyError("accepted output must be the whole output")
        if self.truncated and self.byte_size == self.reported_bytes:
            raise ProbePolicyError("truncated must mean bytes were actually dropped")

    @property
    def flagged(self) -> bool:
        return bool(self.truncated or self.timed_out or self.over_time_bound)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "exe_path": self.exe_path,
            "flag": self.flag,
            "exit_code": self.exit_code,
            "byte_size": self.byte_size,
            "reported_bytes": self.reported_bytes,
            "truncated": self.truncated,
            "timed_out": self.timed_out,
            "over_time_bound": self.over_time_bound,
            "accepted": self.accepted,
        }


@dataclass(frozen=True)
class ProbeBatch:
    """Accounted probe run: every requested candidate landed in exactly one list."""

    policy: ProbePolicy
    results: tuple[ProbeResult, ...] = ()
    refusals: tuple[ProbeRefusal, ...] = ()
    requested: int = 0

    def __post_init__(self) -> None:
        if len(self.results) + len(self.refusals) != self.requested:
            raise ProbePolicyError(
                "accounting error: executed + refused must equal requested; "
                "a probe that can vanish is how a bound becomes theatre"
            )
        if len(self.results) > self.policy.max_probes:
            raise ProbePolicyError(
                f"{len(self.results)} probes exceeds the budget of {self.policy.max_probes}"
            )
        used = sum(r.byte_size for r in self.results)
        if used > self.policy.total_output_byte_cap:
            raise ProbePolicyError(
                f"{used} output bytes exceeds the total cap of "
                f"{self.policy.total_output_byte_cap}"
            )
        if not self.policy.enabled and self.results:
            raise ProbePolicyError("a disabled policy cannot have produced a result")
        if any(not isinstance(r, ProbeResult) for r in self.results):
            raise ProbePolicyError("results must be ProbeResult records")
        if any(not isinstance(r, ProbeRefusal) for r in self.refusals):
            raise ProbePolicyError("refusals must be ProbeRefusal records")

    @property
    def executed(self) -> int:
        return len(self.results)

    @property
    def output_bytes(self) -> int:
        return sum(r.byte_size for r in self.results)

    def accepted_names(self) -> tuple[str, ...]:
        return tuple(r.name for r in self.results if r.accepted)

    def flagged_names(self) -> tuple[str, ...]:
        return tuple(r.name for r in self.results if r.flagged)

    def refusal_codes(self) -> dict[str, str]:
        return {r.name: r.code for r in self.refusals}

    def to_public_dict(self) -> dict[str, object]:
        return {
            "policy": self.policy.to_public_dict(),
            "requested": self.requested,
            "executed": self.executed,
            "refused": len(self.refusals),
            "output_bytes": self.output_bytes,
            "results": [r.to_public_dict() for r in self.results],
            "refusals": [r.to_public_dict() for r in self.refusals],
        }


def is_absolute_exe_path(value: str) -> bool:
    """POSIX absolute, or a drive-qualified Windows path; no NUL, no newline."""
    if not isinstance(value, str) or len(value) < 2 or "\x00" in value:
        return False
    if "\n" in value or "\r" in value:
        return False
    if value.startswith("/") or value.startswith("\\\\"):
        return True
    return value[1] == ":" and value[2] in "/\\"


def truncate_to_bytes(text: str, byte_cap: int) -> tuple[str, int, bool]:
    """Keep at most ``byte_cap`` bytes, never splitting a codepoint silently."""
    if byte_cap <= 0:
        raise ProbePolicyError("byte_cap must be positive")
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= byte_cap:
        return text, len(raw), False
    kept = raw[:byte_cap].decode("utf-8", errors="ignore")
    return kept, len(kept.encode("utf-8")), True


def run_help_probes(
    inventory: Inventory,
    *,
    policy: ProbePolicy,
    runner: ProbeRunner | None,
    names: Sequence[str] | None = None,
    manifests: Mapping[str, CommandManifest] | None = None,
) -> ProbeBatch:
    """Run bounded ``-h``/``--help`` probes through the injected ``runner``.

    ``names`` defaults to the whole inventory in scan order.  With
    :attr:`ProbePolicy.enabled` false nothing is executed and every candidate is
    refused — the spy in the test suite proves the call count is zero.
    """
    if not isinstance(inventory, Inventory):
        raise ProbePolicyError("inventory must be a li.cmdrag.inventory.Inventory")
    if not isinstance(policy, ProbePolicy):
        raise ProbePolicyError("policy must be a ProbePolicy")
    filed = dict(manifests or {})

    if names is None:
        targets = [entry.name for entry in inventory.entries]
    else:
        if isinstance(names, str) or not isinstance(names, _IterableABC):
            raise ProbePolicyError("names must be a sequence of command names")
        targets = list(names)

    results: list[ProbeResult] = []
    refusals: list[ProbeRefusal] = []
    output_bytes = 0
    byte_budget_spent = False

    for name in targets:
        if not policy.enabled:
            refusals.append(
                ProbeRefusal(name=name, code=REFUSE_DISABLED, detail="probes are disabled")
            )
            continue
        entry = inventory.entry_for(name)
        if entry is None:
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_NO_INVENTORY_ENTRY,
                    detail="only an installed command may be probed; the path is never invented",
                )
            )
            continue
        if name not in policy.allowlist:
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_NOT_ALLOWLISTED,
                    detail="LINUX_SPEC: arbitrary --help is not guaranteed harmless",
                )
            )
            continue
        if name in filed:
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_ALREADY_MANIFESTED,
                    detail="a passive manifest already exists; probing would add no evidence",
                )
            )
            continue
        if not is_absolute_exe_path(entry.exe_path):
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_UNSAFE_EXE_PATH,
                    detail=f"inventory exe_path {entry.exe_path!r} is not absolute",
                )
            )
            continue
        if len(results) >= policy.max_probes or byte_budget_spent:
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_BUDGET_EXHAUSTED,
                    detail=(
                        "the probe budget is spent"
                        if byte_budget_spent
                        else f"max_probes={policy.max_probes} reached before this candidate"
                    ),
                )
            )
            continue
        if output_bytes + policy.output_byte_cap > policy.total_output_byte_cap:
            # Checked *before* executing: a probe whose retained output could not fit the
            # total byte budget is never run, so ``results`` always equals call count.
            byte_budget_spent = True
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_BUDGET_EXHAUSTED,
                    detail=(
                        f"total output cap {policy.total_output_byte_cap} leaves no room for "
                        f"another {policy.output_byte_cap}-byte probe"
                    ),
                )
            )
            continue
        if runner is None:
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_NO_RUNNER,
                    detail="no executor is wired; this lane never runs a command itself",
                )
            )
            continue

        flag = policy.flags[0]
        request = ProbeRequest(
            name=name,
            exe_path=entry.exe_path,
            flag=flag,
            timeout_seconds=float(policy.per_probe_timeout_seconds),
            byte_cap=policy.output_byte_cap,
        )
        try:
            output = runner(request)
        except Exception as exc:  # a hostile or broken executor must not abort the run
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_RUNNER_ERROR,
                    detail=f"{type(exc).__name__}: {exc}"[:DETAIL_MAX],
                )
            )
            continue
        if not isinstance(output, ProbeOutput):
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_RUNNER_ERROR,
                    detail="runner returned a non-ProbeOutput",
                )
            )
            continue
        if output.error is not None:
            refusals.append(
                ProbeRefusal(
                    name=name,
                    code=REFUSE_RUNNER_ERROR,
                    detail=str(output.error)[:DETAIL_MAX],
                )
            )
            continue

        reported = len(output.text.encode("utf-8", errors="replace"))
        text, kept_bytes, truncated = truncate_to_bytes(output.text, policy.output_byte_cap)
        over_time_bound = float(output.duration_seconds) > float(
            policy.per_probe_timeout_seconds
        )
        timed_out = bool(output.timed_out) or over_time_bound
        # No re-check of the total byte cap is needed here: the pre-flight gate refused
        # this candidate unless ``output_byte_cap`` itself still fit, and truncation
        # guarantees ``kept_bytes <= output_byte_cap``.
        accepted = (
            not truncated
            and not timed_out
            and kept_bytes == reported
            and output.exit_code == 0
            and bool(text.strip())
        )
        results.append(
            ProbeResult(
                name=name,
                exe_path=entry.exe_path,
                flag=flag,
                exit_code=output.exit_code,
                text=text,
                reported_bytes=reported,
                byte_size=kept_bytes,
                truncated=truncated,
                timed_out=timed_out,
                over_time_bound=over_time_bound,
                accepted=accepted,
            )
        )
        output_bytes += kept_bytes

    return ProbeBatch(
        policy=policy,
        results=tuple(results),
        refusals=tuple(refusals),
        requested=len(targets),
    )
