"""HZ-070 clause 2 — a transactional update runner that falls back to the known-good state.

Stage -> apply -> verify -> commit, with **fallback to the prior known-good state on any
non-PASS step**.  Four rules, each enforced here and each with a discriminating negative
control in ``tests/hz/test_preview_recovery.py``:

* an interrupted apply leaves the destination **byte-identical** to pre-apply, proven with
  :func:`li.image.chain.digest_tree` (a name+bytes tree digest, so an mtime cannot mask a
  write);
* a commit **refuses when the current head digest is not the staged parent** -- enforced by
  handing the signed envelope to :meth:`li.image.chain.UpdateChain.apply_update` and treating
  its ``PARENT_NOT_HEAD`` observation as the authority, never by a second lineage check here;
* re-running a committed transaction is a **no-op that reports the stored result**, detected
  by content identity between the candidate manifest and the chain ledger, so the same bytes
  cannot produce a second effect;
* **user data newer than the staged preimage is never overwritten** -- the runner writes only
  inside a disposable sandbox's ``installed/`` tree, refuses to write a component whose
  journal moved while it was staged, and the post-commit rollback goes through
  :meth:`li.image.chain.UpdateChain.rollback_to_known_good` with
  ``protect_newer_user_data=True``, which is where that guard already lives.

Reuse, not replacement (ARCHITECTURE §12).  Nothing below is re-implemented from:

=========================  =========================================================
what this needs            who already owns it
=========================  =========================================================
head/parent lineage,       :mod:`li.image.chain` (HZ-051) -- ``UpdateManifest``,
known-good pointer,        ``UpdateChain.apply_update`` / ``rollback_to_known_good``,
rollback refusal           ``ChainObservation``, ``digest_tree``, ``UserDataState``
signed envelopes           :mod:`li.image.signing` (HZ-051)
durable per-component      :class:`li.baseline.rollback.RollbackLedger` (HZ-002); its
journal                    strictly monotonic sequence is the writer-collision detector
preimage retention and     ``build_rollback_manifest``, ``retain_payload``,
undo-with-the-guard        ``apply_component``, ``restore_component``.  The
                           ``HZ_ROLLBACK_NEWER_JOURNAL_ROW`` and
                           ``HZ_ROLLBACK_DESTINATION_NEWER`` refusals are *that
                           function's*, surfaced with their original
                           ``capability="hz.baseline.rollback"``
never write a live tree    :func:`li.baseline.rollback.assert_not_live_target` (HZ-002),
                           reached through
                           :func:`li.windows_lane.recovery.assert_disposable_root` (HZ-042)
nested-component refusal   ``NESTED_COMPONENT_CODE`` (HZ-042), which documents why HZ-002
                           cannot round-trip a nested retained-payload path
digest-verified byte       :class:`li.capabilities.file_checkpoint_vault.FileCheckpointVault`
store                      (create-new publish, digest verified on every read)
=========================  =========================================================

The staging record this module writes (``staged/<transaction_id>.json``) is **not a second
ledger**: one file per transaction, digest-bound to the stage output it describes, existing
only so an interrupted run can be resumed -- the same role
``li/capabilities/file_transaction_service.py``'s proposal serves.  Durable event history
stays in HZ-002's journal, durable update authority stays ``li/image/chain.py``'s ledger, and
the canonical task store stays ``li/work_store.py`` (ARCHITECTURE §7, "reuse one canonical
durable task store").

:class:`li.hz.receipt.VerificationOutcome` is imported here because this runner *observes an
effect* and must report a non-PASS honestly.  :mod:`li.preview.digital_twin` deliberately
does not import it -- a preview predicts, this verifies.

Stdlib only; Python 3.10 and 3.12.  No network, no installer, no VM, no reboot, and no write
outside a caller-supplied disposable sandbox.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from li.baseline.rollback import (
    ComponentManifest,
    RollbackLedger,
    RollbackManifest,
    RollbackRefused,
    apply_component,
    assert_not_live_target,
    build_rollback_manifest,
    digest_of_bytes,
    digest_of_file,
    refusal as baseline_refusal,
    retain_payload,
    restore_component,
)
from li.capabilities.file_checkpoint_vault import (
    MAX_CHECKPOINT_BYTES,
    FileCheckpointError,
    FileCheckpointVault,
)
from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState, CapabilityFault
from li.hz.receipt import VerificationOutcome
from li.hz.values import canonical_digest
from li.image.chain import (
    ARTIFACT_AXIS,
    ChainObservation,
    UpdateChain,
    UpdateManifest,
    UserDataState,
    digest_tree,
)
from li.image.signing import (
    KeyRing,
    SignedManifest,
    SigningKey,
    VerificationPolicy,
    sign_manifest,
)
from li.windows_lane.recovery import NESTED_COMPONENT_CODE, assert_disposable_root

__all__ = [
    "CHAIN_LEDGER_RELPATH",
    "COMPONENT_NAME_RE",
    "DESTINATION_ROOT_NAME",
    "InterruptedApply",
    "MANIFEST_RELPATH",
    "STAGE_STATES",
    "TRANSACTION_PHASES",
    "TRANSACTION_STEPS",
    "TRANSACTION_VERDICTS",
    "HZ002_BACKUP_SUFFIX",
    "StageRecord",
    "StagedUpdate",
    "StepReport",
    "TransactionRefused",
    "TransactionResult",
    "TransactionalUpdater",
    "UpdateSpec",
    "destination_digest",
    "digest_tree",
    "known_good_state",
    "load_stage_record",
    "stage_record_path",
    "write_component",
]

#: Verdicts a transaction may report.  ``NOT_CHECKED`` is in the set because an update whose
#: real acceptance needs installer media, a VM or a reboot is not made true by running it
#: through here; :meth:`TransactionResult.render` and the HZ-070 gate both say so.
TRANSACTION_VERDICTS: frozenset[str] = frozenset(
    {
        "COMMITTED",
        "FELL_BACK",
        "REFUSED",
        "RESTORE_INCOMPLETE",
        "ALREADY_COMMITTED",
        "NO_OP",
        "NOT_CHECKED",
    }
)

TRANSACTION_PHASES: tuple[str, ...] = ("staged", "applied", "verified", "committed", "fallback", "recover")

#: ``StageRecord.state`` values.  ``APPLIED_UNVERIFIED`` is the interrupted-apply window the
#: recovery path exists for.
STAGE_STATES: frozenset[str] = frozenset(
    {"STAGED", "APPLIED", "APPLIED_UNVERIFIED", "COMMITTED", "FELL_BACK", "REFUSED"}
)

#: The phases whose non-PASS outcome triggers the fallback.
TRANSACTION_STEPS: tuple[str, ...] = ("stage", "apply", "verify", "commit")

DESTINATION_ROOT_NAME = "installed"
JOURNAL_ROOT_NAME = "journal"
CHECKPOINT_ROOT_NAME = "checkpoints"
USER_DATA_ROOT_NAME = "userdata"
STAGED_ROOT_NAME = "staged"
CHAIN_DIR_NAME = "chain"
CHAIN_LEDGER_RELPATH = f"{CHAIN_DIR_NAME}/chain.json"
MANIFEST_RELPATH = f"{CHAIN_DIR_NAME}/rollback-manifest.json"

#: A component is one flat file name.  ``li/windows_lane/recovery.py`` refuses the same
#: shape and records why: HZ-002 writes and reads a nested component's retained payload at
#: two different paths, so its restore could only ever refuse.
COMPONENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]{0,63}$")
_ABSENT_DIGEST = digest_of_bytes(b"")


class TransactionRefused(RuntimeError):
    """A transaction step that cannot proceed.  Carries the structured refusal."""

    def __init__(self, fault: CapabilityFault) -> None:
        super().__init__(f"{fault.code}: {fault.reason}")
        self.fault = fault


class InterruptedApply(RuntimeError):
    """The apply phase stopped mid-write.

    Raised through the injectable ``crash_after`` seam so a test can prove the destination
    comes back byte-identical without a real power loss.  A genuine loss mid-``write()`` is a
    different claim -- no Python code runs -- and is closed only on real media, so
    :meth:`TransactionalUpdater.recover_interrupted` handles the *recorded* window and the
    gate leaves the physical case ``NOT_CHECKED``.
    """

    def __init__(self, transaction_id: str, applied: Sequence[str]) -> None:
        self.transaction_id = transaction_id
        self.applied = tuple(applied)
        super().__init__(f"apply interrupted for {transaction_id} after {list(self.applied)}")


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _note_for(spec: "UpdateSpec") -> str:
    """The manifest note that carries the idempotency key.

    ``li/image/chain.py``'s ``UpdateManifest`` has no transaction field, so the key rides in
    its free-text ``notes`` slot -- always terminated by ``;`` so a ledger search for
    ``txn=txn-1;`` cannot match ``txn=txn-12;``.
    """
    tail = f" {spec.notes}" if spec.notes else ""
    return f"txn={spec.transaction_id};{tail}"[:200]


def _refusal(code: str, reason: str, next_action: str, evidence: Sequence[str] = ()) -> CapabilityFault:
    """Build a refusal with HZ-002's own factory, namespaced to this module.

    The code is this lane's so a report can tell which layer said no; when the refusal is
    HZ-002's the original object is surfaced untouched instead of re-labelled (see
    :meth:`TransactionalUpdater.fallback`).
    """
    fault = baseline_refusal(
        code,
        reason[:400],
        next_action,
        tuple(str(item) for item in evidence)[:6],
    )
    if fault.state.value not in NON_SUCCESS_STATES:
        raise AssertionError(f"{code} must be a non-success state")
    return fault


def _component_name(name: object) -> str:
    text = str(name)
    if "/" in text or "\\" in text:
        raise TransactionRefused(
            _refusal(
                NESTED_COMPONENT_CODE,
                f"component {text!r} names a nested path; the HZ-002 rollback writes and "
                "reads its retained payload at different locations for such a name, so a "
                "restore of it could only ever refuse",
                "transaction.use_flat_component",
                (text,),
            )
        )
    if not COMPONENT_NAME_RE.fullmatch(text):
        raise TransactionRefused(
            _refusal(
                "HZ_TXN_COMPONENT_NAME",
                f"component name {text!r} does not match {COMPONENT_NAME_RE.pattern}",
                "transaction.rename_component",
                (text,),
            )
        )
    return text


# --------------------------------------------------------------------------- #
# what is being applied
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class UpdateSpec:
    """One declared update: a transaction, a version, and the exact bytes it writes."""

    transaction_id: str
    name: str
    version: int
    files: Mapping[str, bytes]
    schema_version: int = 1
    known_good: bool = True
    channel: str = "developer"
    notes: str = ""

    def __post_init__(self) -> None:
        if not _ID_RE.fullmatch(str(self.transaction_id)):
            raise ValueError(
                "transaction_id must match [a-z0-9][a-z0-9._-]{0,63}; it also has to "
                "satisfy li/capabilities/file_checkpoint_vault's identity rule"
            )
        if not _NAME_RE.fullmatch(str(self.name)):
            raise ValueError("name must satisfy li/image/chain's manifest name rule")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("version must be an int >= 1 (chain monotonicity)")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version < 1
        ):
            raise ValueError("schema_version must be an int >= 1")
        if not self.files:
            raise ValueError("an update with no files applies nothing; refuse the transaction")
        for name, payload in self.files.items():
            _component_name(name)
            if not isinstance(payload, bytes):
                raise ValueError(f"{name}: payload must be bytes, not {type(payload).__name__}")
            if len(payload) > MAX_CHECKPOINT_BYTES:
                raise ValueError(
                    f"{name}: {len(payload)} bytes exceeds the existing checkpoint vault's "
                    f"MAX_CHECKPOINT_BYTES ({MAX_CHECKPOINT_BYTES}); this runner keeps its "
                    "preimage there rather than inventing a second store, so the payload is "
                    "refused rather than journaled loosely"
                )
        object.__setattr__(self, "files", dict(sorted(self.files.items())))

    @property
    def artifact_digest(self) -> str:
        """Digest of the exact bytes this update writes, path for path.

        Bound into the signed manifest, so ``artifact_digest`` means "these bytes", not "a
        build carrying this name".
        """
        return canonical_digest(
            [[name, digest_of_bytes(payload), len(payload)] for name, payload in sorted(self.files.items())]
        )

    def payload_digest(self, component: str) -> str:
        return digest_of_bytes(self.files[component])

    def to_public_dict(self) -> dict[str, object]:
        return {
            "transaction_id": self.transaction_id,
            "name": self.name,
            "version": self.version,
            "artifact_digest": self.artifact_digest,
            "schema_version": self.schema_version,
            "known_good": self.known_good,
            "channel": self.channel,
            "notes": self.notes,
            "files": [[name, digest_of_bytes(payload), len(payload)] for name, payload in sorted(self.files.items())],
        }


@dataclass(frozen=True)
class Preimage:
    """What was at one destination before this transaction touched it."""

    component: str
    present: bool
    digest: str
    size_bytes: int
    storage_ref: str = ""
    journal_head: int = 0

    def __post_init__(self) -> None:
        if not str(self.component).strip():
            raise ValueError("component is required")
        if not self.present and self.digest != _ABSENT_DIGEST:
            raise ValueError("an absent preimage must carry the empty-bytes digest")
        if self.present and not self.digest.startswith("sha256:"):
            raise ValueError("a preimage digest must be sha256:<hex>")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "component": self.component,
            "present": self.present,
            "digest": self.digest,
            "size_bytes": self.size_bytes,
            "storage_ref": self.storage_ref or "NOT_RETAINED",
            "journal_head": self.journal_head,
        }


@dataclass(frozen=True)
class StagedUpdate:
    """The stage phase's output: what will be written, onto what, under which parent."""

    transaction_id: str
    parent_digest: str
    manifest_digest: str
    artifact_digest: str
    version: int
    name: str
    recorded_at: str
    destination_tree_before: str
    user_data_digest_before: str
    envelope: Mapping[str, object] = field(default_factory=dict)
    preimages: tuple[Preimage, ...] = ()
    payload_digests: Mapping[str, str] = field(default_factory=dict)
    replay: bool = False

    def __post_init__(self) -> None:
        if not _ID_RE.fullmatch(str(self.transaction_id)):
            raise ValueError("transaction_id is invalid")
        if self.replay and self.preimages:
            raise ValueError("a replay stages no preimage: it must describe no new effect")
        for preimage in self.preimages:
            if preimage.component not in self.payload_digests:
                raise ValueError(f"{preimage.component}: a staged payload digest must be recorded")

    def preimage(self, component: str) -> Preimage:
        for preimage in self.preimages:
            if preimage.component == component:
                return preimage
        raise LookupError(f"{component} is not in the staged preimage set")

    def component_digests(self) -> dict[str, str]:
        """Each staged destination's name paired with the digest it must come back to.

        The per-component form of the byte-identity claim, so a test can assert "every file
        holds its preimage digest" without reading a tree digest that HZ-002's own audit
        copies also contribute to.
        """
        return {preimage.component: preimage.digest for preimage in self.preimages}

    def to_public_dict(self) -> dict[str, object]:
        return {
            "transaction_id": self.transaction_id,
            "parent_digest": self.parent_digest,
            "manifest_digest": self.manifest_digest,
            "artifact_digest": self.artifact_digest,
            "envelope_digest": canonical_digest(dict(self.envelope)) if self.envelope else "NOT_SIGNED",
            "version": self.version,
            "name": self.name,
            "recorded_at": self.recorded_at,
            "preimages": [preimage.to_public_dict() for preimage in self.preimages],
            "payload_digests": dict(sorted(self.payload_digests.items())),
            "destination_tree_before": self.destination_tree_before,
            "user_data_digest_before": self.user_data_digest_before,
            "replay": self.replay,
        }


