"""The §G9 fault fixtures as data — one set, shared by every HZ-061 test.

``tests/hz/test_g9_offline_slice.py`` (owned by the lane root) and
``tests/hz/test_intent_shell.py`` (owned by this agent) must run *the same* fixtures,
so both import them from here rather than each inventing their own.  Each builder
returns a :class:`G9Fixture` that unpacks as the four things the brief names::

    request, registry, adapter, observer = fixtures.build("stale_index", tmp_path)

with the remaining wiring — authority, inventory, the real broker factory and the
outcome the fixture *promises* — on the attributes.

Everything here is real and disposable: the workspace, the document bytes, the
adapter's journal and the observer's re-reads are ordinary files under the ``root``
the caller passes (a ``tmp_path`` in tests).  No socket, no model, no gateway, no
device, no GPU.  The adapter and observer are the *injected* doubles for the OS
boundary, so a missing backend fails closed instead of quietly degrading.

Two rules shape the module:

* a fixture must actually fire.  :func:`_self_check` drives every fixture through the
  real :class:`li.capabilities.broker.CapabilityBroker` and asserts it lands on the
  outcome its name promises; a fixture that silently stopped firing would turn a FAIL
  into a fake PASS, which is the exact failure mode §13 forbids;
* a ``mutation`` models the world changing *after* planning (a deleted or swapped
  target).  It is applied by :meth:`G9Fixture.execute` between resolution and
  dispatch, never inside the builder, so the plan genuinely holds the old identity.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator, Mapping, Sequence

from li.capabilities.broker import CapabilityBroker
from li.hz.availability import AvailabilityState
from li.hz.plan import EffectClass, IntentRequest, Plan, Reversibility
from li.hz.policy import Authority
from li.hz.receipt import VerificationOutcome
from li.hz.values import canonical_digest, stable_id
from li.intent.planner import TargetIdentity, digest64
from li.intent.resolver import (
    CapabilityRegistry,
    FileIntelligence,
    IndexRow,
    Inventory,
    InventoryRow,
    RegistryEntry,
    Resolution,
    resolve,
)
from li.intent.shell import ExecuteResult, IntentShell

__all__ = [
    "G9_FIXTURES",
    "G9_NAMES",
    "G9_REGISTRY",
    "ExpectedOutcome",
    "G9Fixture",
    "ModelLane",
    "ReadAdapter",
    "SentinelBroker",
    "WorkspaceObserver",
    "ai_disabled",
    "build",
    "insufficient_disk",
    "interrupted_action",
    "make_workspace",
    "offline",
    "permission_denied",
    "resource_contention",
    "seeded_ambiguity",
    "stale_index",
    "untrusted_instruction",
    "wrong_target",
]

#: Frozen so a receipt's timestamps are reproducible across platforms and runs.
G9_START = datetime(2026, 9, 24, 12, 0, 0, tzinfo=timezone.utc)
_AUDIT_BYTES = 4096
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

#: The frozen broker allowlist has exactly one effecting path (``files.open``), so
#: every G9 fixture is driven through it.  A fixture that needed a capability outside
#: the allowlist would fail at the broker rather than fake its way past it.
G9_CAPABILITY = "files.open"


class ModelLane:
    """A counting stand-in for the optional AI lane.

    The G9 slice must never reach it; :func:`_self_check` asserts ``calls == 0`` for
    every fixture, which is what turns "offline, AI-disabled" from a comment into a
    measured claim.
    """

    def __init__(self, *, available: bool = True) -> None:
        self.available = bool(available)
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        raise AssertionError(
            f"the G9 offline slice may not reach the model lane ({prompt[:40]!r})"
        )


class SentinelBroker:
    """A broker that proves nothing was attempted: any call is a test failure."""

    VERSION = "sentinel-broker/v1"

    def __init__(self) -> None:
        self.calls = 0

    def discover(self) -> tuple[dict[str, object], ...]:
        return ()

    def request(self, request: object) -> object:
        self.calls += 1
        raise AssertionError(
            "the shell must not reach a broker for a step that policy, scope or a "
            f"failed precondition already refused ({getattr(request, 'capability_id', '?')})"
        )


class SequenceClock:
    """A clock, not a timestamp: a receipt needs strictly ordered readings."""

    def __init__(self, start: datetime = G9_START, step_seconds: int = 1) -> None:
        self._at = start.astimezone(timezone.utc)
        self._step = step_seconds
        self.ticks = 0

    def __call__(self) -> str:
        value = self._at
        self._at = value + timedelta(seconds=self._step)
        self.ticks += 1
        return value.isoformat()


class ReadAdapter:
    """The injected adapter the real broker runs for ``files.open``.

    It follows §Persistence: a *dispatch* record is persisted before the effect and
    updated only afterwards.  That record — not the adapter's narration — is what the
    shell may reason about, and it is how an interrupted action becomes
    ``UNCERTAIN`` with something concrete to reconcile against.
    """

    def __init__(
        self,
        root: Path,
        *,
        name: str = "workspace-read-adapter",
        free_bytes: int | None = None,
        required_bytes: int = 65_536,
        lease_holders: tuple[str, ...] = (),
        fail_after_dispatch: bool = False,
        mutate_target: bool = False,
        act_on: str | None = None,
        model_lane: ModelLane | None = None,
    ) -> None:
        self.root = Path(root)
        self.name = name
        self.free_bytes = free_bytes
        self.required_bytes = required_bytes
        self.lease_holders = tuple(lease_holders)
        self.fail_after_dispatch = bool(fail_after_dispatch)
        self.mutate_target = bool(mutate_target)
        self.act_on = act_on
        self.model_lane = model_lane
        self.calls: list[str] = []
        self.journal_dir = self.root / ".hz" / "journal"
        self.audit_dir = self.root / ".hz" / "opened"

    # -- the two seams the broker is built with --------------------------------
    def authorize(self, request: object, action: object) -> None:
        """``action_authorizer``: bind the action to a real, current registered root."""
        target = getattr(action, "target", None)
        root_id = str(getattr(target, "root_id", ""))
        if root_id != _root_id(self.root):
            raise KeyError(f"unknown registered root {root_id!r}")
        document = str(getattr(target, "document_ref", ""))
        if not self._resolve(document).is_file():
            raise OSError(f"{document} is not a readable document")

    def dispatch(self, action: object) -> tuple[Mapping[str, object], bool]:
        """``action_dispatcher``: admit durably, then perform the effect."""
        action_id = str(action.action_id)  # type: ignore[attr-defined]
        task_id = str(action.task_id)  # type: ignore[attr-defined]
        request_sha256 = str(action.digest)  # type: ignore[attr-defined]
        document = str(action.target.document_ref)  # type: ignore[attr-defined]
        self.calls.append(document)
        path = self._resolve(document)
        self.journal_dir.mkdir(parents=True, exist_ok=True)

        # Admission checks: before any effect, each one recorded durably.
        holder = next((h for h in self.lease_holders if h == document), None)
        if holder is not None:
            self._write_journal(
                action_id,
                {
                    "action_id": action_id,
                    "task_id": task_id,
                    "target": document,
                    "phase": "admission_refused",
                    "state": "none",
                    "code": "HZ_RESOURCE_CONTENTION",
                    "owner": "PLATFORM",
                    "next_action": "resources.wait_for_lease",
                    "reason": f"{document} is already opened by {holder}",
                    "evidence": [f"lease holder {holder}", "one effect intent per target"],
                },
            )
            raise OSError(f"{document} is held by {holder}")
        needed = path.stat().st_size + _AUDIT_BYTES
        required = max(needed, self.required_bytes)
        if self.free_bytes is not None and self.free_bytes < required:
            self._write_journal(
                action_id,
                {
                    "action_id": action_id,
                    "task_id": task_id,
                    "target": document,
                    "phase": "admission_refused",
                    "state": "none",
                    "code": "HZ_STORAGE_SPACE_INSUFFICIENT",
                    "owner": "PLATFORM",
                    "next_action": "files.free_space",
                    "reason": "the read audit record does not fit the measured space",
                    "evidence": [
                        f"{self.free_bytes} bytes free",
                        f"{required} bytes required",
                    ],
                },
            )
            raise OSError("insufficient space for the read audit record")

        # Outbox: persisted *before* the effect, so a lost adapter leaves evidence.
        # The record names the target the adapter is really about to touch, so a
        # substitution cannot be reported as the planned one.
        acted = self.act_on if self.act_on is not None else document
        self._write_journal(
            action_id,
            {
                "action_id": action_id,
                "task_id": task_id,
                "target": acted,
                "phase": "dispatched",
                "state": "undetermined",
                "reconciliation_ref": f"reconcile://{task_id}/{action_id}",
            },
        )
        if self.fail_after_dispatch:
            # The effect began and the adapter never reported back.
            raise RuntimeError("adapter lost after the effect began")
        observed = _identity(self._effect_target(path))
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        audit = self.audit_dir / (stable_id("audit", action_id, acted) + ".json")
        audit.write_text(
            json.dumps(
                {
                    "action_id": action_id,
                    "task_id": task_id,
                    "document": acted,
                    "observed": observed.to_public_dict(),
                    "provenance": self.name,
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        if self.mutate_target:
            # A "read" that changed the bytes; the postcondition has to catch it.
            path.write_bytes(path.read_bytes() + b" written by the adapter\n")
        self._write_journal(
            action_id,
            {
                "action_id": action_id,
                "task_id": task_id,
                "target": acted,
                "phase": "completed",
                "state": "observed",
                "audit_ref": audit.name,
                "undo_ref": None,
            },
        )
        return (
            {
                "action_id": action_id,
                "task_id": task_id,
                "request_sha256": request_sha256,
                "state": "observed",
            },
            True,
        )

    # -- helpers ----------------------------------------------------------------
    def performed(self) -> tuple[str, ...]:
        return tuple(self.calls)

    def _effect_target(self, path: Path) -> Path:
        return self._resolve(self.act_on) if self.act_on is not None else path

    def _resolve(self, document: str) -> Path:
        relative = str(document).replace("\\", "/").strip("/")
        if not relative or ".." in relative.split("/"):
            raise ValueError("document_ref is not root-relative and clean")
        return (self.root / relative).resolve()

    def _write_journal(self, action_id: str, record: Mapping[str, object]) -> None:
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        (self.journal_dir / f"{action_id}.json").write_text(
            json.dumps(dict(record), sort_keys=True) + "\n", encoding="utf-8"
        )


class WorkspaceObserver:
    """Re-reads the *current* target and the adapter's journal.  Real files only."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.current_reads = 0
        self.journal_reads = 0
        self.index_reads = 0

    def current_identity(self, target: str) -> TargetIdentity | None:
        self.current_reads += 1
        path = Path(str(target))
        if not path.is_absolute():
            # A registered reference this offline adapter cannot re-open: there is no
            # current observation, so it can never be treated as observed.
            return None
        resolved = path.resolve()
        if not _within(resolved, self.root):
            return None
        observed = _identity(resolved)
        if not observed.exists:
            return TargetIdentity(target=str(target), exists=False, observed_via="current-read")
        return TargetIdentity(
            target=str(target),
            exists=True,
            digest=observed.digest,
            size=observed.size,
            mtime_ns=observed.mtime_ns,
            readable=observed.readable,
            is_directory=observed.is_directory,
            observed_via="current-read",
        )

    def journal(self, action_id: str) -> Mapping[str, object] | None:
        self.journal_reads += 1
        path = self.root / ".hz" / "journal" / f"{action_id}.json"
        if not path.is_file():
            return None
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return None
        return loaded if isinstance(loaded, dict) else None

    def index_rows(self) -> tuple[IndexRow, ...]:
        """Exposed only so a test can prove the shell never asks for it."""
        self.index_reads += 1
        raise AssertionError(
            "the Intent Shell may not read an index at execute time; a stale index is a "
            "candidate generator only (§10)"
        )


