"""Bind HZ-065 to the **real** PyRe contracts, not a re-implementation of them.

``li/resources/pyre.py`` evaluates admission floors itself and reports
``pyre_import_status()``; it never calls PyRe's own decision function.  That leaves
HZ-065's wording — "heads/teams admitted **via PyRe measurement**" — unsatisfied even
when the tests are green, because the answer would be the same if PyRe were removed.

This module calls the actual library:

* ``pyre.host_admission.capture_host_admission`` / ``can_admit_host`` for admission,
* ``pyre.checkpoint.TaskCheckpointStore`` for checkpoint / exactly-once resume,
* ``pyre.reconciliation.classify_attempt`` for recovery classification,

and refuses to answer at all when the library is not importable.  Absent PyRe here
means ``NOT_CHECKED``, never an inferred pass and never a local stand-in verdict.

Location of the library on this estate (verified 2026-09-24):
``E:\\JE_Horizon\\pyre\\pyre-release-source\\src``, ``pyre.__version__ == '1.1.8'``,
schema strings ``pyre_host_admission_snapshot/v1`` and ``pyre_reconciliation/v1``.
Override with ``HERIZON_PYRE_SRC``; disable the real binding with
``HERIZON_PYRE_OFF=1`` for hermetic runs.
"""
from __future__ import annotations

import dataclasses
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.receipt import VerificationOutcome
from li.hz.values import canonical_digest

DEFAULT_PYRE_SRC = r"E:\JE_Horizon\pyre\pyre-release-source\src"
ADMISSION_CAPABILITY = "resources.admit"
CONTRACT_VERSION = "hz-pyre-contract/v1"

#: PyRe's own reason strings, kept verbatim on the wire.  A caller that wants to
#: distinguish capacity from authority reads these, not our prose.
PYRE_ADMIT_SCHEMA = "pyre_host_admission_snapshot/v1"
PYRE_RECONCILE_SCHEMA = "pyre_reconciliation/v1"

#: ``pyre.reconciliation.RecoveryClass`` -> what a Herizon receipt may say.
#: Anything not listed lands on ``UNCERTAIN``: an unmodelled recovery class is never
#: allowed to read as success.
_RECOVERY_TO_VERIFICATION: dict[str, VerificationOutcome] = {
    "completed": VerificationOutcome.PASS,
    "still_owned_running": VerificationOutcome.UNCERTAIN,
    "resumable": VerificationOutcome.UNCERTAIN,
    "retryable": VerificationOutcome.UNCERTAIN,
    "partial_manual_review": VerificationOutcome.PARTIAL,
    "cancelled": VerificationOutcome.FAIL,
    "orphan_or_foreign": VerificationOutcome.FAIL,
    "unknown": VerificationOutcome.UNCERTAIN,
}

#: Classes that name a foreign owner: authority, not capacity.  Per the estate ruling,
#: an authority refusal terminates and must not be retried by the caller.
_FOREIGN_CLASSES = frozenset({"orphan_or_foreign"})


class PyreUnavailable(RuntimeError):
    """Raised only when a caller demanded the real library and it is not there."""


@dataclass(frozen=True)
class PyrePresence:
    importable: bool
    version: str | None
    source_root: str | None
    reason: str
    modules: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return self.importable


def resolve_source_root() -> str | None:
    configured = os.environ.get("HERIZON_PYRE_SRC")
    if configured:
        return configured if os.path.isdir(configured) else None
    return DEFAULT_PYRE_SRC if os.path.isdir(DEFAULT_PYRE_SRC) else None


def _enabled() -> bool:
    return os.environ.get("HERIZON_PYRE_OFF", "").strip().lower() not in ("1", "true", "yes")


def _import(name: str) -> Any:
    root = resolve_source_root()
    if root and root not in sys.path:
        sys.path.insert(0, root)
    import importlib

    return importlib.import_module(name)


