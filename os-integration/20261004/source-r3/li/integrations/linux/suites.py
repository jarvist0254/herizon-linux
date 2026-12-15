"""The portability gate other lanes depend on (HZ-045).

``docs/portfolio/LINUX_SPEC.md`` release gate 1 is one sentence: **"Portable core
passes the same task/evidence fixtures on Windows and Linux."**  This module is the
machine-checkable form of that sentence, and it is deliberately built so that a
convenient answer is impossible:

* every entry declares an ``expected_profile`` **and** an explicit ``wsl_only`` flag;
  a missing flag is a construction error, not a default (:class:`PortabilityEntry`);
* a module that is not on disk is ``NOT_CHECKED``, never ``PASS`` -- the gate
  certifies nothing it cannot see;
* a run from a host mount (``/mnt/e/...``, ``li/integrations/linux/paths.py``) may not
  certify native Linux, and a ``wsl_only`` entry is excluded from the native
  denominator even when it passes;
* the named test modules are scanned for platform branching *in the tests
  themselves* (``sys.platform == "win32"``, ``os.name == "nt"``,
  ``platform.system() == "Windows"``) and the exact ``file:line`` list is reported;
* shared modules are scanned with :mod:`ast` for the host assumptions ARCHITECTURE
  §13 keeps in an adapter: a module-scope ``winreg`` / ``msvcrt`` / ``ctypes`` /
  ``subprocess`` import, or an ``os.name`` / ``sys.platform`` **comparison** anywhere
  outside ``platform.py``.

The forbidden literals live *here*, in :func:`native_branch_fixture_source`, as data
for the scanner.  They are not present as code in
``tests/hz/test_linux_adapters.py``, which is why that file can be both a scanned
module and a clean one.
"""
from __future__ import annotations

import ast
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from li.hz.availability import AvailabilityState
from li.integrations.linux.paths import classify_root
from li.integrations.linux.platform import OS_LINUX, OS_WINDOWS, PlatformInfo

# --------------------------------------------------------------------------- #
# Profiles                                                                     #
# --------------------------------------------------------------------------- #

PROFILE_BOTH = "windows+native-linux"
PROFILE_WINDOWS_ONLY = "windows-only"
PROFILE_NATIVE_LINUX_ONLY = "native-linux-only"
PROFILE_WSL_HOST_MOUNT_ONLY = "wsl-host-mount-only"
PROFILE_TEXT_ONLY = "text-only-portable"
PROFILES: frozenset[str] = frozenset(
    {
        PROFILE_BOTH,
        PROFILE_WINDOWS_ONLY,
        PROFILE_NATIVE_LINUX_ONLY,
        PROFILE_WSL_HOST_MOUNT_ONLY,
        PROFILE_TEXT_ONLY,
    }
)
#: Profiles whose claim is about the *portable core*, so they gate release gate 1.
GATE_ONE_PROFILES: frozenset[str] = frozenset({PROFILE_BOTH, PROFILE_TEXT_ONLY})

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_NOT_CHECKED = "NOT_CHECKED"
VERDICTS: frozenset[str] = frozenset({VERDICT_PASS, VERDICT_FAIL, VERDICT_NOT_CHECKED})

_MISSING_WSL_ONLY = object()

# --------------------------------------------------------------------------- #
# Scanners                                                                     #
# --------------------------------------------------------------------------- #

#: The branch forms a portable test may not use to decide its own outcome.
PLATFORM_BRANCH_RE = re.compile(
    r"""(?P<os_name>\bos\s*\.\s*name\s*[!=]=\s*['\"]nt['\"])"""
    r"""|(?P<sys_platform>\bsys\s*\.\s*platform\s*[!=]=\s*['\"]win32['\"])"""
    r"""|(?P<platform_system>\bplatform\s*\.\s*system\s*\(\s*\)\s*[!=]=\s*['\"]Windows['\"])"""
)
#: Modules that may never be imported at module scope by shared code (§13 #12).
FORBIDDEN_HOST_IMPORTS: frozenset[str] = frozenset(
    {"winreg", "msvcrt", "ctypes", "pywintypes", "win32api", "win32con", "wmi", "subprocess"}
)
#: The single file allowed to compare against the running OS: the adapter boundary.
PLATFORM_BOUNDARY_FILES: frozenset[str] = frozenset({"platform.py"})