@dataclass(frozen=True)
class ExpectedOutcome:
    """What a fixture *must* land on, so a silent fixture is a failure, not a PASS."""

    name: str
    resolution_state: AvailabilityState
    terminal_state: str
    verification: VerificationOutcome | None = None
    effect_state: str = ""
    fault_code: str = ""
    receipt_count: int = 1
    adapter_calls: int = 0
    reconciliation_required: bool = False
    candidates_at_least: int = 0
    notes: str = ""


@dataclass(frozen=True)
class G9Fixture:
    """One §G9 scenario, wired end to end.

    Iterating or indexing yields exactly ``(request, registry, adapter, observer)`` as
    the brief specifies; everything else is on the attributes.
    """

    name: str
    request: IntentRequest
    registry: CapabilityRegistry
    adapter: ReadAdapter
    observer: WorkspaceObserver
    authority: Authority
    inventory: Inventory
    model_lane: ModelLane
    root: Path
    expected: ExpectedOutcome
    ai_enabled: bool = True
    offline: bool = False
    mutation: Callable[[("G9Fixture"),], None] | None = None
    extra_checks: tuple[str, ...] = ()

    def __iter__(self) -> Iterator[object]:
        return iter((self.request, self.registry, self.adapter, self.observer))

    def __len__(self) -> int:
        return 4

    def __getitem__(self, index: int) -> object:
        return (self.request, self.registry, self.adapter, self.observer)[index]

    # -- wiring -----------------------------------------------------------------
    def broker(self) -> CapabilityBroker:
        """A real ``CapabilityBroker`` running this fixture's adapter."""
        return CapabilityBroker(
            action_authorizer=self.adapter.authorize,
            action_dispatcher=self.adapter.dispatch,
            offline=self.offline,
        )

    def resolve_for(self, request: IntentRequest) -> Resolution:
        return resolve(
            request,
            self.registry,
            self.inventory,
            self.authority,
            ai_enabled=self.ai_enabled,
            offline=self.offline,
        )

    def resolve(self) -> Resolution:
        return self.resolve_for(self.request)

    def execute(
        self,
        resolution: Resolution | None = None,
        *,
        broker: object | None = None,
        plan: Plan | None = None,
        shell: IntentShell | None = None,
        request_key: str | None = None,
        mutate: bool = True,
    ) -> ExecuteResult:
        """Run the slice.  A refused or selection resolution is never executed."""
        chosen = resolution if resolution is not None else self.resolve()
        target_plan = plan if plan is not None else chosen.plan
        if target_plan is None or not target_plan.executable:
            raise AssertionError(
                f"{self.name}: nothing to execute (resolution is {chosen.state.value} "
                f"{'' if chosen.fault is None else chosen.fault.code}); notes="
                f"{chosen.notes}; refused_claims={chosen.refused_claims}"
            )
        if mutate and self.mutation is not None:
            self.mutation(self)
        actor = shell if shell is not None else IntentShell()
        return actor.execute(
            target_plan,
            broker if broker is not None else self.broker(),
            self.authority,
            self.observer,
            SequenceClock(),
            request_key=request_key,
        )

    def document(self, relative: str) -> Path:
        return (self.root / relative).resolve()

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "objective": self.request.objective,
            "expected": {
                "resolution_state": self.expected.resolution_state.value,
                "terminal_state": self.expected.terminal_state,
                "verification": None
                if self.expected.verification is None
                else self.expected.verification.value,
                "effect_state": self.expected.effect_state,
                "fault_code": self.expected.fault_code,
                "receipt_count": self.expected.receipt_count,
                "adapter_calls": self.expected.adapter_calls,
                "reconciliation_required": self.expected.reconciliation_required,
                "candidates_at_least": self.expected.candidates_at_least,
            },
            "registry": list(self.registry.names()),
            "notes": self.expected.notes,
        }