def pyre_presence() -> PyrePresence:
    """What is actually importable right now — recomputed, never remembered."""
    if not _enabled():
        return PyrePresence(False, None, None, "disabled by HERIZON_PYRE_OFF")
    root = resolve_source_root()
    if root is None:
        return PyrePresence(
            False, None, None, "no PyRe source root; set HERIZON_PYRE_SRC"
        )
    try:
        pyre = _import("pyre")
        host = _import("pyre.host_admission")
        checkpoint = _import("pyre.checkpoint")
        reconcile = _import("pyre.reconciliation")
    except Exception as exc:  # noqa: BLE001 - any import failure is the same verdict
        return PyrePresence(False, None, root, f"import failed: {type(exc).__name__}: {exc}")
    modules = tuple(
        sorted(
            name
            for name, mod in (
                ("host_admission", host),
                ("checkpoint", checkpoint),
                ("reconciliation", reconcile),
            )
            if all(hasattr(mod, attr) for attr in _REQUIRED[name])
        )
    )
    missing = [name for name in ("host_admission", "checkpoint", "reconciliation")
               if name not in modules]
    if missing:
        return PyrePresence(
            False, getattr(pyre, "__version__", None), root,
            "required symbols absent from " + ",".join(missing),
        )
    return PyrePresence(True, getattr(pyre, "__version__", None), root, "imported", modules)


_REQUIRED = {
    "host_admission": ("capture_host_admission", "can_admit_host"),
    "checkpoint": ("TaskCheckpointStore",),
    "reconciliation": ("classify_attempt", "ReconciliationInput"),
}


def _not_checked(why: str) -> CapabilityFault:
    return CapabilityFault(
        state=AvailabilityState.NOT_CHECKED,
        capability=ADMISSION_CAPABILITY,
        code="HZ_MEASUREMENT_ABSENT",
        reason=f"PyRe measurement unavailable: {why}",
        owner="HEZ",
        next_action="resource.attach_pyre",
        message="Admission was not checked, so no GPU or memory work is allowed to start.",
    )


@dataclass(frozen=True)
class AdmissionVerdict:
    """PyRe's answer, ours.  ``decided_by`` is the whole point of this module."""

    decided_by: str
    state: AvailabilityState
    reason_code: str
    reason_text: str
    snapshot: Mapping[str, Any] = field(default_factory=dict)
    snapshot_digest: str = ""
    failure_class: str = "capacity"
    transient: bool = False
    fault: CapabilityFault | None = None

    @property
    def allowed(self) -> bool:
        return self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)

    @property
    def may_launch_model(self) -> bool:
        return self.allowed

    @property
    def may_fall_through(self) -> bool:
        """§13: a capacity refusal may fall through; an authority refusal terminates.

        ``NOT_CHECKED`` is neither: nothing downstream may consume a result that was
        never produced, which is why this stays False when Pyre is absent.
        """
        return self.transient and self.state is AvailabilityState.UNAVAILABLE

    def to_public_dict(self) -> dict[str, object]:
        return {
            "contract": CONTRACT_VERSION,
            "decided_by": self.decided_by,
            "state": self.state.value,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
            "failure_class": self.failure_class,
            "transient": self.transient,
            "may_fall_through": self.may_fall_through,
            "snapshot_schema": self.snapshot.get("schema"),
            "observed_at": self.snapshot.get("observed_at"),
            "snapshot_digest": self.snapshot_digest,
            "allowed": self.allowed,
            "may_launch_model": self.may_launch_model,
            "fault": None if self.fault is None else self.fault.to_public_dict(),
        }