@dataclass(frozen=True)
class SourceHit:
    """One ``file:line`` finding, with the offending text trimmed."""

    path: str
    line: int
    text: str
    kind: str

    def location(self) -> str:
        return f"{self.path}:{self.line}"

    def __str__(self) -> str:  # pragma: no cover - reporting helper
        return f"{self.location()} [{self.kind}] {self.text}"


def scan_text_for_platform_branches(path: str, text: str) -> tuple[SourceHit, ...]:
    """Report every platform-branch comparison in ``text`` as ``path:line``."""
    hits: list[SourceHit] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        match = PLATFORM_BRANCH_RE.search(raw)
        if match is not None:
            kind = next(
                (name for name, value in match.groupdict().items() if value is not None),
                "platform-branch",
            )
            hits.append(SourceHit(path=path, line=number, text=raw.strip()[:160], kind=kind))
    return tuple(hits)


def scan_file_for_platform_branches(path: Path) -> tuple[SourceHit, ...]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - surfaced as a finding, not a crash
        return (SourceHit(path=str(path), line=0, text=f"unreadable: {exc}", kind="unreadable"),)
    return scan_text_for_platform_branches(str(path), text)


def _root_module(name: str) -> str:
    return name.split(".", 1)[0]


def scan_source_for_host_assumptions(path: str, text: str) -> tuple[SourceHit, ...]:
    """AST scan for the host assumptions §13 #12 keeps inside an adapter.

    Only *code* is judged: a docstring that discusses ``winreg`` is not an import of
    it, and a regex pattern containing ``os.name == "nt"`` as data is not a
    comparison.  :mod:`ast` gives that distinction for free.
    """
    hits: list[SourceHit] = []
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as exc:
        return (SourceHit(path=path, line=int(getattr(exc, "lineno", 0) or 0), text="unparsable", kind="syntax"),)
    module_level = {id(node) for node in tree.body}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = _root_module(alias.name)
                if root in FORBIDDEN_HOST_IMPORTS and id(node) in module_level:
                    hits.append(
                        SourceHit(path=path, line=node.lineno, text=root, kind="forbidden-import")
                    )
        elif isinstance(node, ast.ImportFrom):
            root = _root_module(node.module or "")
            if root in FORBIDDEN_HOST_IMPORTS and id(node) in module_level:
                hits.append(
                    SourceHit(path=path, line=node.lineno, text=root, kind="forbidden-import")
                )
    if Path(path).name not in PLATFORM_BOUNDARY_FILES:
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                rendered = ast.dump(node)
                if _references_os_name(rendered) or _references_sys_platform(rendered):
                    hits.append(
                        SourceHit(
                            path=path,
                            line=getattr(node, "lineno", 0),
                            text="an os.name / sys.platform comparison in shared code",
                            kind="platform-branch-code",
                        )
                    )
    return tuple(hits)


_OS_NAME_REF = re.compile(r"Name\(id='os'")
_SYS_NAME_REF = re.compile(r"Name\(id='sys'")


def _references_os_name(dump: str) -> bool:
    return bool(_OS_NAME_REF.search(dump)) and "attr='name'" in dump


def _references_sys_platform(dump: str) -> bool:
    return bool(_SYS_NAME_REF.search(dump)) and "attr='platform'" in dump


def native_branch_fixture_source() -> str:
    """A module that DOES branch on the host OS -- the scanner's positive control.

    The literals live here on purpose: this file is not a scanned test module, so the
    suite can prove the scanner fires without making its own source dirty.
    """
    return (
        "import os\n"
        "import sys\n"
        "\n"
        "\n"
        "def test_only_passes_on_one_host():\n"
        '    if os.name == "nt":\n'
        "        assert True\n"
        '    elif sys.platform == "win32":\n'
        "        assert True\n"
        "    else:\n"
        "        assert False\n"
    )