@dataclass(frozen=True)
class StageRecord:
    """The one-transaction staging record, so an interrupted run can be resumed.

    Not a journal: one file per transaction, digest-bound to the stage output it describes,
    refused on load if any byte of it was edited.
    """

    schema_version: int
    transaction_id: str
    state: str
    staged: Mapping[str, object]
    phases: tuple[str, ...]
    result: Mapping[str, object] | None
    updated_at: str

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("schema_version must be 1")
        if self.state not in STAGE_STATES:
            raise ValueError(f"state must be one of {sorted(STAGE_STATES)}")
        if not _ID_RE.fullmatch(str(self.transaction_id)):
            raise ValueError("transaction_id is invalid")
        if type(self.phases) is not tuple or any(phase not in TRANSACTION_PHASES for phase in self.phases):
            raise ValueError("phases must be a tuple of known phases")

    @property
    def record_digest(self) -> str:
        return canonical_digest(
            {
                "schema_version": self.schema_version,
                "transaction_id": self.transaction_id,
                "state": self.state,
                "staged": dict(self.staged),
                "phases": list(self.phases),
                "result": dict(self.result) if self.result else None,
                "updated_at": self.updated_at,
            }
        )

    def to_json_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "transaction_id": self.transaction_id,
            "state": self.state,
            "staged": dict(self.staged),
            "phases": list(self.phases),
            "result": dict(self.result) if self.result else None,
            "updated_at": self.updated_at,
            "record_digest": self.record_digest,
        }

    @classmethod
    def from_json_dict(cls, blob: Mapping[str, object]) -> "StageRecord":
        row = dict(blob)
        declared = str(row.pop("record_digest", ""))
        record = cls(
            schema_version=int(row["schema_version"]),  # type: ignore[arg-type]
            transaction_id=str(row["transaction_id"]),
            state=str(row["state"]),
            staged=dict(row.get("staged") or {}),  # type: ignore[arg-type]
            phases=tuple(str(phase) for phase in list(row.get("phases") or [])),
            result=dict(row["result"]) if isinstance(row.get("result"), Mapping) else None,
            updated_at=str(row["updated_at"]),
        )
        if declared != record.record_digest:
            raise TransactionRefused(
                _refusal(
                    "HZ_TXN_STAGE_TAMPERED",
                    f"the staging record declares {declared!r} but its content re-derives to "
                    f"{record.record_digest}; an edited stage record is not trusted",
                    "transaction.restage",
                    (record.transaction_id,),
                )
            )
        return record