class HostAdmissionBridge:
    """Ask PyRe.  This module's reason for existing."""

    def __init__(self, *, require_pyre: bool = False) -> None:
        self._require = require_pyre
        self._presence = pyre_presence()
        self._host = None
        if self._presence.available:
            self._host = _import("pyre.host_admission")

    @property
    def presence(self) -> PyrePresence:
        return self._presence

    def snapshot(self, *, disk_path: str | None = None) -> Any:
        if self._host is None:
            raise PyreUnavailable(self._presence.reason)
        return self._host.capture_host_admission(disk_path=disk_path)

    def admit(
        self,
        *,
        ram_reservation_bytes: int = 0,
        disk_reservation_bytes: int = 0,
        commit_reservation_bytes: int = 0,
        ram_floor_bytes: int = 2 * 1024**3,
        disk_floor_bytes: int = 2 * 1024**3,
        commit_floor_bytes: int = 0,
        disk_path: str | None = None,
    ) -> AdmissionVerdict:
        if self._host is None:
            if self._require:
                raise PyreUnavailable(self._presence.reason)
            fault = _not_checked(self._presence.reason)
            return AdmissionVerdict(
                decided_by="absent",
                state=AvailabilityState.NOT_CHECKED,
                reason_code="HZ_MEASUREMENT_ABSENT",
                reason_text=self._presence.reason,
                transient=False,
                failure_class="unchecked",
                fault=fault,
            )
        for name, value in (
            ("ram_reservation_bytes", ram_reservation_bytes),
            ("disk_reservation_bytes", disk_reservation_bytes),
            ("commit_reservation_bytes", commit_reservation_bytes),
            ("ram_floor_bytes", ram_floor_bytes),
            ("disk_floor_bytes", disk_floor_bytes),
            ("commit_floor_bytes", commit_floor_bytes),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if disk_path is None and (disk_floor_bytes or disk_reservation_bytes):
            raise ValueError(
                "cannot demand headroom on an axis that was never measured: pass "
                "disk_path, or set disk_floor_bytes/disk_reservation_bytes to 0. "
                "PyRe reports free_disk_bytes=None without a path, and a None measured "
                "against a positive floor is a refusal that looks like a capacity answer."
            )

        snap = self._host.capture_host_admission(disk_path=disk_path)
        admitted, code = self._host.can_admit_host(
            snap,
            ram_floor_bytes=ram_floor_bytes,
            commit_floor_bytes=commit_floor_bytes,
            disk_floor_bytes=disk_floor_bytes,
            ram_reservation_bytes=ram_reservation_bytes,
            commit_reservation_bytes=commit_reservation_bytes,
            disk_reservation_bytes=disk_reservation_bytes,
        )
        payload = dataclasses.asdict(snap)
        digest = canonical_digest(payload)
        state = (
            AvailabilityState.AVAILABLE if admitted else AvailabilityState.UNAVAILABLE
        )
        fault = None
        if not admitted:
            fault = CapabilityFault(
                state=state,
                capability=ADMISSION_CAPABILITY,
                code="HZ_RESOURCE_" + str(code),
                reason=f"pyre.can_admit_host refused: {code}",
                owner="HEZ",
                next_action="resource.free_capacity",
                message="There is not enough headroom for that work right now.",
                evidence_refs=("pyre:snapshot:" + digest[:24],),
                # ``safe_to_retry`` stays False by the estate-wide rule: it means "the
                # same call may be re-issued unchanged", and no refusal promises that.
                # §13's terminal/transient split is carried instead by
                # ``failure_class`` on this verdict plus :attr:`AdmissionVerdict.transient`.
                safe_to_retry=False,
            )
        return AdmissionVerdict(
            decided_by="pyre.host_admission.can_admit_host@"
            + str(self._presence.version),
            state=state,
            reason_code=str(code),
            reason_text=str(code),
            snapshot=payload,
            snapshot_digest=digest,
            failure_class="capacity",
            transient=not admitted,
            fault=fault,
        )


@dataclass(frozen=True)
class RecoveryVerdict:
    decided_by: str
    recovery_class: str
    verification: VerificationOutcome
    terminal: bool
    foreign_owner: bool
    input_digest: str
    reason: str = ""

    def to_public_dict(self) -> dict[str, object]:
        return {
            "decided_by": self.decided_by,
            "schema": PYRE_RECONCILE_SCHEMA,
            "recovery_class": self.recovery_class,
            "verification": self.verification.value,
            "terminal": self.terminal,
            "foreign_owner": self.foreign_owner,
            "reason": self.reason,
            "input_digest": self.input_digest,
        }


class ReconciliationBridge:
    """Ask PyRe how an interrupted attempt should be classified."""

    def __init__(self, *, require_pyre: bool = False) -> None:
        self._presence = pyre_presence()
        self._module = None
        if self._presence.available:
            self._module = _import("pyre.reconciliation")
        elif require_pyre:
            raise PyreUnavailable(self._presence.reason)

    def classify(self, observations: Mapping[str, Any]) -> RecoveryVerdict:
        if self._module is None:
            return RecoveryVerdict(
                decided_by="absent",
                recovery_class="unchecked",
                # ``UNVERIFIED`` is the only honest rendering here: the classification
                # was not performed, which is not the same as a failed one.
                verification=VerificationOutcome.UNVERIFIED,
                terminal=False,
                foreign_owner=False,
                input_digest=canonical_digest(dict(observations)),
            )
        known = {f.name for f in dataclasses.fields(self._module.ReconciliationInput)}
        unexpected = set(observations) - known
        if unexpected:
            raise ValueError(
                f"unknown reconciliation observations: {sorted(unexpected)}; "
                f"PyRe accepts {sorted(known)}"
            )
        missing = known - set(observations)
        if missing:
            raise ValueError(
                f"every PyRe observation must be stated explicitly; missing {sorted(missing)}"
            )
        record = self._module.ReconciliationInput(**dict(observations))
        classification = self._module.classify_attempt(record)
        # ``classify_attempt`` returns a ``Classification`` wrapper:
        # ``.classification`` is the ``RecoveryClass`` member, ``.reason`` is PyRe's own
        # machine string, ``.evidence`` echoes the inputs, ``.schema`` is the version.
        member = getattr(classification, "classification", None)
        if member is None:
            raise ValueError(
                "pyre.classify_attempt returned no classification member; the upstream "
                "shape changed and this binding must be re-read, not guessed"
            )
        key = str(getattr(member, "value", member))
        pyre_reason = str(getattr(classification, "reason", "") or "")
        upstream_schema = str(getattr(classification, "schema", "") or "")
        if upstream_schema and upstream_schema != PYRE_RECONCILE_SCHEMA:
            raise ValueError(
                f"unexpected PyRe reconciliation schema {upstream_schema!r}; this "
                f"binding was written against {PYRE_RECONCILE_SCHEMA!r}"
            )
        verification = _RECOVERY_TO_VERIFICATION.get(key)
        if verification is None:
            # An unmodelled class from an upstream upgrade must not read as success.
            verification = VerificationOutcome.UNCERTAIN
        return RecoveryVerdict(
            decided_by="pyre.reconciliation.classify_attempt@" + str(self._presence.version),
            recovery_class=key,
            verification=verification,
            terminal=key in ("completed", "cancelled", "orphan_or_foreign"),
            foreign_owner=key in _FOREIGN_CLASSES,
            reason=pyre_reason,
            input_digest=canonical_digest(dict(observations)),
        )


class CheckpointBridge:
    """Real exactly-once checkpointing through ``pyre.checkpoint.TaskCheckpointStore``."""

    def __init__(self, root: str | os.PathLike, *, workload_identity: str, require: bool = False):
        self._presence = pyre_presence()
        self._root = root
        self._identity = workload_identity
        if not self._presence.available:
            if require:
                raise PyreUnavailable(self._presence.reason)
            self._store = None
        else:
            store_cls = _import("pyre.checkpoint").TaskCheckpointStore
            self._store = store_cls(root, workload_identity)

    @property
    def bound(self) -> bool:
        return self._store is not None

    def run_once(self, task_id: str, effect: Callable[[], Any]) -> tuple[Any, bool]:
        """Returns ``(value, ran)``.  A second call for the same id must not re-run."""
        if self._store is None:
            raise PyreUnavailable(self._presence.reason)
        calls = {"n": 0}

        def counted() -> Any:
            calls["n"] += 1
            return effect()

        value = self._store.run_once(task_id, counted)
        return value, calls["n"] > 0

    def pending(self, tasks, task_id: Callable[[Any], str]) -> list[Any]:
        if self._store is None:
            raise PyreUnavailable(self._presence.reason)
        return self._store.pending(tasks, task_id)

    def completed(self) -> set[str]:
        if self._store is None:
            raise PyreUnavailable(self._presence.reason)
        return set(self._store.completed_task_ids())