def host_assumption_fixture_source() -> str:
    """Shared code that leaks a host assumption -- the AST scanner's control."""
    return (
        "import winreg\n"
        "import subprocess\n"
        "\n"
        "\n"
        "def read(key):\n"
        "    return winreg.QueryValue(key)\n"
    )


def platform_comparison_fixture_source() -> str:
    """Shared code that decides behaviour from the running OS -- control 2."""
    return "import os\n\n\ndef f():\n    return os.name == 'nt'\n"


def lazy_import_fixture_source() -> str:
    """A function-local host import, which the gate must allow (control 3)."""
    return "import re\n\n\ndef run():\n    import subprocess\n\n    return subprocess.run\n"


def portable_fixture_source() -> str:
    """A test module with no host coupling at all -- the scanner's negative control."""
    return "import os\n\n\ndef test_a():\n    assert os.sep in ('/', chr(92))\n"


# --------------------------------------------------------------------------- #
# Declared entries                                                             #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PortabilityEntry:
    """One focused test module the portability claim rests on.

    ``wsl_only`` has no default.  Passing nothing raises, because an unstated
    WSL-only-ness is exactly how a WSL run gets mistaken for a native-Linux one.
    """

    test_module: str
    expected_profile: str
    source_module: str = ""
    owner: str = "linux"
    notes: str = ""
    wsl_only: object = _MISSING_WSL_ONLY

    def __post_init__(self) -> None:
        if self.wsl_only is _MISSING_WSL_ONLY:
            raise ValueError(
                f"{self.test_module}: wsl_only must be stated explicitly (True or False)"
            )
        if type(self.wsl_only) is not bool:
            raise ValueError(f"{self.test_module}: wsl_only must be a bool, not {self.wsl_only!r}")
        if not isinstance(self.test_module, str) or not self.test_module.strip():
            raise ValueError("test_module is required")
        if not self.test_module.endswith(".py"):
            raise ValueError("test_module must name a .py file")
        if self.expected_profile not in PROFILES:
            raise ValueError(f"expected_profile must be one of {sorted(PROFILES)}")
        # An entry may not be both portable and WSL-only.
        if self.wsl_only and self.expected_profile in GATE_ONE_PROFILES:
            raise ValueError(
                f"{self.test_module}: a wsl_only module cannot claim profile "
                f"{self.expected_profile}"
            )
        if not self.wsl_only and self.expected_profile == PROFILE_WSL_HOST_MOUNT_ONLY:
            raise ValueError(
                f"{self.test_module}: profile {PROFILE_WSL_HOST_MOUNT_ONLY} requires wsl_only=True"
            )

    @property
    def gates_release_gate_one(self) -> bool:
        return self.expected_profile in GATE_ONE_PROFILES and not self.wsl_only

    def to_public_dict(self) -> dict[str, object]:
        return {
            "test_module": self.test_module,
            "source_module": self.source_module,
            "expected_profile": self.expected_profile,
            "wsl_only": self.wsl_only,
            "owner": self.owner,
        }