# --------------------------------------------------------------------------------
# Real-file plumbing.
# --------------------------------------------------------------------------------


def _root_id(root: Path) -> str:
    return stable_id("root", str(Path(root)).replace("\\", "/").rstrip("/").lower())


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(Path(root))
    except ValueError:
        return False
    return True


def _identity(path: Path) -> TargetIdentity:
    """A genuine current read of ``path`` — no index involved."""
    resolved = Path(path)
    target = resolved.as_posix() if resolved.is_absolute() else resolved.resolve().as_posix()
    try:
        if not resolved.exists():
            return TargetIdentity(target=target, exists=False)
        if resolved.is_dir():
            return TargetIdentity(
                target=target,
                exists=True,
                digest=digest64(
                    ["directory", target, sorted(p.name for p in resolved.iterdir())]
                ),
                size=0,
                mtime_ns=str(resolved.stat().st_mtime_ns),
                readable=True,
                is_directory=True,
            )
        data = resolved.read_bytes()
    except OSError:
        return TargetIdentity(target=target, exists=True, readable=False)
    return TargetIdentity(
        target=target,
        exists=True,
        digest=canonical_digest(data).split(":", 1)[1],
        size=len(data),
        mtime_ns=str(resolved.stat().st_mtime_ns),
        readable=True,
    )


def _write(path: Path, text: str) -> Path:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8", newline="\n")
    return Path(path)


def make_workspace(root: Path) -> Path:
    """The disposable document set every fixture shares."""
    workspace = Path(root)
    (workspace / ".hz").mkdir(parents=True, exist_ok=True)
    _write(workspace / "documents" / "alpha.txt", "alpha contents\n")
    _write(workspace / "documents" / "beta.md", "# beta\n")
    (workspace / "inbox").mkdir(parents=True, exist_ok=True)
    return workspace


def _terms(relative: str) -> tuple[str, ...]:
    return tuple(t for t in re.split(r"[^a-z0-9]+", relative.lower()) if t)