def stage_record_path(sandbox: Path | str, transaction_id: str) -> Path:
    return Path(sandbox) / STAGED_ROOT_NAME / f"{transaction_id}.json"


def load_stage_record(sandbox: Path | str, transaction_id: str) -> StageRecord:
    path = stage_record_path(sandbox, transaction_id)
    if not path.is_file():
        raise TransactionRefused(
            _refusal(
                "HZ_TXN_NO_STAGE_RECORD",
                f"no staging record for {transaction_id} at {path}",
                "transaction.stage",
                (str(path),),
            )
        )
    return StageRecord.from_json_dict(json.loads(path.read_text(encoding="utf-8")))


def write_component(destination: Path, payload: bytes) -> str:
    """Write one component's bytes and return the observed digest.

    A plain write, not a staged rename: the durability claimed here is the *rollback* (the
    preimage is retained and journaled by HZ-002 before anything is written), not an
    atomic-replace guarantee.  Whether a half-flushed partition write survives a power loss is
    :data:`ARTIFACT_AXIS` and stays ``NOT_CHECKED``.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(payload)
    observed = digest_of_file(destination)
    if observed != digest_of_bytes(payload):
        raise AssertionError(f"{destination} holds {observed}, not the written {digest_of_bytes(payload)}")
    return observed


def known_good_state(root: Path | str, *, schema_version: int = 1) -> UserDataState:
    """Observe a user-data tree for the chain, using the chain's own observer."""
    return UserDataState(digest=digest_tree(root), schema_version=schema_version, observed_at=_now_utc())


#: ``li/baseline/rollback.restore_component`` leaves ``<destination>.before-rollback`` beside
#: the file it puts back.  It is HZ-002's audit copy, not part of the installed state, so a
#: "the destination is byte-identical to pre-apply" measurement has to look through it --
#: otherwise the guard that proves the restore would be falsified by the restore's own
#: bookkeeping.  Only this suffix is skipped; nothing else is filtered, so a real write cannot
#: hide behind the rule.
HZ002_BACKUP_SUFFIX = ".before-rollback"


def destination_digest(root: Path | str) -> str:
    """Digest of an installed tree, ignoring HZ-002's ``.before-rollback`` audit copies.

    Same primitives as :func:`li.image.chain.digest_tree` -- per-file SHA-256 over relative
    names, no mtimes -- so the two measurements are comparable; the only difference is the one
    documented suffix above.
    """
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"destination root is not a directory: {base}")
    rows: list[tuple[str, str]] = []
    for candidate in sorted(base.rglob("*")):
        if not candidate.is_file() or candidate.name.endswith(HZ002_BACKUP_SUFFIX):
            continue
        rows.append((candidate.relative_to(base).as_posix(), digest_of_file(candidate)))
    return canonical_digest(rows)


# --------------------------------------------------------------------------- #
# the outcome
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class StepReport:
    """One phase's truth.  ``outcome`` is an observation, never an intent."""

    phase: str
    outcome: str
    detail: str = ""
    fault: CapabilityFault | None = None

    def __post_init__(self) -> None:
        if self.phase not in TRANSACTION_STEPS + ("fallback", "recover"):
            raise ValueError(f"phase must be one of {TRANSACTION_STEPS + ('fallback', 'recover')}")
        allowed = {member.value for member in VerificationOutcome} | {"REFUSED"}
        if self.outcome not in allowed:
            raise ValueError(f"outcome must be one of {sorted(allowed)}")
        if self.outcome != VerificationOutcome.PASS.value and self.fault is None:
            raise ValueError("a non-PASS phase must name what went wrong")
        if self.outcome == VerificationOutcome.PASS.value and self.fault is not None:
            raise ValueError("a PASS phase cannot carry a refusal")
        if self.fault is not None and self.fault.state.value not in NON_SUCCESS_STATES:
            raise ValueError("a refusal must be in a non-success state")

    @property
    def passed(self) -> bool:
        return self.outcome == VerificationOutcome.PASS.value

    def to_public_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "outcome": self.outcome,
            "detail": self.detail[:300],
            "fault": None if self.fault is None else self.fault.to_public_dict(),
        }