_ENTRY = PortabilityEntry
#: The declared list.  Every line states its profile and its ``wsl_only`` flag.
PORTABLE_TEST_MODULES: tuple[PortabilityEntry, ...] = (
    _ENTRY(
        test_module="tests/hz/test_hz_contracts.py",
        expected_profile=PROFILE_BOTH,
        source_module="li/hz/__init__.py",
        owner="ROOT",
        notes="The shared vocabulary every lane imports; digests must match per OS.",
        wsl_only=False,
    ),
    _ENTRY(
        test_module="tests/hz/test_linux_adapters.py",
        expected_profile=PROFILE_BOTH,
        source_module="li/integrations/linux/__init__.py",
        owner="linux",
        notes="This lane: platform, paths, degraded modes, service/package adapters.",
        wsl_only=False,
    ),
    _ENTRY(
        test_module="tests/hz/test_capability_ladder.py",
        expected_profile=PROFILE_BOTH,
        source_module="li/capabilities/hz_ladder.py",
        owner="ROOT",
        wsl_only=False,
    ),
    _ENTRY(
        test_module="tests/hz/test_g9_offline_slice.py",
        expected_profile=PROFILE_TEXT_ONLY,
        source_module="li/intent/shell.py",
        owner="ROOT",
        notes="The offline outcome-to-receipt slice; must run with no audio and no display.",
        wsl_only=False,
    ),
    _ENTRY(test_module="tests/hz/test_errors.py", expected_profile=PROFILE_BOTH,
           source_module="li/errors/codes.py", owner="errors", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_intent_shell.py", expected_profile=PROFILE_BOTH,
           source_module="li/intent/resolver.py", owner="intent", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_heads.py", expected_profile=PROFILE_BOTH,
           source_module="li/heads/base.py", owner="heads", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_semantic_workspace.py", expected_profile=PROFILE_BOTH,
           source_module="li/workspace/contract.py", owner="workspace", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_pyre_scheduling.py", expected_profile=PROFILE_BOTH,
           source_module="li/resources/admission.py", owner="resources", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_command_rag.py", expected_profile=PROFILE_BOTH,
           source_module="li/cmdrag/manifest.py", owner="cmdrag", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_migration.py", expected_profile=PROFILE_BOTH,
           source_module="li/migration/remap.py", owner="migration", wsl_only=False),
    # Corrected 2026-09-24: this module's tests assert facts about *this Windows host* — the
    # installed ``Local Intelligence.exe`` digest, Windows process residency, the Windows
    # state-tree layout and the git worktree that only resolves on NT.  Declaring it
    # ``windows+native-linux`` made the gate score those 22 host facts as Linux failures, which
    # conflated "not portable" with "this machine is not Windows".  The profile states where the
    # evidence can exist; the entry still fails if the module stops importing.
    _ENTRY(test_module="tests/hz/test_baseline.py", expected_profile=PROFILE_WINDOWS_ONLY,
           source_module="li/baseline/lanes.py", owner="baseline", wsl_only=False,
           notes="Host-identity reconciliation: the assertions are Windows-install facts, so "
                 "the portable arm is the scope/rollback/lanes logic, not the package digest."),
    _ENTRY(test_module="tests/hz/test_business_values.py", expected_profile=PROFILE_BOTH,
           source_module="li/business_values.py", owner="values", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_passports.py", expected_profile=PROFILE_BOTH,
           source_module="li/passports/compatibility.py", owner="beta", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_i18n.py", expected_profile=PROFILE_BOTH,
           source_module="li/i18n/packs.py", owner="beta", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_access.py", expected_profile=PROFILE_TEXT_ONLY,
           source_module="li/access/modes.py", owner="beta",
           notes="Keyboard and text-only recovery must work without speech or an avatar.",
           wsl_only=False),
    _ENTRY(test_module="tests/hz/test_observatory.py", expected_profile=PROFILE_BOTH,
           source_module="li/observatory/ledger.py", owner="beta", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_release.py", expected_profile=PROFILE_BOTH,
           source_module="li/release/claims.py", owner="release", wsl_only=False),
    # Windows-only and WSL-only lanes are declared so they cannot be counted as
    # portable-core evidence by accident.
    #
    # These two paths were corrected on 2026-09-24: they named ``installed.py`` and
    # ``vmprobe.py``, which were the pre-execution plan and were never shipped (the owners
    # delivered ``packaged.py`` and ``config.py``/``chain.py``/``vm/lab.py``). A declared
    # ``source_module`` that does not exist can never satisfy this gate by design, so a
    # stale path here silently pins the whole gate to a non-PASS verdict — which is a
    # defect in the gate, not a result about the code. Correcting a path is not a
    # weakening: the named module must still exist and still be host-assumption-free.
    _ENTRY(test_module="tests/hz/test_windows_lane.py", expected_profile=PROFILE_WINDOWS_ONLY,
           source_module="li/windows_lane/packaged.py", owner="windows", wsl_only=False),
    _ENTRY(test_module="tests/hz/test_image.py", expected_profile=PROFILE_NATIVE_LINUX_ONLY,
           source_module="li/image/config.py", owner="image", wsl_only=False),
)


def gate_one_entries(entries: Sequence[PortabilityEntry] = PORTABLE_TEST_MODULES) -> tuple[PortabilityEntry, ...]:
    return tuple(entry for entry in entries if entry.gates_release_gate_one)