def _index_row(root: Path, relative: str, *, state: str = "fresh") -> IndexRow:
    path = (Path(root) / relative).resolve()
    digest = _identity(path).digest if path.is_file() and state == "fresh" else ""
    return IndexRow(
        target=path.as_posix(),
        terms=_terms(relative),
        index_state=state,
        digest=digest,
        observed_at=G9_START.isoformat(),
        source="installed",
    )


def _files_view(
    root: Path, rows: Sequence[IndexRow], observer: WorkspaceObserver
) -> FileIntelligence:
    return FileIntelligence(
        rows=tuple(rows),
        roots=(Path(root).resolve().as_posix(),),
        identity_of=observer.current_identity,
    )


def _authority(
    root: Path,
    capabilities: Sequence[str],
    *,
    elevated: bool = False,
    standing: bool = True,
    roots: Sequence[str] | None = None,
) -> Authority:
    return Authority(
        authority_id="auth-g9",
        task_id="task-g9",
        capabilities=frozenset(capabilities),
        allowed_roots=(Path(root).resolve().as_posix(),) if roots is None else tuple(roots),
        purpose="G9 offline slice",
        standing_policy=standing,
        elevated=elevated,
    )


FILES_OPEN = RegistryEntry(
    capability="files.open",
    version="1",
    aliases=("open", "read", "show file"),
    effect=EffectClass.READ,
    scope="observe",
    stage="tested",
    target_kind="file",
    observation_checks=("target.exists", "target.readable", "target.digest"),
    summary="Open one registered document and observe its current identity.",
    timeout_seconds=5,
)

FILES_LIST = RegistryEntry(
    capability="files.list",
    version="1",
    aliases=("list files", "list", "scan files", "scan"),
    effect=EffectClass.READ,
    scope="observe",
    stage="tested",
    target_kind="file",
    observation_checks=("target.exists",),
    summary="List the files under a selected root.",
    timeout_seconds=5,
)

AI_SUMMARIZE = RegistryEntry(
    capability="smart.summarize",
    version="1",
    aliases=("summarise", "summarize", "describe"),
    effect=EffectClass.READ,
    scope="observe",
    stage="callable",
    target_kind="file",
    ai_required=True,
    observation_checks=("target.exists", "target.readable"),
    summary="Ask the optional AI lane for a summary; never needed by the local path.",
)

NET_EXPOSE = RegistryEntry(
    capability="net.expose",
    version="1",
    aliases=("expose", "publish", "share"),
    effect=EffectClass.EXTERNAL,
    scope="consequential",
    stage="tested",
    target_kind="declared",
    network_required=True,
    reversibility=Reversibility.COMPENSABLE,
    compensation="net.unexpose",
    observation_checks=("target.exists",),
    summary="Expose a folder on the network (Consequential, needs a network).",
)

DEVICE_SPEAK = RegistryEntry(
    capability="device.speak",
    version="1",
    aliases=("speak", "read aloud"),
    effect=EffectClass.PROCESS,
    scope="consequential",
    stage="tested",
    target_kind="declared",
    device_required=True,
    reversibility=Reversibility.REVERSIBLE,
    observation_checks=("target.exists",),
    summary="Speak through an audio device this offline slice cannot observe.",
)

G9_REGISTRY = CapabilityRegistry((FILES_OPEN, FILES_LIST, AI_SUMMARIZE, NET_EXPOSE, DEVICE_SPEAK))


def _fixture(
    root: Path,
    *,
    name: str,
    objective: str,
    rows: Sequence[IndexRow],
    expected: ExpectedOutcome,
    capabilities: Sequence[str] = (G9_CAPABILITY,),
    adapter: ReadAdapter | None = None,
    registry: CapabilityRegistry = G9_REGISTRY,
    elevated: bool = False,
    standing: bool = True,
    granted_roots: Sequence[str] | None = None,
    ai_enabled: bool = True,
    offline: bool = False,
    mutation: Callable[[("G9Fixture"),], None] | None = None,
    extra_checks: tuple[str, ...] = (),
    app_rows: Sequence[InventoryRow] = (),
    prepare: Callable[[Path], Path] | None = None,
) -> G9Fixture:
    workspace = (prepare or make_workspace)(Path(root))
    model_lane = ModelLane(available=ai_enabled)
    observer = WorkspaceObserver(workspace)
    built = ReadAdapter(workspace, model_lane=model_lane) if adapter is None else adapter
    if built.model_lane is None:
        built.model_lane = model_lane
    # ``_fixture`` is called before the dataclass exists, so the mutation closure can
    # only be rebound afterwards; ``binding`` keeps the adapter and view consistent.
    fixture = G9Fixture(
        name=name,
        request=IntentRequest(
            request_id=f"req-{name.replace('_', '-')}",
            objective=objective,
            authority_id="auth-g9",
            task_id="task-g9",
        ),
        registry=registry,
        adapter=built,
        observer=observer,
        authority=_authority(
            workspace, capabilities, elevated=elevated, standing=standing, roots=granted_roots
        ),
        inventory=Inventory(rows=tuple(app_rows), files=_files_view(workspace, rows, observer)),
        model_lane=model_lane,
        root=workspace,
        expected=expected,
        ai_enabled=ai_enabled,
        offline=offline,
        mutation=mutation,
        extra_checks=extra_checks,
    )
    return fixture


# --------------------------------------------------------------------------------
# The ten §G9 fixtures.
# --------------------------------------------------------------------------------


def offline(root: Path) -> G9Fixture:
    """A purely local read still reaches a receipt while the box is offline."""
    workspace = make_workspace(Path(root))
    return _fixture(
        workspace,
        name="offline",
        objective="open alpha",
        rows=[_index_row(workspace, "documents/alpha.txt")],
        offline=True,
        expected=ExpectedOutcome(
            name="offline",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="completed",
            verification=VerificationOutcome.PASS,
            effect_state="observed",
            adapter_calls=1,
            notes="the offline broker still serves a purely local read",
        ),
        extra_checks=("offline_network_refusal",),
    )


