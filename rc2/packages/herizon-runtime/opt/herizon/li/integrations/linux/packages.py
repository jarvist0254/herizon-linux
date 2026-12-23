"""Linux package adapter behind an injected runner -- plans only, never commits.

``docs/portfolio/LINUX_SPEC.md`` ("Image composition") requires "Do not enable
multiple conflicting package/update systems by default", and its product definition
is blunt that package/service acceptance is an open gate
("Portable core and Linux-native adapters | **PARTIAL**").  This module therefore
ports the *shape* of a package manager -- identity, argv, effect class, privilege,
reversibility and postcondition -- and refuses to commit any of it:

* a read-only query is dispatched through the injected
  :class:`~li.integrations.linux.services.RecordingCommandRunner`, so the suite can
  show the exact argv it *would* have run;
* an install/remove plan is refused by :meth:`LinuxPackageManagerAdapter.execute` with
  ``PACKAGE_EXECUTION_REFUSED`` before the runner is touched, so no package manager is
  ever executed on this path;
* a :class:`~li.integrations.linux.services.RealCommandRunner` is rejected at
  construction, so this object cannot even hold the machinery;
* the package name is validated as one token and every argv element is checked for
  shell metacharacters, mirroring ``li/hz/plan.py``'s rule that a target may not name
  a shell.

This is also the boundary the operator's own environment already proved: a global
``pip.ini`` on this workstation forces ``--target``/``--user`` and breaks installs, so
"just install it" is not a safe assumption anywhere in this lane.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import EffectClass, PrivilegeClass, Reversibility
from li.integrations.linux.devices import FACET_PACKAGE, facet_fault
from li.integrations.linux.platform import SystemView
from li.integrations.linux.services import (
    CommandArgumentError,
    CommandPlan,
    CommandResult,
    RealCommandRunner,
    RecordingCommandRunner,
)

PACKAGE_CAPABILITY = "linux.package"
PACKAGE_EXECUTION_REFUSED_CODE = "PACKAGE_EXECUTION_REFUSED"
PACKAGE_MANAGER_NOT_IDENTIFIED_CODE = "PACKAGE_MANAGER_NOT_IDENTIFIED"
PACKAGE_NEXT_ACTION = "package.request_privileged_authority"
OS_RELEASE_PATH = "/etc/os-release"

_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+,@-]{0,127}$")
_READ_ONLY_VERBS: frozenset[str] = frozenset(
    {"show", "info", "search", "list", "query", "policy", "depends", "rdepends", "provides"}
)
_MUTATING_VERBS: frozenset[str] = frozenset(
    {"install", "remove", "purge", "upgrade", "update", "autoremove", "reinstall", "-Syu", "-Rs", "-U"}
)

#: manager id -> (binary, read-only argv template, install template, remove template).
#: Templates take the package as a final list element only; nothing is interpolated
#: into a string.
PACKAGE_MANAGERS: Mapping[str, Mapping[str, object]] = {
    "apt": {
        "binary": "apt-get",
        "query": ("apt-cache", "show"),
        "install": ("apt-get", "install"),
        "remove": ("apt-get", "remove"),
        "family": "debian",
    },
    "dnf": {
        "binary": "dnf",
        "query": ("dnf", "list"),
        "install": ("dnf", "install"),
        "remove": ("dnf", "remove"),
        "family": "fedora",
    },
    "pacman": {
        "binary": "pacman",
        "query": ("pacman", "-Qi"),
        "install": ("pacman", "-S"),
        "remove": ("pacman", "-R"),
        "family": "arch",
    },
    "zypper": {
        "binary": "zypper",
        "query": ("zypper", "info"),
        "install": ("zypper", "install"),
        "remove": ("zypper", "remove"),
        "family": "suse",
    },
}
#: ``/etc/os-release`` ID / ID_LIKE values mapped to a single package authority.
_OS_RELEASE_TO_MANAGER: Mapping[str, str] = {
    "debian": "apt",
    "ubuntu": "apt",
    "linuxmint": "apt",
    "pop": "apt",
    "elementary": "apt",
    "fedora": "dnf",
    "rhel": "dnf",
    "centos": "dnf",
    "rocky": "dnf",
    "alma": "dnf",
    "amzn": "dnf",
    "arch": "pacman",
    "manjaro": "pacman",
    "endeavouros": "pacman",
    "opensuse-leap": "zypper",
    "opensuse-tumbleweed": "zypper",
    "sled": "zypper",
    "sles": "zypper",
}


class PackageAuthorityUnknown(CommandArgumentError):
    """No single package authority was identified; carries the structured refusal."""

    def __init__(self, fault: CapabilityFault) -> None:
        super().__init__(fault.reason)
        self.fault = fault


def check_package_name(name: str) -> str:
    if not isinstance(name, str) or not _PACKAGE_RE.match(name):
        raise CommandArgumentError("package name is not a safe single token")
    return name


def parse_os_release(text: str | None) -> dict[str, str]:
    """Parse ``/etc/os-release`` shell-ish assignments; quotes and comments removed."""
    values: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def detect_package_manager(system: SystemView | None) -> str:
    """One package authority from ``/etc/os-release``, or ``"unknown"``.

    Never probed by running a package manager: asking ``apt`` what it is would already
    be executing it.
    """
    if system is None:
        return "unknown"
    values = parse_os_release(system.read_text(OS_RELEASE_PATH))
    if not values:
        return "unknown"
    candidates = [values.get("ID", "")] + values.get("ID_LIKE", "").split()
    for candidate in candidates:
        manager = _OS_RELEASE_TO_MANAGER.get(candidate.strip().lower())
        if manager is not None:
            return manager
    return "unknown"


def parse_install_state(stdout: str) -> str:
    """A recorded query result to ``installed`` / ``not_installed`` / ``unknown``."""
    text = (stdout or "").strip().lower()
    if not text:
        return "unknown"
    if "install ok installed" in text or "is already the newest version" in text:
        return "installed"
    if "not installed" in text or "no such package" in text or "unable to locate" in text:
        return "not_installed"
    if "error" in text or "unknown package" in text:
        return "unknown"
    if "version:" in text or "version " in text:
        return "installed"
    return "unknown"


def parse_version(stdout: str) -> str:
    """Best-effort version extraction from a recorded query; ``""`` when absent."""
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        lowered = line.lower()
        if lowered.startswith("version:") or lowered.startswith("version "):
            return line.split(":", 1)[-1].strip() if ":" in line else line.split(None, 1)[-1].strip()
        if "  " in line and re.search(r"\d", line):
            parts = line.split()
            for part in parts[1:]:
                if re.match(r"^\d[0-9A-Za-z.:+~_-]*$", part):
                    return part
            break
    return ""


@dataclass(frozen=True)
class LinuxPackageManagerAdapter:
    """Injected package adapter.  See the module docstring for the refusal rules."""

    runner: RecordingCommandRunner | None = None
    system: SystemView | None = None
    manager: str | None = None
    capability: str = PACKAGE_CAPABILITY

    def __post_init__(self) -> None:
        if isinstance(self.runner, RealCommandRunner):
            raise PermissionError("a package adapter may not hold a real command runner")
        if self.runner is not None and not isinstance(self.runner, RecordingCommandRunner):
            raise TypeError("runner must be a RecordingCommandRunner")
        if self.manager is not None and self.manager not in PACKAGE_MANAGERS:
            raise ValueError(f"manager must be one of {sorted(PACKAGE_MANAGERS)}")

    @property
    def command_runner(self) -> RecordingCommandRunner:
        if self.runner is None:
            object.__setattr__(self, "runner", RecordingCommandRunner())
        return self.runner  # type: ignore[return-value]

    @property
    def manager_id(self) -> str:
        return self.manager if self.manager in PACKAGE_MANAGERS else detect_package_manager(self.system)

    def profile(self) -> Mapping[str, object] | None:
        manager = self.manager_id
        if manager not in PACKAGE_MANAGERS:
            return None
        return PACKAGE_MANAGERS[manager]

    # -- argv / plans -------------------------------------------------------- #

    def _template(self, kind: str, package: str) -> tuple[str, ...]:
        profile = self.profile()
        if profile is None:
            raise PackageAuthorityUnknown(self.unknown_fault())
        template = tuple(str(item) for item in profile[kind])
        if package:
            return template + (check_package_name(package),)
        return template

    def unknown_fault(self) -> CapabilityFault:
        return facet_fault(
            FACET_PACKAGE,
            AvailabilityState.NOT_CHECKED,
            capability=self.capability,
            code=PACKAGE_MANAGER_NOT_IDENTIFIED_CODE,
            reason="no single package authority was identified from /etc/os-release",
            next_action="package.declare_authority",
            message="This system's package manager has not been identified, so nothing was looked up.",
            evidence_refs=("file" + OS_RELEASE_PATH,),
        )

    def query_plan(self, package: str) -> CommandPlan:
        return self._plan("query", package, read_only=True)

    def install_plan(self, package: str) -> CommandPlan:
        return self._plan("install", package, read_only=False)

    def remove_plan(self, package: str) -> CommandPlan:
        return self._plan("remove", package, read_only=False)

    def _plan(self, kind: str, package: str, *, read_only: bool) -> CommandPlan:
        argv = self._template(kind, package)
        verb = argv[1] if len(argv) > 1 else argv[0]
        if read_only and verb not in _READ_ONLY_VERBS and argv[0] not in ("apt-cache", "pacman"):
            raise CommandArgumentError("query verb is not read-only")
        if not read_only and verb in _READ_ONLY_VERBS:
            raise CommandArgumentError("a mutating plan may not use a read-only verb")
        return CommandPlan(
            argv=argv,
            capability=self.capability,
            effect=EffectClass.READ if read_only else EffectClass.PROCESS,
            privilege=PrivilegeClass.USER if read_only else PrivilegeClass.ELEVATED,
            reversibility=Reversibility.REVERSIBLE if read_only else Reversibility.COMPENSABLE,
            postcondition=(
                f"package {package} metadata is observed"
                if read_only
                else f"package {package} state change is observed by a re-query"
            ),
            read_only=read_only,
        )

    # -- the only dispatching operation -------------------------------------- #

    def query(self, package: str) -> CommandResult:
        plan = self.query_plan(package)
        return self.command_runner(plan.argv)

    def state(self, package: str) -> dict[str, object]:
        result = self.query(package)
        return {
            "package": check_package_name(package),
            "manager": self.manager_id,
            "state": parse_install_state(result.stdout),
            "version": parse_version(result.stdout),
            "argv": list(result.argv),
            "source": result.source,
        }

    # -- commits are refused, always ----------------------------------------- #

    def refusal(self, plan: CommandPlan) -> CapabilityFault:
        verb = plan.argv[1] if len(plan.argv) > 1 else plan.argv[0]
        return facet_fault(
            FACET_PACKAGE,
            AvailabilityState.UNAVAILABLE,
            capability=self.capability,
            code=PACKAGE_EXECUTION_REFUSED_CODE,
            reason=(
                f"{self.manager_id} {verb} would change installed software; this lane "
                "never executes a package manager"
            ),
            next_action=PACKAGE_NEXT_ACTION,
            message=(
                "Installing or removing software was not done. The plan is ready for "
                "an authorized operator."
            ),
            evidence_refs=tuple("argv/" + part for part in plan.argv[:2]),
        )

    def execute(self, plan: CommandPlan) -> CommandResult | CapabilityFault:
        if not isinstance(plan, CommandPlan):
            raise TypeError("execute() takes a CommandPlan")
        if not plan.read_only:
            return self.refusal(plan)
        if self.manager_id not in PACKAGE_MANAGERS:
            return self.unknown_fault()
        return self.command_runner(plan.argv)


__all__ = [
    "OS_RELEASE_PATH",
    "PACKAGE_CAPABILITY",
    "PACKAGE_EXECUTION_REFUSED_CODE",
    "PACKAGE_MANAGER_NOT_IDENTIFIED_CODE",
    "PACKAGE_MANAGERS",
    "LinuxPackageManagerAdapter",
    "check_package_name",
    "detect_package_manager",
    "parse_install_state",
    "parse_os_release",
    "parse_version",
]