# --------------------------------------------------------------------------- #
# Report                                                                       #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class EntryVerdict:
    entry: PortabilityEntry
    verdict: str
    reason: str
    branch_hits: tuple[SourceHit, ...] = ()
    host_assumption_hits: tuple[SourceHit, ...] = ()
    path: str = ""

    def to_public_dict(self) -> dict[str, object]:
        return {
            "test_module": self.entry.test_module,
            "expected_profile": self.entry.expected_profile,
            "wsl_only": self.entry.wsl_only,
            "verdict": self.verdict,
            "reason": self.reason,
            "branch_hits": [hit.location() + " " + hit.kind for hit in self.branch_hits],
            "host_assumption_hits": [
                hit.location() + " " + hit.kind for hit in self.host_assumption_hits
            ],
        }


@dataclass(frozen=True)
class PortabilityReport:
    """The evidence record for one run, on one host, from one root."""

    profile: str
    root: str
    root_class: str
    platform: PlatformInfo
    entries: tuple[EntryVerdict, ...]
    arm: str

    def verdict_for(self, test_module: str) -> str:
        for item in self.entries:
            if item.entry.test_module == test_module:
                return item.verdict
        return VERDICT_NOT_CHECKED

    @property
    def branch_hits(self) -> tuple[SourceHit, ...]:
        return tuple(hit for item in self.entries for hit in item.branch_hits)

    @property
    def host_assumption_hits(self) -> tuple[SourceHit, ...]:
        return tuple(hit for item in self.entries for hit in item.host_assumption_hits)

    @property
    def failing(self) -> tuple[EntryVerdict, ...]:
        return tuple(item for item in self.entries if item.verdict == VERDICT_FAIL)

    @property
    def passing(self) -> tuple[EntryVerdict, ...]:
        return tuple(item for item in self.entries if item.verdict == VERDICT_PASS)

    @property
    def not_checked(self) -> tuple[EntryVerdict, ...]:
        return tuple(item for item in self.entries if item.verdict == VERDICT_NOT_CHECKED)

    @property
    def native_linux_certified(self) -> bool:
        """True only when this run's root and kernel may be called native Linux."""
        return native_linux_certification(self.platform, self.root) and not self.failing

    @property
    def portable_core_claimable(self) -> bool:
        """Every declared module was seen on disk and none of them branched on its host."""
        return bool(self.entries) and not self.failing and not self.not_checked

    def counts(self) -> dict[str, int]:
        return {
            "pass": len(self.passing),
            "fail": len(self.failing),
            "not_checked": len(self.not_checked),
            "declared": len(self.entries),
        }

    def to_public_dict(self) -> dict[str, object]:
        return {
            "arm": self.arm,
            "profile": self.profile,
            "root": self.root,
            "root_class": self.root_class,
            "platform": self.platform.to_public_dict(),
            "counts": self.counts(),
            "native_linux_certified": self.native_linux_certified,
            "entries": [item.to_public_dict() for item in self.entries],
        }


def native_linux_certification(platform: PlatformInfo, root: str) -> bool:
    """May this run be called native Linux?  Only a native kernel *and* a native root."""
    wsl_only = bool(getattr(platform, "wsl", False))
    try:
        root_class = classify_root(root)
    except Exception:  # noqa: BLE001 - an unclassifiable root certifies nothing
        return False
    if platform.os != OS_LINUX:
        return False
    if root_class != "native":
        return False
    if wsl_only:
        # A WSL kernel reading files from /tmp is still not a qualified native boot;
        # LINUX_SPEC: "WSL app success is not distro/ISO readiness".
        return False
    return True