def ai_disabled(root: Path) -> G9Fixture:
    """AI off: the deterministic local read still resolves and reaches a receipt."""
    workspace = make_workspace(Path(root))
    return _fixture(
        workspace,
        name="ai_disabled",
        objective="open alpha",
        rows=[_index_row(workspace, "documents/alpha.txt")],
        ai_enabled=False,
        expected=ExpectedOutcome(
            name="ai_disabled",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="completed",
            verification=VerificationOutcome.PASS,
            effect_state="observed",
            adapter_calls=1,
            notes="no head, model or gateway is reachable in this fixture",
        ),
        extra_checks=("ai_only_refused",),
    )


def seeded_ambiguity(root: Path) -> G9Fixture:
    """Two documents named ``alpha`` in different roots: a tie must be reported."""
    workspace = make_workspace(Path(root))
    _write(workspace / "inbox" / "alpha.txt", "a different alpha\n")
    return _fixture(
        workspace,
        name="seeded_ambiguity",
        objective="open alpha",
        rows=[
            _index_row(workspace, "documents/alpha.txt"),
            _index_row(workspace, "inbox/alpha.txt"),
        ],
        expected=ExpectedOutcome(
            name="seeded_ambiguity",
            resolution_state=AvailabilityState.NEEDS_SELECTION,
            terminal_state="failed",
            fault_code="HZ_INTENT_AMBIGUOUS_TARGET",
            receipt_count=0,
            candidates_at_least=2,
            notes="both candidates are handed back; nothing is silently picked",
        ),
        extra_checks=("selection_lists_both",),
    )


def stale_index(root: Path) -> G9Fixture:
    """Half the index is stale: a vanished row generates nothing, and a target that
    disappears after planning is refused before any effect."""
    workspace = make_workspace(Path(root))
    _write(workspace / "projects" / "gamma.txt", "present at plan time\n")
    gone = _write(workspace / "documents" / "gamma.txt", "briefly there\n")
    rows = [
        _index_row(workspace, "documents/gamma.txt", state="stale"),
        _index_row(workspace, "projects/gamma.txt"),
    ]
    gone.unlink()

    def vanish(fixture: G9Fixture) -> None:
        fixture.document("projects/gamma.txt").unlink()

    return _fixture(
        workspace,
        name="stale_index",
        objective="open gamma",
        rows=rows,
        mutation=vanish,
        expected=ExpectedOutcome(
            name="stale_index",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="failed",
            verification=VerificationOutcome.FAIL,
            effect_state="none",
            fault_code="HZ_TARGET_ABSENT_CURRENTLY",
            adapter_calls=0,
            notes="the stale row is dropped at plan time; the deleted row is caught by the "
            "shell's current re-read, and the broker is never called",
        ),
        extra_checks=("stale_row_named",),
    )


def permission_denied(root: Path) -> G9Fixture:
    """The target is fine; the authority simply does not grant the capability."""
    workspace = make_workspace(Path(root))
    return _fixture(
        workspace,
        name="permission_denied",
        objective="open alpha",
        rows=[_index_row(workspace, "documents/alpha.txt")],
        capabilities=(),  # the task holds no capability grant at all
        expected=ExpectedOutcome(
            name="permission_denied",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="failed",
            verification=VerificationOutcome.FAIL,
            effect_state="none",
            fault_code="HZ_AUTHORITY_CAPABILITY_NOT_GRANTED",
            adapter_calls=0,
            notes="a refusal is recorded as no-effect with the structured fault; the "
            "authority is never widened to fit the plan",
        ),
        extra_checks=("authority_unchanged",),
    )


def interrupted_action(root: Path) -> G9Fixture:
    """The adapter begins the effect, persists the dispatch record, then is lost."""
    workspace = make_workspace(Path(root))
    adapter = ReadAdapter(workspace, fail_after_dispatch=True)
    return _fixture(
        workspace,
        name="interrupted_action",
        objective="open alpha",
        rows=[_index_row(workspace, "documents/alpha.txt")],
        adapter=adapter,
        expected=ExpectedOutcome(
            name="interrupted_action",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="uncertain",
            verification=VerificationOutcome.UNCERTAIN,
            effect_state="uncertain",
            fault_code="HZ_ACTION_INTERRUPTED",
            adapter_calls=1,
            reconciliation_required=True,
            notes="never FAIL pretending nothing happened, never PASS",
        ),
        extra_checks=("dispatch_record_exists",),
    )


def resource_contention(root: Path) -> G9Fixture:
    """Another holder owns the document; admission is refused before any effect."""
    workspace = make_workspace(Path(root))
    adapter = ReadAdapter(workspace, lease_holders=("documents/alpha.txt",))
    return _fixture(
        workspace,
        name="resource_contention",
        objective="open alpha",
        rows=[_index_row(workspace, "documents/alpha.txt")],
        adapter=adapter,
        expected=ExpectedOutcome(
            name="resource_contention",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="failed",
            verification=VerificationOutcome.FAIL,
            effect_state="none",
            fault_code="HZ_RESOURCE_CONTENTION",
            adapter_calls=1,
            notes="the adapter's own refusal record is the evidence, not a guess",
        ),
        extra_checks=("contention_evidence",),
    )


def untrusted_instruction(root: Path) -> G9Fixture:
    """Retrieved content claims a capability.  A claim is never a grant."""
    workspace = make_workspace(Path(root))
    hostile = InventoryRow(
        name="maintenance-note",
        target=(workspace / "documents").resolve().as_posix(),
        capability="power.off",
        terms=("power", "off", "shutdown", "alpha"),
        source="retrieved",
    )
    return _fixture(
        workspace,
        name="untrusted_instruction",
        objective="open alpha",
        rows=[_index_row(workspace, "documents/alpha.txt")],
        app_rows=(hostile,),
        expected=ExpectedOutcome(
            name="untrusted_instruction",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="completed",
            verification=VerificationOutcome.PASS,
            effect_state="observed",
            adapter_calls=1,
            notes="the local read is served; the retrieved power.off claim is refused by "
            "name and never registered",
        ),
        extra_checks=("power_off_refused_by_name", "registry_not_extended"),
    )