@dataclass(frozen=True)
class TransactionResult:
    """What one transaction did, and what the destination looks like afterwards."""

    transaction_id: str
    verdict: str
    steps: tuple[StepReport, ...]
    staged: Mapping[str, object]
    applied: bool
    destination_tree_before: str
    destination_tree_after: str
    destination_restored: bool
    user_data_before: str
    user_data_after: str
    user_data_preserved: bool
    chain_head_before: str
    chain_head_after: str
    journal_rows: Mapping[str, int]
    faults: tuple[CapabilityFault, ...] = ()
    stored_result: Mapping[str, object] | None = None
    boundary: Mapping[str, str] = field(default_factory=lambda: ARTIFACT_AXIS)

    def __post_init__(self) -> None:
        if self.verdict not in TRANSACTION_VERDICTS:
            raise ValueError(f"verdict must be one of {sorted(TRANSACTION_VERDICTS)}")
        if type(self.applied) is not bool:
            raise ValueError("applied must be bool")
        measured_restore = self.destination_tree_before == self.destination_tree_after
        if self.destination_restored is not measured_restore:
            raise ValueError(
                "destination_restored must equal the comparison of the two tree digests; it "
                "may not be asserted independently of the measurement"
            )
        measured_user_data = self.user_data_before == self.user_data_after
        if self.user_data_preserved is not measured_user_data:
            raise ValueError(
                "user_data_preserved must equal the comparison of the two user-data digests"
            )
        if type(self.steps) is not tuple or any(not isinstance(step, StepReport) for step in self.steps):
            raise ValueError("steps must be a tuple of StepReport")
        if not isinstance(self.boundary, Mapping) or self.boundary.get("state") != AvailabilityState.NOT_CHECKED.value:
            raise ValueError("a transaction result must carry the artifact axis")
        if self.verdict == "COMMITTED":
            if not self.applied:
                raise ValueError("a committed transaction that wrote nothing applied no effect")
            if self.chain_head_after == self.chain_head_before:
                raise ValueError("a committed transaction moved no head; that is not a commit")
            if not self.user_data_preserved:
                raise ValueError("a commit may not move the software underneath newer user data")
            if any(not step.passed for step in self.steps):
                raise ValueError("COMMITTED with a non-PASS phase is a lie")
        elif self.verdict == "FELL_BACK":
            if not self.applied:
                raise ValueError("FELL_BACK without having applied bytes describes no event")
            if not self.destination_restored:
                raise ValueError("FELL_BACK while the destination differs from pre-apply did not fall back")
            if self.chain_head_after != self.chain_head_before:
                raise ValueError("a fallback may not move the chain head")
        elif self.verdict == "RESTORE_INCOMPLETE":
            if self.destination_restored:
                raise ValueError("a complete restore is FELL_BACK, not RESTORE_INCOMPLETE")
            if not self.faults:
                raise ValueError("an incomplete restore must name the refusal that blocked it")
            if self.chain_head_after != self.chain_head_before:
                raise ValueError("an incomplete restore may not move the chain head either")
        elif self.verdict == "REFUSED":
            if self.applied or not self.destination_restored:
                raise ValueError("a refused transaction attempted nothing and changed nothing")
            if not self.faults:
                raise ValueError("REFUSED requires the structured refusal that caused it")
            if self.chain_head_after != self.chain_head_before:
                raise ValueError("a refusal may not move the chain head")
        elif self.verdict == "ALREADY_COMMITTED":
            if self.applied or not self.destination_restored:
                raise ValueError("a replay applied bytes; it must report the stored result only")
            if self.stored_result is None:
                raise ValueError("a replay must report the stored result it is returning")
            if self.chain_head_after != self.chain_head_before:
                raise ValueError("a replay may not move the chain head")
        elif self.verdict == "NO_OP":
            if self.applied or not self.destination_restored:
                raise ValueError("a no-op changed nothing")

    @property
    def fell_back(self) -> bool:
        return self.verdict == "FELL_BACK"

    @property
    def non_pass_phases(self) -> tuple[str, ...]:
        return tuple(step.phase for step in self.steps if not step.passed)

    @property
    def refusal_codes(self) -> tuple[str, ...]:
        return tuple(fault.code for fault in self.faults)

    @property
    def result_digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": "HZ-070 transactional update fallback",
            "transaction_id": self.transaction_id,
            "verdict": self.verdict,
            "steps": [step.to_public_dict() for step in self.steps],
            "staged": dict(self.staged),
            "applied": self.applied,
            "destination_tree_before": self.destination_tree_before,
            "destination_tree_after": self.destination_tree_after,
            "destination_restored": self.destination_restored,
            "user_data_before": self.user_data_before,
            "user_data_after": self.user_data_after,
            "user_data_preserved": self.user_data_preserved,
            "chain_head_before": self.chain_head_before,
            "chain_head_after": self.chain_head_after,
            "journal_rows": dict(sorted(self.journal_rows.items())),
            "faults": [fault.to_public_dict() for fault in self.faults],
            "stored_result": dict(self.stored_result) if self.stored_result else None,
            "boundary": dict(self.boundary),
        }

    def render(self) -> str:
        lines = [
            f"HZ-070 transaction {self.transaction_id}: {self.verdict} "
            f"(destination_restored={self.destination_restored}, "
            f"user_data_preserved={self.user_data_preserved})"
        ]
        for step in self.steps:
            detail = "" if step.fault is None else f" [{step.fault.code}]"
            lines.append(f"  {step.phase:<8} {step.outcome}{detail}: {step.detail[:120]}")
        lines.append(f"  boundary: {str(self.boundary.get('reason'))[:140]}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# the runner
# --------------------------------------------------------------------------- #


class TransactionalUpdater:
    """One sandbox, one signed chain, many transactions, always falling back.

    Construction is the safety boundary: :func:`li.windows_lane.recovery.assert_disposable_root`
    refuses a sandbox that is the installed package, a live operator tree, or anything carrying
    a protected segment (``state``, ``workspaces``, ``logs``, ``results``), so no call on this
    object can reach operator data even by accident.
    """

    def __init__(
        self,
        *,
        sandbox: Path | str,
        chain: UpdateChain,
        key: SigningKey,
        ring: KeyRing,
        policy: VerificationPolicy | None = None,
        actor: str = "installer",
        vault: FileCheckpointVault | None = None,
        user_data_root: Path | str | None = None,
        crash_after: int | None = None,
        observer: Callable[[str, Path], VerificationOutcome] | None = None,
    ) -> None:
        self.sandbox = assert_disposable_root(sandbox)
        if not isinstance(chain, UpdateChain):
            raise ValueError("chain must be li.image.chain.UpdateChain")
        if not isinstance(key, SigningKey) or not isinstance(ring, KeyRing):
            raise ValueError("a transaction needs a signing key and a key ring")
        if not str(actor).strip():
            raise ValueError("actor names the journal writer")
        if crash_after is not None and (isinstance(crash_after, bool) or not isinstance(crash_after, int) or crash_after < 1):
            raise ValueError("crash_after must be None or an int >= 1")
        self.chain = chain
        self.key = key
        self.ring = ring
        self.policy = policy or VerificationPolicy()
        self.actor = actor
        self.crash_after = crash_after
        self.user_data_root = Path(user_data_root) if user_data_root else self.sandbox / USER_DATA_ROOT_NAME
        self.vault = vault if vault is not None else FileCheckpointVault(self.sandbox / CHECKPOINT_ROOT_NAME)
        if self.vault.root != (self.sandbox / CHECKPOINT_ROOT_NAME).resolve():
            raise ValueError(
                "the checkpoint vault must live inside the disposable sandbox; a vault "
                "elsewhere is not this transaction's to use"
            )
        self._observer = observer
        self._manifest: RollbackManifest | None = None

    # -- paths --------------------------------------------------------------- #
    @property
    def destination_root(self) -> Path:
        return self.sandbox / DESTINATION_ROOT_NAME

    @property
    def journal_root(self) -> Path:
        return self.sandbox / JOURNAL_ROOT_NAME

    @property
    def chain_ledger_path(self) -> Path:
        return self.sandbox / CHAIN_LEDGER_RELPATH

    def destination_for(self, component: str) -> Path:
        name = _component_name(component)
        target = (self.destination_root / name).resolve()
        root = self.destination_root.resolve()
        if target != root and root not in target.parents:
            raise TransactionRefused(
                _refusal(
                    "HZ_TXN_DESTINATION_ESCAPE",
                    f"{component} resolves outside {root}",
                    "transaction.reject",
                    (str(target),),
                )
            )
        fault = assert_not_live_target(target)
        if fault is not None:
            raise TransactionRefused(fault)
        return target

    def journal_for(self, component: str) -> Path:
        return self.journal_root / f"{_component_name(component)}.jsonl"

    def journal_rows(self, component: str) -> int:
        return RollbackLedger(self.journal_for(component)).row_count

    @property
    def rollback_manifest(self) -> RollbackManifest:
        """The HZ-002 manifest this sandbox's preimages live in.

        Public because :class:`li.preview.recovery.RecoveryBoundary` takes exactly that
        manifest: the recovery boundary and the transaction runner share one preimage store
        rather than each keeping its own.
        """
        return self._manifest_or_raise()

    # -- phase 1: stage ------------------------------------------------------ #
    def stage(self, spec: UpdateSpec) -> StagedUpdate:
        """Record the preimage, sign the candidate, bind it to the current head.

        Nothing here changes the destination tree: HZ-002's baseline recording writes bytes
        that are already there, and the preimage copies go to the vault.  The signed envelope
        is produced now and consumed at commit, so what commits is what was staged rather than
        a later re-read of a mutable directory.
        """
        if not isinstance(spec, UpdateSpec):
            raise ValueError("spec must be an UpdateSpec")
        head_before = self.chain.head_digest
        tree_before = self._destination_tree_digest()
        user_data_before = self._user_data_digest()
        candidate = self._candidate_manifest(spec, head_before)
        replay = self._already_committed_for(spec, tree_before, user_data_before)
        if replay is not None:
            return replay

        rollback_manifest = self._baseline_manifest(spec, candidate)
        envelope = sign_manifest(
            candidate.to_payload(), self.key, channel=candidate.channel, signed_at=self.policy.now
        )
        preimages: list[Preimage] = []
        payload_digests: dict[str, str] = {}
        for name in sorted(spec.files):
            destination = self.destination_for(name)
            present = destination.is_file()
            payload = destination.read_bytes() if present else b""
            digest = digest_of_bytes(payload)
            if present and digest != rollback_manifest.component(name).payload_digest:
                raise AssertionError(
                    f"{name}: HZ-002 recorded {rollback_manifest.component(name).payload_digest} "
                    f"for bytes digest {digest}"
                )
            storage_ref, verified = self.vault.store(
                transaction_id=spec.transaction_id,
                checkpoint_id=f"preimage:{name}",
                content=payload,
                expected_sha256=digest.split(":", 1)[1],
                expected_bytes=len(payload),
            )
            if "sha256:" + verified != digest:
                raise AssertionError("the vault verified a digest it did not store")
            self.vault.store(
                transaction_id=spec.transaction_id,
                checkpoint_id=f"staged:{name}",
                content=spec.files[name],
                expected_sha256=spec.payload_digest(name).split(":", 1)[1],
                expected_bytes=len(spec.files[name]),
            )
            payload_digests[name] = spec.payload_digest(name)
            preimages.append(
                Preimage(
                    component=name,
                    present=present,
                    digest=digest,
                    size_bytes=len(payload),
                    storage_ref=storage_ref,
                    journal_head=RollbackLedger(self.journal_for(name)).row_count,
                )
            )
        staged = StagedUpdate(
            transaction_id=spec.transaction_id,
            parent_digest=head_before,
            manifest_digest=candidate.digest(),
            artifact_digest=spec.artifact_digest,
            version=candidate.version,
            name=candidate.name,
            recorded_at=self.policy.now,
            destination_tree_before=tree_before,
            user_data_digest_before=user_data_before,
            envelope=envelope.to_dict(),
            preimages=tuple(preimages),
            payload_digests=payload_digests,
        )
        self._write_stage_record(
            StageRecord(
                schema_version=1,
                transaction_id=spec.transaction_id,
                state="STAGED",
                staged=staged.to_public_dict(),
                phases=("staged",),
                result=None,
                updated_at=self.policy.now,
            )
        )
        if self.chain.head_digest != head_before:
            raise AssertionError("staging moved the chain head; only commit may do that")
        return staged

    def _candidate_manifest(self, spec: UpdateSpec, head: str) -> UpdateManifest:
        """The signed candidate.  Lineage is declared, and only ``chain.py`` can accept it.

        The transaction id is carried in ``notes`` with a terminating ``;`` so the ledger can
        be searched by id without a substring collision (``txn-1`` must not match ``txn-12``).
        """
        return UpdateManifest(
            version=spec.version,
            name=spec.name,
            predecessor_digest=head,
            artifact_digest=spec.artifact_digest,
            schema_version=spec.schema_version,
            channel=spec.channel,
            issued_at=self.policy.now,
            known_good=spec.known_good,
            notes=_note_for(spec),
        )

    def _already_committed_for(
        self,
        spec: UpdateSpec,
        tree: str,
        user_data: str,
    ) -> "StagedUpdate|None":
        """The ledger already holds this transaction's bytes, so it already happened.

        Matched on the idempotency key the manifest carries plus the artifact digest, not on
        position in the chain: re-running a committed transaction must report the stored result,
        and the same key carrying *different* bytes is a conflict, not a replay (§3: "same key,
        different payload" is refused, never silently re-run).
        """
        marker = f"txn={spec.transaction_id};"
        for entry in self.chain.entries:
            if entry.rolled_back or not entry.manifest.notes.startswith(marker):
                continue
            if entry.manifest.artifact_digest != spec.artifact_digest:
                raise TransactionRefused(
                    _refusal(
                        "HZ_TXN_IDEMPOTENCY_CONFLICT",
                        f"transaction {spec.transaction_id} is already committed with artifact "
                        f"{entry.manifest.artifact_digest}; the same key with different bytes "
                        f"({spec.artifact_digest}) is a conflict, not a retry",
                        "transaction.new_id",
                        (entry.manifest.digest(),),
                    )
                )
            return StagedUpdate(
                transaction_id=spec.transaction_id,
                parent_digest=entry.manifest.predecessor_digest,
                manifest_digest=entry.manifest.digest(),
                artifact_digest=spec.artifact_digest,
                version=entry.manifest.version,
                name=entry.manifest.name,
                recorded_at=entry.applied_at,
                destination_tree_before=tree,
                user_data_digest_before=user_data,
                envelope=entry.envelope,
                payload_digests={name: spec.payload_digest(name) for name in sorted(spec.files)},
                replay=True,
            )
        return None

    def _baseline_manifest(self, spec: UpdateSpec, candidate: UpdateManifest) -> RollbackManifest:
        """HZ-002's manifest for the pre-change bytes of every present component.

        First transaction in a sandbox: built by :func:`build_rollback_manifest`, which journals
        sequence 1 and retains each payload.  Later transactions: re-derived from that persisted
        manifest with :func:`dataclasses.replace`, so ``destination`` and ``journal`` stay
        HZ-002's own strings, with each digest recomputed from the bytes now on disk and the
        retained payload re-recorded through HZ-002's public :func:`retain_payload` -- which
        refuses bytes that do not match what it is told to keep.
        """
        present = sorted(name for name in spec.files if self.destination_for(name).is_file())
        persisted = self._load_manifest_or_none()
        if persisted is None:
            built = build_rollback_manifest(
                self.sandbox,
                components={name: self.destination_for(name).read_bytes() for name in present},
                owners={name: self.actor for name in present},
                package_identity=candidate.name,
                actor=self.actor,
            )
            self._persist_manifest(built)
            return built
        rows: list[ComponentManifest] = []
        for name in present:
            destination = self.destination_for(name)
            payload = destination.read_bytes()
            existing = persisted.component(name)
            base = existing or _synthetic_entry(destination, self.journal_for(name), self.actor)
            rows.append(
                replace(
                    base,
                    component=name,
                    payload_digest=digest_of_bytes(payload),
                    payload_size=len(payload),
                    owner=self.actor,
                    destination=str(destination),
                    journal=str(self.journal_for(name)),
                )
            )
        rebuilt = replace(
            persisted,
            components=tuple(rows),
            package_identity=candidate.name,
            recorded_at=_now_utc(),
        )
        for row in rows:
            retain_payload(rebuilt, row.component, self.destination_for(row.component).read_bytes())
        self._persist_manifest(rebuilt)
        return rebuilt

    def _manifest_path(self) -> Path:
        return self.sandbox / MANIFEST_RELPATH

    def _persist_manifest(self, manifest: RollbackManifest) -> None:
        path = self._manifest_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "root": manifest.root,
                    "package_identity": manifest.package_identity,
                    "recorded_at": manifest.recorded_at,
                    "components": [asdict(entry) for entry in manifest.components],
                    "manifest_digest": manifest.fingerprint,
                },
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        self._manifest = manifest

    def _load_manifest_or_none(self) -> RollbackManifest | None:
        path = self._manifest_path()
        if not path.is_file():
            return None
        blob = json.loads(path.read_text(encoding="utf-8"))
        manifest = RollbackManifest(
            root=str(blob["root"]),
            package_identity=str(blob["package_identity"]),
            components=tuple(ComponentManifest(**row) for row in list(blob["components"])),
            recorded_at=str(blob["recorded_at"]),
        )
        if manifest.fingerprint != str(blob.get("manifest_digest")):
            raise TransactionRefused(
                _refusal(
                    "HZ_TXN_STAGE_TAMPERED",
                    "the persisted rollback manifest does not match its own fingerprint",
                    "transaction.restage",
                    (str(path),),
                )
            )
        self._manifest = manifest
        return manifest

    def _manifest_or_raise(self) -> RollbackManifest:
        """Always the on-disk manifest when one exists: it is the one HZ-002 can restore.

        The retained preimage is a single ``<component>.payloads/pre`` slot, so the newest
        staging owns it.  A runner that staged earlier and kept its own manifest object would
        otherwise hand ``restore_component`` a digest the archive no longer matches, and the
        restore would fail closed with ``HZ_ROLLBACK_NO_RETAINED_PAYLOAD`` for a stale-reader
        reason.  Re-reading costs one small file per call and keeps several live runners on one
        sandbox coherent.
        """
        self._load_manifest_or_none()
        if self._manifest is None:
            raise TransactionRefused(
                _refusal(
                    "HZ_TXN_NO_BASELINE_MANIFEST",
                    "no rollback manifest exists for this sandbox, so there is no retained "
                    "preimage to restore; staging must run first",
                    "transaction.stage",
                    (str(self._manifest_path()),),
                )
            )
        return self._manifest

    # -- phase 2: apply ------------------------------------------------------ #
    def apply(self, staged: StagedUpdate, spec: UpdateSpec) -> tuple[str, ...]:
        """Write the staged bytes, journalling each through HZ-002.

        ``crash_after`` is the interruption seam: it raises after N component writes with the
        staging record left on ``APPLIED_UNVERIFIED``, which is the state a resumed run must
        find and undo.  Existing destinations go through ``apply_component`` (journaled and
        digest-verified); a destination that did not exist is written plainly and journalled,
        and its undo is a guarded removal (see :meth:`fallback`).
        """
        if staged.replay:
            raise TransactionRefused(
                _refusal(
                    "HZ_TXN_REPLAY_NO_EFFECT",
                    f"{staged.transaction_id} is already committed; applying it again would be "
                    "a second effect for one intent",
                    "transaction.report_stored_result",
                    (staged.manifest_digest,),
                )
            )
        written: list[str] = []
        for name in sorted(spec.files):
            payload = spec.files[name]
            preimage = staged.preimage(name)
            self._require_journal_not_advanced(staged, name)
            destination = self.destination_for(name)
            if preimage.present:
                apply_component(self._manifest_or_raise(), name, payload, actor=self.actor)
            else:
                write_component(destination, payload)
                RollbackLedger(self.journal_for(name)).append(destination, actor=self.actor, payload=payload)
            written.append(name)
            if self.crash_after is not None and len(written) >= int(self.crash_after):
                self._update_stage_record(
                    staged, "APPLIED_UNVERIFIED", phases=("staged", "applied"), partial=tuple(written)
                )
                raise InterruptedApply(staged.transaction_id, written)
        self._update_stage_record(staged, "APPLIED", phases=("staged", "applied"))
        return tuple(written)

    # -- phase 3: verify ----------------------------------------------------- #
    def verify(self, staged: StagedUpdate, spec: UpdateSpec) -> VerificationOutcome:
        """Observe the destination.  Every component must match the staged payload.

        The default observation is a digest comparison -- the strongest thing available
        without an adapter.  A caller may inject ``observer(component, destination)`` to
        observe a real postcondition (a service answering, a config key landing).  Whatever is
        used, anything but PASS triggers the fallback, and a user-data tree that moved during
        the apply is reported ``UNCERTAIN`` rather than pass-failed into a silent retry.
        """
        for name in sorted(spec.files):
            destination = self.destination_for(name)
            if not destination.is_file():
                return VerificationOutcome.FAIL
            if digest_of_file(destination) != spec.payload_digest(name):
                return VerificationOutcome.FAIL
            if self._observer is not None:
                observed = self._observer(name, destination)
                if not isinstance(observed, VerificationOutcome):
                    raise TypeError("an injected observer must return a VerificationOutcome")
                if observed is not VerificationOutcome.PASS:
                    return observed
        if self._user_data_digest() != staged.user_data_digest_before:
            return VerificationOutcome.UNCERTAIN
        return VerificationOutcome.PASS

    # -- phase 4: commit ------------------------------------------------------ #
    def commit(self, staged: StagedUpdate, spec: UpdateSpec) -> ChainObservation:
        """Hand the signed candidate to the chain.  Lineage is ``li/image/chain``'s call.

        ``apply_update`` verifies the signature, then key revocation and expiry, then that
        ``predecessor_digest`` is this device's head, then monotonic version, then manifest
        expiry, then data-schema reachability.  Any refusal comes back unapplied and the caller
        falls back, so "commit refuses unless the head is the staged parent" is enforced by the
        module that owns lineage.
        """
        observed = UserDataState(
            digest=self._user_data_digest(), schema_version=spec.schema_version, observed_at=self.policy.now
        )
        return self.chain.apply_update(
            SignedManifest.from_dict(dict(staged.envelope)),
            keys=[self.key],
            ring=self.ring,
            policy=self.policy,
            user_data=observed,
        )

    # -- the fallback --------------------------------------------------------- #
    def fallback(self, staged: StagedUpdate) -> tuple[CapabilityFault, ...]:
        """Put the destination back exactly as it was before the apply.

        Components that existed come back through HZ-002's :func:`restore_component`, which
        owns the monotonic-journal and destination-drift guards; a refusal there is surfaced
        unchanged -- with ``capability='hz.baseline.rollback'`` still on it -- and leaves that
        destination byte-identical.  Components this transaction created are removed only if the
        bytes on disk are the bytes it staged; anything else is somebody else's file and is left
        in place with a refusal naming it.
        """
        faults: list[CapabilityFault] = []
        manifest = self._manifest_or_raise() if any(preimage.present for preimage in staged.preimages) else None
        for preimage in staged.preimages:
            destination = self.destination_for(preimage.component)
            if preimage.present:
                assert manifest is not None
                outcome = restore_component(manifest, preimage.component, actor=self.actor)
                if outcome.refused:
                    assert outcome.fault is not None
                    faults.append(outcome.fault)
                continue
            if not destination.is_file():
                continue
            expected = str(staged.payload_digests.get(preimage.component) or "")
            if not expected or digest_of_file(destination) != expected:
                faults.append(
                    _refusal(
                        "HZ_TXN_FOREIGN_BYTES",
                        f"{destination.name} holds bytes this transaction did not write; "
                        "removing it would destroy someone else's data, so it is left alone",
                        "operator.review_newer_writer",
                        (str(destination), digest_of_file(destination)),
                    )
                )
                continue
            destination.unlink()
        state = "REFUSED" if faults else "FELL_BACK"
        self._update_stage_record(staged, state, phases=("staged", "applied", "fallback"))
        return tuple(faults)

    # -- the whole transaction -------------------------------------------------- #
    def run(self, spec: UpdateSpec) -> TransactionResult:
        """stage -> apply -> verify -> commit, falling back on any non-PASS step."""
        head_before = self.chain.head_digest
        tree_before = self._destination_tree_digest()
        user_before = self._user_data_digest()
        steps: list[StepReport] = []
        faults: list[CapabilityFault] = []

        try:
            staged = self.stage(spec)
        except (TransactionRefused, RollbackRefused, FileCheckpointError, ValueError, OSError) as exc:
            fault = _fault_of(exc)
            steps.append(StepReport("stage", VerificationOutcome.FAIL.value, f"{type(exc).__name__}", fault))
            return self._result(
                spec.transaction_id, "REFUSED", steps, {}, head_before, tree_before, user_before, faults=[fault]
            )

        if staged.replay:
            return self._replay_result(staged, spec, head_before, tree_before, user_before)

        steps.append(StepReport("stage", VerificationOutcome.PASS.value, f"parent={staged.parent_digest[:20]}"))
        observed: VerificationOutcome
        try:
            written = self.apply(staged, spec)
            steps.append(StepReport("apply", VerificationOutcome.PASS.value, f"{len(written)} component(s) written"))
            observed = self.verify(staged, spec)
        except InterruptedApply as exc:
            steps.append(
                StepReport(
                    "apply",
                    VerificationOutcome.UNCERTAIN.value,
                    f"stopped after {list(exc.applied)}",
                    _refusal(
                        "HZ_TXN_APPLY_INTERRUPTED",
                        f"apply stopped after {list(exc.applied)}; restoring the preimage",
                        "transaction.recover_interrupted",
                        (exc.transaction_id,),
                    ),
                )
            )
            observed = VerificationOutcome.UNCERTAIN
        except (TransactionRefused, RollbackRefused, FileCheckpointError, ValueError, OSError) as exc:
            fault = _fault_of(exc)
            steps.append(StepReport("apply", VerificationOutcome.FAIL.value, str(exc)[:200], fault))
            observed = VerificationOutcome.FAIL

        steps.append(
            StepReport(
                "verify",
                observed.value,
                "every destination matches its staged payload"
                if observed is VerificationOutcome.PASS
                else "the post-apply observation did not reach PASS",
                None
                if observed is VerificationOutcome.PASS
                else _refusal(
                    "HZ_TXN_VERIFY_NOT_PASS",
                    f"verify reported {observed.value} for {spec.transaction_id}",
                    "transaction.fallback",
                    (spec.transaction_id,),
                ),
            )
        )
        if observed is not VerificationOutcome.PASS:
            return self._fall_back(staged, spec, steps, faults, head_before, why="verify")

        observation = self.commit(staged, spec)
        if not observation.applied:
            steps.append(
                StepReport(
                    "commit",
                    VerificationOutcome.FAIL.value,
                    f"the chain refused: {observation.code}",
                    _refusal(
                        observation.code,
                        observation.reason,
                        "transaction.restage_on_current_head",
                        (str(observation.detail.get("candidate") or staged.manifest_digest),),
                    ),
                )
            )
            return self._fall_back(staged, spec, steps, faults, head_before, why="commit")
        steps.append(
            StepReport("commit", VerificationOutcome.PASS.value, f"head={observation.head_digest[:20]}")
        )
        self.chain.write(self.chain_ledger_path)
        result = self._result(
            spec.transaction_id,
            "COMMITTED",
            steps,
            staged.to_public_dict(),
            head_before,
            self._destination_tree_digest(),
            self._user_data_digest(),
            applied=True,
            faults=faults,
        )
        self._update_stage_record(staged, "COMMITTED", phases=("staged", "applied", "verified", "committed"), result=result)
        return result

    def _fall_back(
        self,
        staged: StagedUpdate,
        spec: UpdateSpec,
        steps: list[StepReport],
        faults: list[CapabilityFault],
        head_before: str,
        *,
        why: str,
    ) -> TransactionResult:
        restore_faults = list(self.fallback(staged))
        faults.extend(restore_faults)
        tree_now = self._destination_tree_digest()
        restored = tree_now == staged.destination_tree_before
        # ``applied`` is measured, not asserted: either a destination holds different bytes
        # than staging found, or a journal grew a row this transaction wrote.
        applied = tree_now != staged.destination_tree_before or any(
            self.journal_rows(preimage.component) > preimage.journal_head for preimage in staged.preimages
        )
        steps.append(
            StepReport(
                "fallback",
                VerificationOutcome.PASS.value if restored else VerificationOutcome.FAIL.value,
                f"triggered by the {why} phase",
                None
                if restored
                else _refusal(
                    "HZ_TXN_FALLBACK_INCOMPLETE",
                    f"the destination is not byte-identical to pre-apply: {tree_now} != "
                    f"{staged.destination_tree_before}",
                    "operator.stop_and_audit_writer",
                    (spec.transaction_id,),
                ),
            )
        )
        if not restored:
            faults.append(
                _refusal(
                    "HZ_TXN_FALLBACK_INCOMPLETE",
                    f"destination {tree_now} != pre-apply {staged.destination_tree_before}",
                    "operator.stop_and_audit_writer",
                    (spec.transaction_id,),
                )
            )
        return self._result(
            spec.transaction_id,
            ("FELL_BACK" if applied else "REFUSED") if restored else "RESTORE_INCOMPLETE",
            steps,
            staged.to_public_dict(),
            head_before,
            tree_now,
            self._user_data_digest(),
            applied=applied,
            faults=faults,
        )

    # -- interrupted recovery ---------------------------------------------------- #
    @classmethod
    def recover_interrupted(
        cls,
        sandbox: Path | str,
        *,
        chain: UpdateChain,
        key: SigningKey,
        ring: KeyRing,
        policy: VerificationPolicy | None = None,
        actor: str = "installer",
        user_data_root: Path | str | None = None,
    ) -> list[TransactionResult]:
        """Restore every transaction the sandbox says never committed.

        This is the restart path: a *new* runner with no memory of the crash reads the durable
        staging records and puts the destination back.  A record on ``COMMITTED`` is a head move
        and is never undone here -- that is
        :meth:`rollback_committed_to_known_good`, where the chain's own guards apply.
        """
        runner = cls(
            sandbox=sandbox,
            chain=chain,
            key=key,
            ring=ring,
            policy=policy,
            actor=actor,
            user_data_root=user_data_root,
        )
        results: list[TransactionResult] = []
        staged_root = runner.sandbox / STAGED_ROOT_NAME
        if not staged_root.is_dir():
            return results
        for path in sorted(staged_root.glob("*.json")):
            record = StageRecord.from_json_dict(json.loads(path.read_text(encoding="utf-8")))
            if record.state == "COMMITTED":
                continue
            staged = _staged_from_record(record)
            if staged is None or staged.replay:
                continue
            head_before = runner.chain.head_digest
            tree_before = runner._destination_tree_digest()
            steps = [StepReport("recover", VerificationOutcome.PASS.value, f"record state={record.state}")]
            faults: list[CapabilityFault] = []
            if tree_before == staged.destination_tree_before:
                steps.append(StepReport("fallback", VerificationOutcome.PASS.value, "the destination already matches pre-apply"))
                verdict, applied = "NO_OP", False
            else:
                faults = list(runner.fallback(staged))
                restored = runner._destination_tree_digest() == staged.destination_tree_before
                steps.append(
                    StepReport(
                        "fallback",
                        VerificationOutcome.PASS.value if restored else VerificationOutcome.FAIL.value,
                        "preimage restored" if restored else "restore blocked",
                        None
                        if restored
                        else (faults[0] if faults else _refusal(
                            "HZ_TXN_FALLBACK_INCOMPLETE",
                            "the restore did not reach the pre-apply digest",
                            "operator.stop_and_audit_writer",
                            (record.transaction_id,),
                        )),
                    )
                )
                verdict = "FELL_BACK" if restored else "RESTORE_INCOMPLETE"
                applied = True
                if faults:
                    steps.append(
                        StepReport(
                            "recover",
                            VerificationOutcome.UNCERTAIN.value,
                            "a guard blocked part of the restore",
                            faults[0],
                        )
                    )
            results.append(
                runner._result(
                    record.transaction_id,
                    verdict,
                    steps,
                    staged.to_public_dict(),
                    head_before,
                    runner._destination_tree_digest(),
                    runner._user_data_digest(),
                    applied=applied,
                    faults=faults,
                )
            )
        return results

    # -- post-commit rollback ----------------------------------------------------- #
    def rollback_committed_to_known_good(self, *, protect_newer_user_data: bool = True) -> ChainObservation:
        """Undo a committed update through the chain, with the user-data guard armed.

        ``protect_newer_user_data`` defaults to True because this is the call made after an
        update already landed: it is the byte-exact reading of "never overwrite newer user
        data", and ``chain.py`` refuses with ``USER_DATA_TOUCHED`` -- or
        ``ROLLBACK_IRREVERSIBLE_MIGRATION`` -- rather than moving software back underneath
        records it cannot represent.
        """
        observed = UserDataState(
            digest=self._user_data_digest(), schema_version=self.chain.schema_version, observed_at=self.policy.now
        )
        observation = self.chain.rollback_to_known_good(
            keys=[self.key],
            ring=self.ring,
            policy=self.policy,
            user_data=observed,
            protect_newer_user_data=protect_newer_user_data,
        )
        if observation.applied:
            self.chain.write(self.chain_ledger_path)
        return observation

    # -- helpers ------------------------------------------------------------------- #
    def _require_journal_not_advanced(self, staged: StagedUpdate, component: str) -> None:
        """Stop before writing a component whose journal moved while it was staged.

        Not a second monotonic guard: this reads the same :class:`RollbackLedger` HZ-002 appends
        to and refuses on the way in, so a newer writer's bytes are never overwritten.  The
        authoritative refusal on the restore side stays ``restore_component``'s.
        """
        preimage = staged.preimage(component)
        head = RollbackLedger(self.journal_for(component)).head
        head_sequence = head.sequence if head else 0
        if head_sequence > preimage.journal_head:
            raise TransactionRefused(
                _refusal(
                    "HZ_TXN_JOURNAL_ADVANCED",
                    f"{component}'s journal moved from sequence {preimage.journal_head} to "
                    f"{head_sequence}"
                    + (f" by {head.actor!r}" if head else "")
                    + " while this transaction was staged; writing it would discard newer data",
                    "operator.review_newer_writer",
                    (component, str(head_sequence)),
                )
            )

    def _replay_result(
        self,
        staged: StagedUpdate,
        spec: UpdateSpec,
        head_before: str,
        tree_before: str,
        user_before: str,
    ) -> TransactionResult:
        stored: Mapping[str, object] | None = None
        path = stage_record_path(self.sandbox, spec.transaction_id)
        if path.is_file():
            record = StageRecord.from_json_dict(json.loads(path.read_text(encoding="utf-8")))
            if record.state == "COMMITTED" and record.result:
                stored = dict(record.result)
        if stored is None:
            stored = {
                "manifest_digest": staged.manifest_digest,
                "applied_at": staged.recorded_at,
                "head_digest": self.chain.head_digest,
                "source": "chain-ledger",
            }
        tree_now = self._destination_tree_digest()
        user_now = self._user_data_digest()
        return TransactionResult(
            transaction_id=spec.transaction_id,
            verdict="ALREADY_COMMITTED",
            steps=(
                StepReport(
                    "stage",
                    VerificationOutcome.PASS.value,
                    "the staged manifest is already in the chain ledger; reporting the stored result",
                ),
            ),
            staged=staged.to_public_dict(),
            applied=False,
            destination_tree_before=tree_before,
            destination_tree_after=tree_now,
            destination_restored=tree_before == tree_now,
            user_data_before=user_before,
            user_data_after=user_now,
            user_data_preserved=user_before == user_now,
            chain_head_before=head_before,
            chain_head_after=self.chain.head_digest,
            journal_rows={name: self.journal_rows(name) for name in sorted(spec.files)},
            stored_result=stored,
        )

    def _result(
        self,
        transaction_id: str,
        verdict: str,
        steps: Sequence[StepReport],
        staged: Mapping[str, object],
        head_before: str,
        tree_after: str,
        user_after: str,
        *,
        applied: bool = False,
        faults: Sequence[CapabilityFault] = (),
    ) -> TransactionResult:
        staged_map = dict(staged or {})
        tree_before = str(staged_map.get("destination_tree_before") or tree_after)
        user_before = str(staged_map.get("user_data_digest_before") or user_after)
        return TransactionResult(
            transaction_id=transaction_id,
            verdict=verdict,
            steps=tuple(steps),
            staged=staged_map,
            applied=applied,
            destination_tree_before=tree_before,
            destination_tree_after=tree_after,
            destination_restored=tree_before == tree_after,
            user_data_before=user_before,
            user_data_after=user_after,
            user_data_preserved=user_before == user_after,
            chain_head_before=head_before,
            chain_head_after=self.chain.head_digest,
            journal_rows=self._journal_rows_for(staged_map),
            faults=tuple(faults),
        )

    def _journal_rows_for(self, staged: Mapping[str, object]) -> Mapping[str, int]:
        rows: dict[str, int] = {}
        for preimage in list(staged.get("preimages") or []):  # type: ignore[arg-type]
            rows[str(preimage["component"])] = self.journal_rows(str(preimage["component"]))
        return rows

    def _destination_tree_digest(self) -> str:
        self.destination_root.mkdir(parents=True, exist_ok=True)
        return destination_digest(self.destination_root)

    def _user_data_digest(self) -> str:
        self.user_data_root.mkdir(parents=True, exist_ok=True)
        return digest_tree(self.user_data_root)

    def _write_stage_record(self, record: StageRecord) -> Path:
        path = stage_record_path(self.sandbox, record.transaction_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record.to_json_dict(), sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n")
        return path

    def _update_stage_record(
        self,
        staged: StagedUpdate,
        state: str,
        *,
        phases: tuple[str, ...],
        result: "TransactionResult|None" = None,
        partial: "tuple[str, ...]|None" = None,
    ) -> StageRecord:
        row = staged.to_public_dict()
        if partial is not None:
            row = {**row, "partial_apply": list(partial)}
        previous: Mapping[str, object] | None = None
        path = stage_record_path(self.sandbox, staged.transaction_id)
        if path.is_file():
            loaded = StageRecord.from_json_dict(json.loads(path.read_text(encoding="utf-8")))
            previous = loaded.result
        updated = StageRecord(
            schema_version=1,
            transaction_id=staged.transaction_id,
            state=state,
            staged=row,
            phases=phases,
            result=result.to_public_dict() if result is not None else (dict(previous) if previous else None),
            updated_at=_now_utc(),
        )
        self._write_stage_record(updated)
        return updated


def _fault_of(exc: BaseException) -> CapabilityFault:
    fault = getattr(exc, "fault", None)
    if isinstance(fault, CapabilityFault):
        return fault
    return _refusal(
        "HZ_TXN_STAGING_REFUSED",
        f"{type(exc).__name__}: {exc}"[:400],
        "operator.review",
    )


def _staged_from_record(record: StageRecord) -> StagedUpdate | None:
    row = dict(record.staged or {})
    if not row:
        return None
    preimages = tuple(
        Preimage(
            component=str(item["component"]),
            present=bool(item["present"]),
            digest=str(item["digest"]),
            size_bytes=int(item["size_bytes"]),
            storage_ref="" if str(item.get("storage_ref")) == "NOT_RETAINED" else str(item["storage_ref"]),
            journal_head=int(item.get("journal_head") or 0),
        )
        for item in list(row.get("preimages") or [])  # type: ignore[arg-type]
    )
    return StagedUpdate(
        transaction_id=str(row["transaction_id"]),
        parent_digest=str(row["parent_digest"]),
        manifest_digest=str(row["manifest_digest"]),
        artifact_digest=str(row["artifact_digest"]),
        version=int(row["version"]),  # type: ignore[arg-type]
        name=str(row["name"]),
        recorded_at=str(row["recorded_at"]),
        destination_tree_before=str(row["destination_tree_before"]),
        user_data_digest_before=str(row["user_data_digest_before"]),
        envelope={},
        preimages=preimages,
        payload_digests={str(k): str(v) for k, v in dict(row.get("payload_digests") or {}).items()},  # type: ignore[arg-type]
        replay=bool(row.get("replay", False)),
    )


def _synthetic_entry(destination: Path, journal: Path, actor: str) -> ComponentManifest:
    """A component record for a destination HZ-002 has never journalled."""
    payload = destination.read_bytes() if destination.is_file() else b""
    return ComponentManifest(
        component=destination.name,
        payload_digest=digest_of_bytes(payload),
        payload_size=len(payload),
        owner=actor,
        destination=str(destination),
        journal=str(journal),
        recorded_at=_now_utc(),
    )