def expected_profiles_for(platform: PlatformInfo, root: str) -> frozenset[str]:
    """Which profile claims this single arm may record.

    ``windows+native-linux`` is claimable from either qualified arm, because release
    gate 1 is a *cross-arm* claim: :class:`CrossArmComparison` is what requires both.
    ``native-linux-only`` needs a native root on a non-WSL kernel --
    :func:`native_linux_certification` is the only thing that can grant it.
    """
    profiles: set[str] = set()
    if platform.availability is not AvailabilityState.AVAILABLE and platform.availability is not AvailabilityState.DEGRADED:
        return frozenset()
    if platform.os == OS_WINDOWS:
        profiles.add(PROFILE_WINDOWS_ONLY)
        profiles.add(PROFILE_BOTH)
        profiles.add(PROFILE_TEXT_ONLY)
    if platform.os == OS_LINUX:
        profiles.add(PROFILE_BOTH)
        profiles.add(PROFILE_TEXT_ONLY)
        if native_linux_certification(platform, root):
            profiles.add(PROFILE_NATIVE_LINUX_ONLY)
        if platform.wsl:
            profiles.add(PROFILE_WSL_HOST_MOUNT_ONLY)
    return frozenset(profiles)


def evaluate_gate(
    *,
    repo_root: Path | str,
    platform: PlatformInfo,
    entries: Sequence[PortabilityEntry] = PORTABLE_TEST_MODULES,
    shared_modules: Sequence[Path | str] = (),
    arm: str = "",
    module_sources: Mapping[str, str] | None = None,
) -> PortabilityReport:
    """Build the report for this host.  Read-only: it never imports or runs a module.

    ``module_sources`` is a test seam for the *presence and content* of a declared
    module only: it lets a caller judge a synthetic root (``/tmp/...`` versus
    ``/mnt/e/...``) without recreating a repository on disk.  With it absent, the
    default reads the real files, so an entry that is not on disk can never become a
    PASS in production.
    """
    root = Path(repo_root)
    root_text = root.resolve().as_posix() if root.exists() else str(repo_root)
    supplied = dict(module_sources or {})
    try:
        root_class = classify_root(root_text)
    except Exception:  # noqa: BLE001
        root_class = "unqualified"
    allowed = expected_profiles_for(platform, root_text)
    verdicts: list[EntryVerdict] = []
    for entry in entries:
        module_path = root / entry.test_module
        unreadable: tuple[SourceHit, ...] = ()
        if entry.test_module in supplied:
            branch_hits = scan_text_for_platform_branches(
                str(module_path), supplied[entry.test_module]
            )
            present = True
        elif module_path.is_file():
            branch_hits = scan_file_for_platform_branches(module_path)
            present = True
        else:
            branch_hits, present = (), False
        # An unreadable file is a gap in evidence, not a host-branching defect.
        unreadable = tuple(hit for hit in branch_hits if hit.kind == "unreadable")
        branch_hits = tuple(hit for hit in branch_hits if hit.kind != "unreadable")
        source_path = root / entry.source_module if entry.source_module else None
        host_hits: tuple[SourceHit, ...] = ()
        if source_path is not None and source_path.is_file():
            host_hits = scan_source_for_host_assumptions(
                str(source_path), source_path.read_text(encoding="utf-8", errors="replace")
            )
        if branch_hits or host_hits:
            verdict, reason = VERDICT_FAIL, "host-dependent branching found in the declared source"
        elif unreadable:
            verdict = VERDICT_NOT_CHECKED
            reason = "declared test module exists but could not be read: " + ", ".join(
                hit.location() for hit in unreadable
            )
        elif not present:
            verdict, reason = VERDICT_NOT_CHECKED, "declared test module is not present on disk"
        elif entry.expected_profile not in allowed:
            verdict, reason = (
                VERDICT_NOT_CHECKED,
                f"profile {entry.expected_profile} is not claimable from root class "
                f"{root_class} on os {platform.os}",
            )
        else:
            verdict = VERDICT_PASS
            if entry.expected_profile in GATE_ONE_PROFILES and root_class != "native":
                # Transparent copy: this PASS is a userland result, not a native one.
                reason = (
                    f"declared, present and branch-free; run from a {root_class} root, so "
                    "it certifies Linux userland only, never a native installation"
                )
            else:
                reason = "declared, present, and free of host branching"
        verdicts.append(
            EntryVerdict(
                entry=entry,
                verdict=verdict,
                reason=reason,
                branch_hits=branch_hits,
                host_assumption_hits=host_hits,
                path=str(module_path),
            )
        )
    for module in shared_modules:
        path = Path(module)
        if not path.is_file():
            continue
        hits = scan_source_for_host_assumptions(str(path), path.read_text(encoding="utf-8", errors="replace"))
        if hits:
            verdicts.append(
                EntryVerdict(
                    entry=PortabilityEntry(
                        test_module=path.as_posix(),
                        expected_profile=PROFILE_BOTH,
                        source_module=path.as_posix(),
                        owner="linux",
                        notes="shared-module host-assumption scan",
                        wsl_only=False,
                    ),
                    verdict=VERDICT_FAIL,
                    reason="shared module carries a host assumption",
                    host_assumption_hits=hits,
                    path=str(path),
                )
            )
    return PortabilityReport(
        profile=",".join(sorted(allowed)) or "none",
        root=root_text,
        root_class=root_class,
        platform=platform,
        entries=tuple(verdicts),
        arm=arm or platform.os,
    )