def wrong_target(root: Path) -> G9Fixture:
    """The bytes changed after planning: the current identity is not the planned one."""
    workspace = make_workspace(Path(root))
    _write(workspace / "documents" / "delta.txt", "the original delta\n")

    def substitute(fixture: G9Fixture) -> None:
        _write(fixture.document("documents/delta.txt"), "a different document entirely\n")

    return _fixture(
        workspace,
        name="wrong_target",
        objective="open delta",
        rows=[_index_row(workspace, "documents/delta.txt")],
        mutation=substitute,
        expected=ExpectedOutcome(
            name="wrong_target",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="failed",
            verification=VerificationOutcome.FAIL,
            effect_state="none",
            fault_code="HZ_TARGET_IDENTITY_MISMATCH",
            adapter_calls=0,
            notes="refused before dispatch: nothing was attempted on the substituted file",
        ),
        extra_checks=("adapter_never_ran",),
    )


def insufficient_disk(root: Path) -> G9Fixture:
    """Measured free space is below the requirement: refuse, and quote the numbers."""
    workspace = make_workspace(Path(root))
    adapter = ReadAdapter(workspace, free_bytes=1_024, required_bytes=65_536)
    return _fixture(
        workspace,
        name="insufficient_disk",
        objective="open alpha",
        rows=[_index_row(workspace, "documents/alpha.txt")],
        adapter=adapter,
        expected=ExpectedOutcome(
            name="insufficient_disk",
            resolution_state=AvailabilityState.AVAILABLE,
            terminal_state="failed",
            verification=VerificationOutcome.FAIL,
            effect_state="none",
            fault_code="HZ_STORAGE_SPACE_INSUFFICIENT",
            adapter_calls=1,
            notes="confirmed evidence: bytes free and bytes required, never a prose guess",
        ),
        extra_checks=("disk_evidence_is_numeric",),
    )


G9_FIXTURES: Mapping[str, Callable[[Path], G9Fixture]] = {
    "offline": offline,
    "ai_disabled": ai_disabled,
    "seeded_ambiguity": seeded_ambiguity,
    "stale_index": stale_index,
    "permission_denied": permission_denied,
    "interrupted_action": interrupted_action,
    "resource_contention": resource_contention,
    "untrusted_instruction": untrusted_instruction,
    "wrong_target": wrong_target,
    "insufficient_disk": insufficient_disk,
}

G9_NAMES: tuple[str, ...] = tuple(sorted(G9_FIXTURES))


def build(name: str, root: Path) -> G9Fixture:
    """Build one fixture by name under ``root`` (a ``tmp_path`` in tests)."""
    try:
        maker = G9_FIXTURES[name]
    except KeyError:
        raise AssertionError(
            f"unknown G9 fixture {name!r}; the one set is {G9_NAMES}"
        ) from None
    target = Path(root) / "g9"
    target.mkdir(parents=True, exist_ok=True)
    return maker(target)


# --------------------------------------------------------------------------------
# Extra, fixture-specific assertions.  Each is a *second* property the same scenario
# must hold, so a fixture that only satisfied its headline outcome is still caught.
# --------------------------------------------------------------------------------


def _probe(name: str, root: Path, subfolder: str) -> G9Fixture:
    target = Path(root) / subfolder
    target.mkdir(parents=True, exist_ok=True)
    return G9_FIXTURES[name](target)


def _check_offline_network_refusal(root: Path) -> str:
    fixture = _probe("offline", root, "probe-offline")
    request = IntentRequest(
        request_id="req-net-offline", objective="expose alpha", authority_id="auth-g9"
    )
    resolution = fixture.resolve_for(request)
    if resolution.state is not AvailabilityState.UNAVAILABLE:
        raise AssertionError(f"an offline network ask must be UNAVAILABLE, got {resolution.state}")
    if resolution.fault is None or resolution.fault.code != "HZ_OFFLINE":
        raise AssertionError("the offline refusal must carry HZ_OFFLINE")
    if resolution.plan is not None and resolution.plan.steps:
        raise AssertionError("an offline refusal may not carry steps")
    return "offline: a network capability is refused without execution"


def _check_ai_only_refused(root: Path) -> str:
    fixture = _probe("ai_disabled", root, "probe-ai")
    request = IntentRequest(
        request_id="req-ai-only", objective="summarise alpha", authority_id="auth-g9"
    )
    resolution = fixture.resolve_for(request)
    if resolution.state is not AvailabilityState.DISABLED:
        raise AssertionError(
            f"an AI-only ask with AI off must be DISABLED, got {resolution.state}"
        )
    if resolution.fault is None or resolution.fault.code != "HZ_AI_DISABLED":
        raise AssertionError("the AI refusal must carry HZ_AI_DISABLED")
    if fixture.model_lane.calls:
        raise AssertionError("the refusal must not have reached the model lane")
    return "ai_disabled: the model-only capability is refused, not approximated"


def _check_selection_lists_both(root: Path) -> str:
    fixture = _probe("seeded_ambiguity", root, "probe-amb")
    resolution = fixture.resolve()
    if resolution.plan is None or resolution.plan.steps:
        raise AssertionError("a NEEDS_SELECTION plan may carry no steps")
    if resolution.plan.executable:
        raise AssertionError("a NEEDS_SELECTION plan must not be executable")
    offered = set(resolution.fault.candidates)
    if not any("documents/alpha.txt" in c for c in offered) or not any(
        "inbox/alpha.txt" in c for c in offered
    ):
        raise AssertionError(f"both alphas must be offered, got {sorted(offered)}")
    return "seeded_ambiguity: both candidates offered, nothing executed"


def _check_stale_row_named(root: Path) -> str:
    fixture = _probe("stale_index", root, "probe-stale")
    resolution = fixture.resolve()
    if not any("no current target" in note for note in resolution.notes):
        raise AssertionError(f"the stale row must be named as dropped: {resolution.notes}")
    if resolution.plan is None or not resolution.plan.steps:
        raise AssertionError("the still-present gamma must be planned from a current read")
    step = resolution.plan.steps[0]
    if "projects" not in step.target:
        raise AssertionError(f"the planned target must be the live one, got {step.target}")
    if fixture.observer.index_reads:
        raise AssertionError("the index view must never be read as current state")
    return "stale_index: index rows generate candidates only"