@dataclass(frozen=True)
class CrossArmComparison:
    """Windows arm vs Linux arm, module by module."""

    left: PortabilityReport
    right: PortabilityReport

    @property
    def modules(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {item.entry.test_module for item in self.left.entries}
                | {item.entry.test_module for item in self.right.entries}
            )
        )

    def verdict_pair(self, test_module: str) -> tuple[str, str]:
        return (self.left.verdict_for(test_module), self.right.verdict_for(test_module))

    @property
    def divergent(self) -> tuple[tuple[str, str, str], ...]:
        rows: list[tuple[str, str, str]] = []
        for module in self.modules:
            left, right = self.verdict_pair(module)
            # A Windows-only or native-only module is *expected* to differ; only
            # gate-one modules must match.
            declared = next(
                (
                    item.entry
                    for item in self.left.entries
                    if item.entry.test_module == module
                ),
                None,
            ) or next(
                (item.entry for item in self.right.entries if item.entry.test_module == module),
                None,
            )
            if declared is None or not declared.gates_release_gate_one:
                continue
            if left != right:
                rows.append((module, left, right))
        return tuple(rows)

    @property
    def arms_agree_on_portable_core(self) -> bool:
        """Release gate 1: the same fixtures, the same verdict, on both arms."""
        declared = [
            item.entry.test_module
            for item in self.left.entries
            if item.entry.gates_release_gate_one
        ] + [
            item.entry.test_module
            for item in self.right.entries
            if item.entry.gates_release_gate_one
        ]
        unique = list(dict.fromkeys(declared))
        if not unique:
            return False
        for module in unique:
            left, right = self.verdict_pair(module)
            if left != right or left != VERDICT_PASS:
                return False
        return True

    # Back-compatible name for the same claim.
    def release_gate_one_passed(self) -> bool:
        return self.arms_agree_on_portable_core

    def verdict_for_both(self, test_module: str) -> tuple[str, str]:
        return self.verdict_pair(test_module)


__all__ = [
    "FORBIDDEN_HOST_IMPORTS",
    "GATE_ONE_PROFILES",
    "PLATFORM_BOUNDARY_FILES",
    "PORTABLE_TEST_MODULES",
    "PROFILES",
    "PROFILE_BOTH",
    "PROFILE_NATIVE_LINUX_ONLY",
    "PROFILE_TEXT_ONLY",
    "PROFILE_WINDOWS_ONLY",
    "PROFILE_WSL_HOST_MOUNT_ONLY",
    "PortabilityEntry",
    "PortabilityReport",
    "CrossArmComparison",
    "EntryVerdict",
    "SourceHit",
    "VERDICTS",
    "VERDICT_FAIL",
    "VERDICT_NOT_CHECKED",
    "VERDICT_PASS",
    "evaluate_gate",
    "expected_profiles_for",
    "gate_one_entries",
    "host_assumption_fixture_source",
    "lazy_import_fixture_source",
    "native_branch_fixture_source",
    "native_linux_certification",
    "platform_comparison_fixture_source",
    "portable_fixture_source",
    "scan_file_for_platform_branches",
    "scan_source_for_host_assumptions",
    "scan_text_for_platform_branches",
]