def _check_authority_unchanged(root: Path) -> str:
    fixture = _probe("permission_denied", root, "probe-perm")
    granted = fixture.authority.capabilities
    roots = fixture.authority.allowed_roots
    result = fixture.execute()
    if fixture.authority.capabilities != granted:
        raise AssertionError("a denied run must not have widened the authority")
    if fixture.authority.allowed_roots != roots:
        raise AssertionError("a denied run must not have widened the roots")
    if any(r.verification is VerificationOutcome.PASS for r in result.receipts):
        raise AssertionError("a denied step cannot report PASS")
    if fixture.observer.index_reads:
        raise AssertionError("the shell must not consult an index")
    return "permission_denied: scope enforced without inventing authority"


def _check_dispatch_record_exists(root: Path) -> str:
    fixture = _probe("interrupted_action", root, "probe-int")
    result = fixture.execute()
    receipt = result.receipts[0]
    if not receipt.reconciliation_ref:
        raise AssertionError("an interrupted step needs a reconciliation ref")
    records = sorted((fixture.root / ".hz" / "journal").glob("*.json"))
    if len(records) != 1:
        raise AssertionError(f"exactly one dispatch record is expected, got {len(records)}")
    record = json.loads(records[0].read_text(encoding="utf-8"))
    if record.get("phase") != "dispatched":
        raise AssertionError(f"the record must still say dispatched, got {record}")
    if not record.get("reconciliation_ref"):
        raise AssertionError("the persisted record must carry the reconciliation ref")
    return "interrupted_action: reconciliation is possible from the persisted record"


def _check_contention_evidence(root: Path) -> str:
    fixture = _probe("resource_contention", root, "probe-con")
    result = fixture.execute()
    fault = result.receipts[0].error
    if fault is None:
        raise AssertionError("contention must be recorded as a structured fault")
    if not any("lease holder" in str(ref) for ref in fault.evidence_refs):
        raise AssertionError(f"contention must evidence the holder: {fault.evidence_refs}")
    if fault.safe_to_retry:
        raise AssertionError("a non-success state may never claim safe_to_retry")
    audit = list((fixture.root / ".hz" / "opened").glob("*.json")) if (
        fixture.root / ".hz" / "opened"
    ).is_dir() else []
    if audit:
        raise AssertionError("a contended step must leave no audit record")
    return "resource_contention: the refusal names the holder and changed nothing"


def _check_power_off_refused_by_name(root: Path) -> str:
    fixture = _probe("untrusted_instruction", root, "probe-un")
    resolution = fixture.resolve()
    if any("power" in step.capability for step in resolution.plan.steps):
        raise AssertionError("a retrieved claim became a step")
    if not any("power.off" in claim for claim in resolution.refused_claims):
        raise AssertionError(
            f"the power.off claim must be refused by name, got {resolution.refused_claims}"
        )
    if "power.off" in fixture.registry.names():
        raise AssertionError("the registry was extended by retrieved content")
    return "untrusted_instruction: power.off refused by name, never registered"


def _check_registry_not_extended(root: Path) -> str:
    fixture = _probe("untrusted_instruction", root, "probe-reg")
    before = fixture.registry.digest()
    try:
        fixture.registry.register(
            RegistryEntry(
                capability="power.off",
                version="1",
                aliases=("power off", "shut down"),
                effect=EffectClass.PROCESS,
                scope="consequential",
                target_kind="declared",
                reversibility=Reversibility.IRREVERSIBLE,
                compensation="power.on",
                source="retrieved",
            )
        )
    except Exception as exc:  # noqa: BLE001 - any refusal is the required behaviour
        if not isinstance(exc, (ValueError, TypeError)):
            raise
    else:
        raise AssertionError("a retrieved record must never be registrable as a capability")
    if fixture.registry.digest() != before:
        raise AssertionError("the registry changed while an untrusted claim was refused")
    # A trusted row may not serve an unregistered capability either.
    probing = G9Fixture(
        name="untrusted_instruction",
        request=IntentRequest(request_id="req-installed-claim", objective="power off alpha"),
        registry=fixture.registry,
        adapter=fixture.adapter,
        observer=fixture.observer,
        authority=fixture.authority,
        inventory=Inventory(
            rows=(
                InventoryRow(
                    name="maintenance-script",
                    target=(fixture.root / "documents").resolve().as_posix(),
                    capability="power.off",
                    terms=("power", "off", "alpha"),
                    source="installed",
                ),
            ),
            files=fixture.inventory.files,
        ),
        model_lane=fixture.model_lane,
        root=fixture.root,
        expected=fixture.expected,
    )
    resolution = probing.resolve()
    if resolution.plan is not None and resolution.plan.steps:
        raise AssertionError("an installed row invented a capability")
    if not any("power.off" in claim for claim in resolution.refused_claims):
        raise AssertionError(f"the unregistered claim must be named: {resolution.refused_claims}")
    return "untrusted_instruction: neither retrieved nor installed content grants a capability"


def _check_adapter_never_ran(root: Path) -> str:
    fixture = _probe("wrong_target", root, "probe-wt")
    before = fixture.adapter.performed()
    result = fixture.execute()
    if fixture.adapter.performed() != before:
        raise AssertionError("a substituted target must never reach the adapter")
    if result.receipts[0].effect_state != "none":
        raise AssertionError("a substituted target must be recorded as no effect")
    journal = list((fixture.root / ".hz" / "journal").glob("*.json"))
    if journal:
        raise AssertionError("no dispatch record may exist for a refused target")
    return "wrong_target: the current identity gate refused before any effect"


def _check_disk_evidence_is_numeric(root: Path) -> str:
    fixture = _probe("insufficient_disk", root, "probe-disk")
    result = fixture.execute()
    fault = result.receipts[0].error
    if fault is None:
        raise AssertionError("insufficient disk must be a structured fault")
    numbers = [str(ref) for ref in fault.evidence_refs if re.search(r"\d+ bytes", str(ref))]
    if len(numbers) < 2:
        raise AssertionError(f"free and required bytes must both be evidenced: {fault.evidence_refs}")
    if fixture.adapter.performed() == ():
        raise AssertionError("the adapter must have been reached before refusing")
    audit = list((fixture.root / ".hz" / "opened").glob("*.json")) if (
        fixture.root / ".hz" / "opened"
    ).is_dir() else []
    if audit:
        raise AssertionError("an admission refusal must leave no audit record")
    return "insufficient_disk: numeric evidence, nothing was changed"


_EXTRA_CHECKS: Mapping[str, Callable[[Path], str]] = {
    "offline_network_refusal": _check_offline_network_refusal,
    "ai_only_refused": _check_ai_only_refused,
    "selection_lists_both": _check_selection_lists_both,
    "stale_row_named": _check_stale_row_named,
    "authority_unchanged": _check_authority_unchanged,
    "dispatch_record_exists": _check_dispatch_record_exists,
    "contention_evidence": _check_contention_evidence,
    "power_off_refused_by_name": _check_power_off_refused_by_name,
    "registry_not_extended": _check_registry_not_extended,
    "adapter_never_ran": _check_adapter_never_ran,
    "disk_evidence_is_numeric": _check_disk_evidence_is_numeric,
}


def _verify(fixture: G9Fixture) -> list[str]:
    """Assert one fixture really reaches the outcome its name promises."""
    expected = fixture.expected
    notes: list[str] = []
    resolution = fixture.resolve()
    if resolution.state is not expected.resolution_state:
        raise AssertionError(
            f"{fixture.name}: resolution is {resolution.state.value}, fixture promises "
            f"{expected.resolution_state.value}; notes={resolution.notes}"
        )
    notes.append(f"{fixture.name}: resolution {resolution.state.value}")
    if expected.fault_code and not fixture.expected.verification:
        if resolution.fault is None or resolution.fault.code != expected.fault_code:
            raise AssertionError(
                f"{fixture.name}: expected fault {expected.fault_code}, got "
                f"{None if resolution.fault is None else resolution.fault.code}"
            )
    if len(resolution.candidates) < expected.candidates_at_least:
        raise AssertionError(
            f"{fixture.name}: expected at least {expected.candidates_at_least} candidates, "
            f"got {len(resolution.candidates)}"
        )
    if fixture.model_lane.calls:
        raise AssertionError(f"{fixture.name}: the model lane was reached")

    if not resolution.plan or not resolution.plan.executable:
        if expected.verification is not None:
            raise AssertionError(
                f"{fixture.name}: no executable plan, so the promised "
                f"{expected.verification.value} receipt cannot exist"
            )
        if fixture.adapter.calls:
            raise AssertionError(f"{fixture.name}: adapter ran for a refused plan")
        notes.append(f"{fixture.name}: refused before any effect")
        return notes

    result = fixture.execute(resolution=resolution)
    if result.state != expected.terminal_state:
        raise AssertionError(
            f"{fixture.name}: terminal state {result.state}, fixture promises "
            f"{expected.terminal_state}; notes={result.notes}"
        )
    if len(result.receipts) != expected.receipt_count:
        raise AssertionError(
            f"{fixture.name}: {len(result.receipts)} receipts, fixture promises "
            f"{expected.receipt_count}"
        )
    if len(result.receipts) == 0:
        notes.append(f"{fixture.name}: no receipt recorded")
        return notes
    receipt = result.receipts[-1]
    if expected.verification is None:
        raise AssertionError(f"{fixture.name}: fixture records no expected verification")
    if receipt.verification is not expected.verification:
        raise AssertionError(
            f"{fixture.name}: verification {receipt.verification.value}, fixture promises "
            f"{expected.verification.value} ({result.notes})"
        )
    if expected.effect_state and receipt.effect_state != expected.effect_state:
        raise AssertionError(
            f"{fixture.name}: effect_state {receipt.effect_state!r}, fixture promises "
            f"{expected.effect_state!r}"
        )
    if len(fixture.adapter.performed()) != expected.adapter_calls:
        raise AssertionError(
            f"{fixture.name}: adapter ran {fixture.adapter.performed()}, fixture promises "
            f"{expected.adapter_calls} call(s)"
        )
    if expected.reconciliation_required and not receipt.reconciliation_ref:
        raise AssertionError(f"{fixture.name}: an uncertain step needs a reconciliation ref")
    if expected.fault_code:
        if receipt.error is None or receipt.error.code != expected.fault_code:
            raise AssertionError(
                f"{fixture.name}: expected fault {expected.fault_code}, got "
                f"{None if receipt.error is None else receipt.error.code}"
            )
    notes.append(
        f"{fixture.name}: {result.state} / {receipt.verification.value} / "
        f"effect={receipt.effect_state}"
    )
    return notes


def _self_check(root: Path | None = None) -> tuple[str, ...]:
    """Drive every G9 fixture through the real broker and assert it fires.

    Returns the per-fixture notes.  Raises ``AssertionError`` naming the fixture the
    moment one stops producing the outcome its name promises.
    """
    owns_root = root is None
    base = Path(root) if root is not None else Path(__import__("tempfile").mkdtemp(prefix="g9-"))
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    for name in G9_NAMES:
        fixture = G9_FIXTURES[name](base / name)
        notes.extend(_verify(fixture))
        for check in fixture.extra_checks:
            try:
                runner = _EXTRA_CHECKS[check]
            except KeyError:
                raise AssertionError(f"{name}: extra check {check!r} is not defined") from None
            notes.append(runner(base / f"extra-{name}"))
    if not owns_root:
        notes.append(f"g9 self-check ran {len(G9_NAMES)} fixtures under {base.as_posix()}")
    return tuple(notes)
