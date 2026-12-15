"""HZ-070 clause 3 — the installer-through-recovery boundary, and what stays NOT_CHECKED.

ARCHITECTURE.md §7 (persistence and recovery): "File rollback records preserve exact preimage,
digest and expected current postimage. Undo refuses if another actor changed the target; propose
a conflict-preserving recovery", and "On restart, reconcile nonterminal work, leases, effects and
reservations".  LINUX_SPEC's boot paragraph adds what this module is for: recovery must be
reachable *when the primary will not start*.

Rules, each enforced here with a discriminating negative control in
``tests/hz/test_preview_recovery.py``:

1. **An entry point reachable when the primary will not start.**  :meth:`RecoveryBoundary.enter`
   takes a ``primary_probe`` and refuses to run when the probe says the primary boots --
   restoring a known-good configuration over a working install is an unprovoked write.  With no
   probe at all it also refuses: recovery may not *assume* the primary is dead.
2. **Enumerate the available known-good entries, then restore configuration only.**
   :func:`known_good_entries` walks :mod:`li.image.chain`'s lineage and reports each declared
   known-good entry with its re-verification state.  The installed *baseline* is reported
   ``NOT_VERIFIABLE`` and unusable: ``UpdateChain`` keeps no envelope for it, and a device that
   has never applied an update has no earlier state to fall back to.  Application configuration
   comes back through ``li/baseline/rollback.restore_component``; nothing else is written.
3. **Never restore over newer journal or user data.**  The monotonic guard is not re-invented:
   it is HZ-002's, reached by calling ``restore_component`` and by reading the same
   ``RollbackLedger`` it appends to, and its refusals (``HZ_ROLLBACK_NEWER_JOURNAL_ROW``,
   ``HZ_ROLLBACK_DESTINATION_NEWER``) are surfaced with their original
   ``capability="hz.baseline.rollback"`` intact.  User data is *inventoried* with HZ-042's
   :func:`li.windows_lane.recovery.inventory_state` before and after, and
   :attr:`RecoveryReport.user_data_preserved` is the digest comparison -- not a settable field.
   Finding newer journal data stops the recovery and reports it; ``RECOVERED`` is unreachable
   while any component is blocked.
4. **Zero available entries refuses loudly.**  No usable known-good entry means there is nothing
   to fall back to, so :meth:`enter` returns ``REFUSED`` carrying
   :data:`li.windows_lane.recovery.NO_KNOWN_GOOD_CODE` (HZ-042's code for exactly this) and
   writes nothing.

Everything past this boundary needs hardware this repository does not have: booting real
installer media, entering a rescue target from an installed GRUB, restoring a snapshot on a
booted device, surviving an actual power loss mid-write.  Those are :data:`UNCLOSED_REQUIREMENTS`
rows, each carrying the literal command that closes it, and :class:`Hz070Gate` makes
``NOT_CHECKED`` un-renderable as ``PASS`` in code -- the verdict is re-derived from the rows at
construction, and a gate claiming ``PASS`` while any row is ``FAIL`` or ``NOT_CHECKED`` cannot be
built.

Stdlib only; Python 3.10 and 3.12.  No installer, no VM, no reboot, no network, and no write
outside a caller-supplied disposable sandbox.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from li.baseline.rollback import (
    RollbackLedger,
    RollbackManifest,
    digest_of_bytes,
    digest_of_file,
    restore_component,
)
from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState, CapabilityFault
from li.hz.values import canonical_digest
from li.image.chain import ARTIFACT_AXIS, UpdateChain
from li.image.signing import KeyRing, SignedManifest, SigningKey, VerificationPolicy, verify_manifest
from li.windows_lane.recovery import (
    NEWER_JOURNAL_CODE,
    NO_KNOWN_GOOD_CODE,
    RECOVERY_VERDICTS,
    USER_DATA_CHANGED_CODE,
    StateInventory,
    assert_disposable_root,
    inventory_state,
)

__all__ = [
    "GATE_VERDICTS",
    "PRIMARY_STARTS_CODE",
    "RECOVERY_ENTRY_KINDS",
    "RECOVERY_STOPPED_CODES",
    "UNCLOSED_REQUIREMENTS",
    "USER_DATA_ROOT_NAME",
    "GateRow",
    "Hz070Gate",
    "KnownGoodEntry",
    "RecoveryBoundary",
    "RecoveryPlan",
    "RecoveryRefused",
    "RecoveryReport",
    "RecoveryRow",
    "boot_record_path",
    "hz070_gate",
    "known_good_entries",
]

_CAPABILITY = "hz.preview.recovery"
USER_DATA_ROOT_NAME = "userdata"
BOOT_RECORD_RELPATH = "boot/active_identity.json"

#: The two kinds of thing a recovery enumerates: a signed earlier state to fall back *to*, and
#: a configuration component it can actually put back.
RECOVERY_ENTRY_KINDS: frozenset[str] = frozenset({"known_good_update", "restorable_config"})

#: Verdicts the HZ-070 gate may carry.  ``NOT_CHECKED`` is a member precisely so it can be
#: *reported*; :class:`Hz070Gate` is what stops it reading as success.
GATE_VERDICTS: frozenset[str] = frozenset({"PASS", "FAIL", "NOT_CHECKED"})

#: Codes that mean "stop".  Two of them are HZ-002's own, reached by calling HZ-002;
#: :data:`NEWER_JOURNAL_CODE` and :data:`USER_DATA_CHANGED_CODE` are HZ-042's labels for the same
#: conditions, and this boundary reuses those labels rather than minting new ones.
RECOVERY_STOPPED_CODES: frozenset[str] = frozenset(
    {
        "HZ_ROLLBACK_NEWER_JOURNAL_ROW",
        "HZ_ROLLBACK_DESTINATION_NEWER",
        "HZ_ROLLBACK_NO_RETAINED_PAYLOAD",
        "HZ_ROLLBACK_NO_JOURNAL_ROWS",
        "HZ_ROLLBACK_LIVE_TARGET",
        "HZ_ROLLBACK_LIVE_STATE",
        NO_KNOWN_GOOD_CODE,
        NEWER_JOURNAL_CODE,
        USER_DATA_CHANGED_CODE,
    }
)

PRIMARY_STARTS_CODE = "HZ_RECOVERY_PRIMARY_WILL_START"

#: Verification states that make an entry usable.  Everything else is a name for why it is
#: not -- including ``verify_manifest``'s own codes (``KEY_REVOKED``, ``SIGNATURE_INVALID``),
#: which are surfaced verbatim rather than folded into a new vocabulary.
USABLE_VERIFICATIONS: frozenset[str] = frozenset({"VERIFIED", "RETAINED_PAYLOAD_PRESENT"})


class RecoveryRefused(RuntimeError):
    """Raised when proceeding would mean restoring over something newer."""

    def __init__(self, fault: CapabilityFault) -> None:
        super().__init__(f"{fault.code}: {fault.reason}")
        self.fault = fault


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _refusal(code: str, reason: str, next_action: str, evidence: Sequence[str] = ()) -> CapabilityFault:
    fault = CapabilityFault(
        state=AvailabilityState.DENIED,
        capability=_CAPABILITY,
        code=code,
        reason=reason[:400],
        owner="HEZ",
        next_action=next_action,
        message="That recovery was refused; nothing was restored over newer data.",
        evidence_refs=tuple(str(item) for item in evidence)[:6],
    )
    if fault.state.value not in NON_SUCCESS_STATES:
        raise AssertionError(f"{code} must not be a success state")
    return fault


def boot_record_path(sandbox: Path | str) -> Path:
    return Path(sandbox) / BOOT_RECORD_RELPATH


# --------------------------------------------------------------------------- #
# enumeration
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class KnownGoodEntry:
    """One recovery candidate, and *why* it is or is not usable.

    ``version`` is the chain manifest's version for a ``known_good_update`` and ``0`` for a
    configuration component, which is not a chain version at all -- the zero names that fact
    rather than inventing a numbering scheme.
    """

    name: str
    version: int
    digest: str
    kind: str
    usable: bool
    verification: str
    reason: str

    def __post_init__(self) -> None:
        if not str(self.name).strip():
            raise ValueError("name is required")
        if self.kind not in RECOVERY_ENTRY_KINDS:
            raise ValueError(f"kind must be one of {sorted(RECOVERY_ENTRY_KINDS)}")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 0:
            raise ValueError("version must be a chain version or 0 for a configuration component")
        if not str(self.digest).startswith("sha256:"):
            raise ValueError("digest must be sha256:<hex>")
        if type(self.usable) is not bool:
            raise ValueError("usable must be bool")
        if self.usable and self.verification not in USABLE_VERIFICATIONS:
            raise ValueError("a usable entry must name what makes it usable")
        if not self.usable and self.verification in USABLE_VERIFICATIONS:
            raise ValueError("an entry with a usable verification cannot report usable=False")
        if not str(self.reason).strip():
            raise ValueError("every entry must say why it is or is not a recovery target")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "digest": self.digest,
            "kind": self.kind,
            "usable": self.usable,
            "verification": self.verification,
            "reason": self.reason[:300],
        }


def known_good_entries(
    chain: UpdateChain,
    *,
    keys: Sequence[SigningKey] = (),
    ring: KeyRing | None = None,
    policy: VerificationPolicy | None = None,
) -> tuple[KnownGoodEntry, ...]:
    """Every declared known-good entry in the chain, each carrying its re-verification state.

    A ledger entry stores its signed envelope, so it can be re-verified here with the same call
    :meth:`li.image.chain.UpdateChain.rollback_to_known_good` makes.  The installed **baseline**
    has no stored envelope -- ``UpdateChain`` keeps its payload but not its signature -- so it is
    reported ``NOT_VERIFIABLE`` and unusable: it is the state the device is already in, not an
    earlier one it could fall back to.  A device that has never applied an update therefore
    enumerates zero available entries, which is the truth and not a gap in this function.
    """
    moment = (policy or VerificationPolicy()).now
    baseline = chain.baseline
    entries: list[KnownGoodEntry] = [
        KnownGoodEntry(
            name=baseline.name,
            version=baseline.version,
            digest=baseline.digest(),
            kind="known_good_update",
            usable=False,
            verification="NOT_VERIFIABLE",
            reason=(
                "installed baseline: declared known-good and pointed to by the chain's "
                "known-good pointer, but li/image/chain.py stores no envelope for the baseline "
                "so it cannot be re-verified, and it is the state the device is already in"
            ),
        )
    ]
    for entry in chain.entries:
        manifest = entry.manifest
        if not manifest.known_good and manifest.digest() != chain.known_good_digest:
            continue
        if entry.rolled_back:
            entries.append(
                KnownGoodEntry(
                    name=manifest.name,
                    version=manifest.version,
                    digest=manifest.digest(),
                    kind="known_good_update",
                    usable=False,
                    verification="NOT_VERIFIABLE",
                    reason="this entry has already been rolled back; it is history, not a target",
                )
            )
            continue
        if not entry.envelope:
            entries.append(
                KnownGoodEntry(
                    name=manifest.name,
                    version=manifest.version,
                    digest=manifest.digest(),
                    kind="known_good_update",
                    usable=False,
                    verification=AvailabilityState.NOT_CHECKED.value,
                    reason="the ledger holds no signed envelope for this entry, so it cannot be re-verified",
                )
            )
            continue
        try:
            envelope = SignedManifest.from_dict(dict(entry.envelope))
        except Exception as exc:  # noqa: BLE001 - an unreadable envelope is a refusal, not a crash
            entries.append(
                KnownGoodEntry(
                    name=manifest.name,
                    version=manifest.version,
                    digest=manifest.digest(),
                    kind="known_good_update",
                    usable=False,
                    verification="NOT_VERIFIABLE",
                    reason=f"the stored envelope is unreadable: {type(exc).__name__}",
                )
            )
            continue
        verdict = verify_manifest(envelope, keys=list(keys), ring=ring, policy=VerificationPolicy(now=moment))
        entries.append(
            KnownGoodEntry(
                name=manifest.name,
                version=manifest.version,
                digest=manifest.digest(),
                kind="known_good_update",
                usable=bool(verdict.passed),
                verification="VERIFIED" if verdict.passed else (verdict.code or "NOT_VERIFIABLE"),
                reason=(
                    "signature verified against the trusted ring at recovery time"
                    if verdict.passed
                    else verdict.reason
                ),
            )
        )
    return tuple(entries)


# --------------------------------------------------------------------------- #
# the boundary
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RecoveryRow:
    """One configuration component's outcome, and the guard that spoke if it did not happen."""

    component: str
    restored: bool
    verdict: str
    destination_digest: str
    journal_rows_before: int
    journal_rows_after: int
    fault: CapabilityFault | None = None

    def __post_init__(self) -> None:
        if self.verdict not in {"RESTORED", "REFUSED"}:
            raise ValueError("verdict must be RESTORED or REFUSED")
        if self.restored != (self.verdict == "RESTORED"):
            raise ValueError("restored must agree with the verdict")
        if not self.restored and self.fault is None:
            raise ValueError("a component that was not restored must name the refusal")
        if self.restored and self.fault is not None:
            raise ValueError("a restored component cannot carry a refusal")
        if self.journal_rows_after < self.journal_rows_before:
            raise ValueError("a journal may not lose rows")
        if self.restored and self.journal_rows_after == self.journal_rows_before:
            raise ValueError("a restore that journaled nothing did not happen")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "component": self.component,
            "restored": self.restored,
            "verdict": self.verdict,
            "destination_digest": self.destination_digest,
            "journal_rows_before": self.journal_rows_before,
            "journal_rows_after": self.journal_rows_after,
            "fault": None if self.fault is None else self.fault.to_public_dict(),
        }


@dataclass(frozen=True)
class RecoveryPlan:
    """The read-only answer to "what could this device fall back to, right now?".

    Built before anything is written, so a recovery that would be blocked is reported as blocked
    without touching a byte.
    """

    primary_bootable: bool
    entries: tuple[KnownGoodEntry, ...]
    restorable_components: tuple[str, ...]
    blocked_components: tuple[str, ...]
    user_data: StateInventory
    faults: tuple[CapabilityFault, ...] = ()

    def __post_init__(self) -> None:
        if type(self.entries) is not tuple or any(
            not isinstance(entry, KnownGoodEntry) for entry in self.entries
        ):
            raise ValueError("entries must be a tuple of KnownGoodEntry")

    @property
    def available_entries(self) -> tuple[KnownGoodEntry, ...]:
        return tuple(entry for entry in self.entries if entry.usable)

    @property
    def available_known_good(self) -> tuple[KnownGoodEntry, ...]:
        return tuple(entry for entry in self.available_entries if entry.kind == "known_good_update")

    @property
    def can_recover(self) -> bool:
        return bool(self.available_known_good) and bool(self.restorable_components) and not self.blocked_components

    def to_public_dict(self) -> dict[str, object]:
        return {
            "primary_bootable": self.primary_bootable,
            "entries": [entry.to_public_dict() for entry in self.entries],
            "available_entries": [entry.to_public_dict() for entry in self.available_entries],
            "restorable_components": list(self.restorable_components),
            "blocked_components": list(self.blocked_components),
            "can_recover": self.can_recover,
            "user_data": self.user_data.to_public_dict(),
            "faults": [fault.to_public_dict() for fault in self.faults],
        }


@dataclass(frozen=True)
class RecoveryReport:
    """The HZ-070 recovery record.  Preservation is measured, never promised."""

    verdict: str
    rows: tuple[RecoveryRow, ...]
    entries: tuple[KnownGoodEntry, ...]
    boot_before: str | None
    boot_after: str | None
    user_data_before: StateInventory
    user_data_after: StateInventory
    reason: str
    faults: tuple[CapabilityFault, ...] = ()
    boundary: Mapping[str, str] = field(default_factory=lambda: ARTIFACT_AXIS)

    def __post_init__(self) -> None:
        if self.verdict not in RECOVERY_VERDICTS:
            raise ValueError(f"verdict must be one of {sorted(RECOVERY_VERDICTS)}")
        preserved = self.user_data_before.digest_identical(self.user_data_after)
        if self.verdict == "RECOVERED":
            if not self.rows or any(not row.restored for row in self.rows):
                raise ValueError("RECOVERED requires every declared component restored")
            if not preserved:
                raise ValueError("RECOVERED cannot coexist with changed user data")
            if self.boot_after is None:
                raise ValueError("RECOVERED must leave a boot record")
        if self.verdict == "REFUSED":
            if not self.faults:
                raise ValueError("REFUSED requires the structured refusal that caused it")
            if self.boot_after != self.boot_before:
                raise ValueError(
                    "a refused recovery may not move the boot record; that is how a "
                    "half-restored install boots as if it were whole"
                )
            if any(row.restored for row in self.rows) and "partial" not in self.reason.lower():
                raise ValueError(
                    "a refusal that did restore some components must say so: the reason has to "
                    "name the partial restore or the report hides it"
                )
        if self.verdict == "NO_OP" and self.rows:
            raise ValueError("a no-op has no component rows to report")
        if self.verdict == "NOT_CHECKED" and self.rows:
            raise ValueError("NOT_CHECKED names a boundary, not a set of component results")
        if not isinstance(self.boundary, Mapping) or self.boundary.get("state") != AvailabilityState.NOT_CHECKED.value:
            raise ValueError("a recovery report must carry the artifact axis")

    @property
    def user_data_preserved(self) -> bool:
        """The digest comparison of the two inventories.  Not a settable field."""
        return self.user_data_before.digest_identical(self.user_data_after)

    @property
    def restored_components(self) -> tuple[str, ...]:
        return tuple(row.component for row in self.rows if row.restored)

    @property
    def stopped_codes(self) -> tuple[str, ...]:
        return tuple(sorted({fault.code for fault in self.faults}))

    @property
    def stopped_for_newer_journal(self) -> bool:
        return any(code in RECOVERY_STOPPED_CODES for code in self.stopped_codes)

    @property
    def report_digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": "HZ-070 installer-through-recovery",
            "verdict": self.verdict,
            "reason": self.reason,
            "rows": [row.to_public_dict() for row in self.rows],
            "entries": [entry.to_public_dict() for entry in self.entries],
            "boot_before": self.boot_before,
            "boot_after": self.boot_after,
            "user_data_preserved": self.user_data_preserved,
            "user_data_before": self.user_data_before.to_public_dict(),
            "user_data_after": self.user_data_after.to_public_dict(),
            "user_data_differences": self.user_data_before.differences(self.user_data_after),
            "stopped_codes": list(self.stopped_codes),
            "faults": [fault.to_public_dict() for fault in self.faults],
            "boundary": dict(self.boundary),
        }

    def render(self) -> str:
        lines = [
            f"HZ-070 recovery: {self.verdict} (user_data_preserved={self.user_data_preserved}) -- {self.reason}"
        ]
        for row in self.rows:
            detail = "" if row.fault is None else f" [{row.fault.code}]"
            lines.append(
                f"  {row.component:<24} {row.verdict:<8} rows={row.journal_rows_before}->"
                f"{row.journal_rows_after}{detail}"
            )
        return "\n".join(lines)


class RecoveryBoundary:
    """The installer-through-recovery entry point for one disposable install tree.

    Deliberately narrow.  It can restore **application configuration** through HZ-002's journaled
    rollback, and only when the primary will not start.  User data and journals are inventoried and
    compared, never written.  ``actor`` names whose journal rows the recovery may honour:
    HZ-002's guard is actor-scoped (``restore_component`` refuses when the head row belongs to
    someone else), so a recovery must present itself as the updater that recorded the preimage --
    which is why the default is the installer's, not a fresh ``recovery`` identity.
    """

    def __init__(
        self,
        *,
        sandbox: Path | str,
        chain: UpdateChain,
        manifest: RollbackManifest,
        keys: Sequence[SigningKey] = (),
        ring: KeyRing | None = None,
        policy: VerificationPolicy | None = None,
        actor: str = "installer",
        user_data_root: Path | str | None = None,
    ) -> None:
        self.sandbox = assert_disposable_root(sandbox)
        if not isinstance(chain, UpdateChain):
            raise ValueError("chain must be li.image.chain.UpdateChain")
        if not isinstance(manifest, RollbackManifest):
            raise ValueError("manifest must be li.baseline.rollback.RollbackManifest")
        if not str(actor).strip():
            raise ValueError("actor names the journal rows a recovery may honour")
        self.chain = chain
        self.manifest = manifest
        self.keys = list(keys)
        self.ring = ring
        self.policy = policy or VerificationPolicy()
        self.actor = actor
        self.user_data_root = Path(user_data_root) if user_data_root else self.sandbox / USER_DATA_ROOT_NAME
        self.boot_marker = boot_record_path(self.sandbox)

    # -- read side -------------------------------------------------------------- #
    def chain_entries(self) -> tuple[KnownGoodEntry, ...]:
        return known_good_entries(self.chain, keys=self.keys, ring=self.ring, policy=self.policy)

    def declared_components(self) -> tuple[str, ...]:
        return tuple(entry.component for entry in self.manifest.components)

    def config_entries(self) -> tuple[KnownGoodEntry, ...]:
        """Each declared configuration component, usable only if its bytes are really recoverable.

        Usability here is exactly HZ-002's precondition: a retained preimage whose digest matches
        the manifest, and at least one journaled row.  Anything else would make the restore
        refuse, so reporting it unusable is the same fact read a moment earlier.
        """
        rows: list[KnownGoodEntry] = []
        for entry in self.manifest.components:
            destination = Path(entry.destination)
            digest = digest_of_file(destination) if destination.is_file() else "missing"
            archive = Path(entry.journal).parent / f"{entry.component}.payloads" / "pre"
            ledger = RollbackLedger(Path(entry.journal))
            if not ledger.read():
                usable, verification, reason = (
                    False,
                    "NO_JOURNAL_ROWS",
                    f"{entry.journal} holds no rows, so there is no recorded state to return to",
                )
            elif not archive.is_file():
                usable, verification, reason = (
                    False,
                    "PAYLOAD_ABSENT",
                    f"no retained preimage at {archive.name}, so a restore would have to invent bytes",
                )
            elif digest_of_bytes(archive.read_bytes()) != entry.payload_digest:
                usable, verification, reason = (
                    False,
                    "PAYLOAD_DIGEST_MISMATCH",
                    f"the retained payload does not match the manifest digest {entry.payload_digest}",
                )
            else:
                usable, verification, reason = (
                    True,
                    "RETAINED_PAYLOAD_PRESENT",
                    f"the manifest's own bytes are retained and digest-verified; destination now holds {digest}",
                )
            rows.append(
                KnownGoodEntry(
                    name=entry.component,
                    version=0,
                    digest=entry.payload_digest,
                    kind="restorable_config",
                    usable=usable,
                    verification=verification,
                    reason=reason,
                )
            )
        return tuple(rows)

    def blocked_components(self) -> tuple[str, ...]:
        """Components whose journal moved past this actor, read from HZ-002's ledger.

        The same condition HZ-042 names with :data:`NEWER_JOURNAL_CODE` and HZ-002 refuses with
        ``HZ_ROLLBACK_NEWER_JOURNAL_ROW``.  Reading it here only *pre-flights* the restore; the
        authoritative stop stays ``restore_component``'s.
        """
        blocked: list[str] = []
        for entry in self.manifest.components:
            rows = RollbackLedger(Path(entry.journal)).read()
            if not rows:
                blocked.append(entry.component)
                continue
            mine = [row.sequence for row in rows if row.actor == self.actor]
            if not mine or mine[-1] != rows[-1].sequence:
                blocked.append(entry.component)
        return tuple(sorted(blocked))

    def plan(self, *, primary_probe: Callable[[], bool] | None = None) -> RecoveryPlan:
        """What this device could fall back to, decided without writing a byte."""
        moment = self.policy.now
        bootable = True if primary_probe is None else bool(primary_probe())
        faults: list[CapabilityFault] = []
        if primary_probe is None:
            faults.append(
                _refusal(
                    "HZ_RECOVERY_NO_PRIMARY_PROBE",
                    "no probe was given for the primary, so recovery cannot claim the primary "
                    "will not start; refusing to restore over a working install",
                    "recovery.supply_probe",
                    (str(self.boot_marker),),
                )
            )
        entries = self.chain_entries() + self.config_entries()
        if not any(entry.usable and entry.kind == "known_good_update" for entry in entries):
            faults.append(
                _refusal(
                    NO_KNOWN_GOOD_CODE,
                    "no available known-good entry exists, so there is nothing to recover to; "
                    "proceeding would mean inventing an earlier state",
                    "operator.restore_from_media",
                    (self.chain.head_digest,),
                )
            )
        blocked = self.blocked_components()
        if blocked:
            faults.append(
                _refusal(
                    NEWER_JOURNAL_CODE,
                    f"the journal for {list(blocked)} advanced past this recovery actor, so "
                    "restoring the recorded configuration would discard newer data",
                    "operator.review_newer_writer",
                    blocked,
                )
            )
        restorable = tuple(component for component in self.declared_components() if component not in blocked)
        return RecoveryPlan(
            primary_bootable=bootable,
            entries=entries,
            restorable_components=restorable,
            blocked_components=blocked,
            user_data=self._inventory_user_data(captured_at=moment),
            faults=tuple(faults),
        )

    # -- the entry point --------------------------------------------------------- #
    def enter(self, *, primary_probe: Callable[[], bool], now: str | None = None) -> RecoveryReport:
        """Recover to the known-good configuration, or stop and report.

        Ordered so nothing is written before every reason to stop has been read: the primary
        probe first (recovery over a booting install is an unprovoked write), then the
        known-good enumeration (zero available entries is a loud refusal, never a silent no-op),
        then the journal preflight (newer data from another writer blocks the *whole* recovery --
        a configuration that is half known-good boots as neither).
        """
        moment = now or self.policy.now
        if not callable(primary_probe):
            raise RecoveryRefused(
                _refusal(
                    "HZ_RECOVERY_NO_PRIMARY_PROBE",
                    "primary_probe must be callable; recovery may not assume the primary is dead",
                    "recovery.supply_probe",
                )
            )
        before = self._inventory_user_data(captured_at=moment)
        boot_before = self._read_boot()
        plan = self.plan(primary_probe=primary_probe)

        def refuse(reason: str, faults: Sequence[CapabilityFault], rows: Sequence[RecoveryRow] = ()) -> RecoveryReport:
            return RecoveryReport(
                verdict="REFUSED",
                rows=tuple(rows),
                entries=plan.entries,
                boot_before=boot_before,
                boot_after=self._read_boot(),
                user_data_before=before,
                user_data_after=self._inventory_user_data(captured_at=moment),
                reason=reason,
                faults=tuple(faults),
            )

        if plan.primary_bootable:
            return refuse(
                "the primary starts, so this is not the recovery boundary; nothing was restored",
                (
                    _refusal(
                        PRIMARY_STARTS_CODE,
                        "recovery restores a known-good configuration, which over a booting "
                        "primary would discard the operator's current settings",
                        "operator.use_normal_settings_path",
                        (str(self.boot_marker),),
                    ),
                ),
            )
        if not plan.available_known_good:
            return refuse(
                "zero available known-good entries: recovery cannot proceed without something "
                "known good to fall back to, so nothing was written",
                [fault for fault in plan.faults if fault.code == NO_KNOWN_GOOD_CODE]
                or [
                    _refusal(
                        NO_KNOWN_GOOD_CODE,
                        "no available known-good entry exists",
                        "operator.restore_from_media",
                        (self.chain.head_digest,),
                    )
                ],
            )
        if plan.blocked_components:
            return refuse(
                f"journal data newer than the recorded configuration exists for "
                f"{list(plan.blocked_components)}; the recovery stopped rather than discard it",
                [fault for fault in plan.faults if fault.code == NEWER_JOURNAL_CODE],
            )
        if not plan.restorable_components:
            return refuse(
                "the recovery manifest declares no configuration component with a retained "
                "preimage, so there is nothing this boundary may restore without inventing bytes",
                [
                    _refusal(
                        NO_KNOWN_GOOD_CODE,
                        "no restorable configuration component is available",
                        "operator.restore_from_media",
                        (str(self.manifest.root),),
                    )
                ],
            )

        rows: list[RecoveryRow] = []
        faults: list[CapabilityFault] = []
        for component in plan.restorable_components:
            entry = self.manifest.component(component)
            assert entry is not None
            rows_before = len(RollbackLedger(Path(entry.journal)).read())
            outcome = restore_component(self.manifest, component, actor=self.actor, now=moment)
            rows_after = len(RollbackLedger(Path(entry.journal)).read())
            if outcome.refused:
                assert outcome.fault is not None
                faults.append(outcome.fault)
                rows.append(
                    RecoveryRow(
                        component=component,
                        restored=False,
                        verdict="REFUSED",
                        destination_digest=outcome.destination_digest,
                        journal_rows_before=rows_before,
                        journal_rows_after=rows_after,
                        fault=outcome.fault,
                    )
                )
                continue
            rows.append(
                RecoveryRow(
                    component=component,
                    restored=True,
                    verdict="RESTORED",
                    destination_digest=outcome.destination_digest,
                    journal_rows_before=rows_before,
                    journal_rows_after=rows_after,
                )
            )

        after = self._inventory_user_data(captured_at=moment)
        preserved = before.digest_identical(after)
        if not preserved:
            faults.append(
                _refusal(
                    USER_DATA_CHANGED_CODE,
                    f"the user-data tree changed during recovery: {before.differences(after)}",
                    "operator.stop_and_audit_writer",
                    (str(self.user_data_root),),
                )
            )
        if any(not row.restored for row in rows) or not preserved:
            partial = any(row.restored for row in rows)
            return refuse(
                "recovery stopped"
                + (" after a partial restore" if partial else "")
                + ": a configuration component could not be restored without discarding newer "
                "data, so the boot record was left exactly where it was",
                faults,
                rows,
            )
        target = self.chain.known_good()
        boot_after = self._write_boot(target.name if target is not None else self.chain.baseline.name)
        return RecoveryReport(
            verdict="RECOVERED",
            rows=tuple(rows),
            entries=plan.entries,
            boot_before=boot_before,
            boot_after=boot_after,
            user_data_before=before,
            user_data_after=after,
            reason=(
                f"{len(rows)} configuration component(s) restored to the known-good recordation "
                f"of {target.name if target is not None else self.chain.baseline.name}; user data "
                "was inventoried, never written"
            ),
            faults=tuple(faults),
        )

    # -- plumbing ------------------------------------------------------------------ #
    def _inventory_user_data(self, *, captured_at: str | None = None) -> StateInventory:
        self.user_data_root.mkdir(parents=True, exist_ok=True)
        return inventory_state(self.user_data_root, captured_at=captured_at)

    def _read_boot(self) -> str | None:
        if not self.boot_marker.is_file():
            return None
        payload = json.loads(self.boot_marker.read_text(encoding="utf-8"))
        value = payload.get("active_identity")
        return value if isinstance(value, str) and value.strip() else None

    def _write_boot(self, name: str) -> str:
        """Record which identity recovery left the device on.

        A file, not a bootloader write: whether firmware honours it is
        :data:`UNCLOSED_REQUIREMENTS` and stays ``NOT_CHECKED``.
        """
        self.boot_marker.parent.mkdir(parents=True, exist_ok=True)
        self.boot_marker.write_text(
            json.dumps(
                {
                    "schema": "herizon.preview.recovery-boot/v1",
                    "active_identity": "known-good:" + name,
                    "head_digest": self.chain.head_digest,
                    "written_at": _now_utc(),
                },
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        written = self._read_boot()
        if written is None:
            raise AssertionError("recovery claimed a boot record that cannot be read back")
        return written


# --------------------------------------------------------------------------- #
# the gate, and what it cannot close
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class GateRow:
    """One HZ-070 requirement's verdict, with the command that would change it.

    ``NOT_CHECKED`` requires a literal ``command`` -- an unclosed requirement with no way to
    close it is an excuse, not a finding -- and forbids ``evidence``, because nothing was
    observed.  ``PASS`` requires ``evidence`` naming what was.
    """

    requirement: str
    verdict: str
    reason: str
    command: str = ""
    evidence: str = ""

    def __post_init__(self) -> None:
        if not str(self.requirement).strip():
            raise ValueError("requirement is required")
        if self.verdict not in GATE_VERDICTS:
            raise ValueError(f"verdict must be one of {sorted(GATE_VERDICTS)}")
        if not str(self.reason).strip():
            raise ValueError("every gate row must say why")
        if self.verdict == "PASS" and not str(self.evidence).strip():
            raise ValueError("a PASS row must name the evidence behind it")
        if self.verdict != "PASS" and str(self.evidence).strip():
            raise ValueError("only a PASS row may cite evidence")
        if self.verdict == "NOT_CHECKED":
            if not str(self.command).strip():
                raise ValueError("a NOT_CHECKED row must name the literal command that closes it")

    @property
    def success(self) -> bool:
        return self.verdict == "PASS"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": self.requirement,
            "verdict": self.verdict,
            "reason": self.reason,
            "command": self.command,
            "evidence": self.evidence,
        }

    def render(self) -> str:
        if self.verdict == "NOT_CHECKED":
            return f"{self.requirement}: NOT_CHECKED -- run `{self.command}` to close it ({self.reason})"
        return f"{self.requirement}: {self.verdict} ({self.reason})"


#: What HZ-070 cannot close in this repository, each with the one command that does.
UNCLOSED_REQUIREMENTS: tuple[GateRow, ...] = (
    GateRow(
        requirement="HZ-070 installer media boots into the recovery target",
        verdict="NOT_CHECKED",
        reason=(
            "needs the built Herizon installer image and a machine or VM to boot it on; no ISO "
            "exists in this repository and nothing in the HZ lane may launch a VM"
        ),
        command=(
            "VBoxManage startvm hz049-d13 --type headless   # boot 'Advanced options -> Rescue' "
            "from the installed GRUB, transcribe the screenshot, then grade it with "
            "li.image.vm.lab.grade_observation"
        ),
    ),
    GateRow(
        requirement="HZ-070 recovery survives a real power loss mid-apply",
        verdict="NOT_CHECKED",
        reason=(
            "transaction.py's crash_after seam proves the *recorded* window restores; it cannot "
            "prove what a half-flushed partition write leaves behind, which is li/image/chain.py's "
            "ARTIFACT_AXIS"
        ),
        command=(
            "python scripts/audit_all.sh --requirement HZ-070 --device <spare-machine>   # cut "
            "power during apply, boot the rescue target, then run "
            "li.preview.transaction.TransactionalUpdater.recover_interrupted against the device tree"
        ),
    ),
    GateRow(
        requirement="HZ-070 restores configuration on a booted device",
        verdict="NOT_CHECKED",
        reason=(
            "this boundary restores configuration inside a disposable sandbox; a real device adds "
            "the read-only root, the package transaction layer and the service manager, none of "
            "which exist here"
        ),
        command="bash scripts/li_acceptance.sh --device <installed-vm> --step hz070-recovery-config",
    ),
    GateRow(
        requirement="HZ-070 reboots to the known-good entry after recovery",
        verdict="NOT_CHECKED",
        reason=(
            "the boot record written here is a file; whether firmware and the bootloader honour it "
            "is a physical property no test in this repository can observe"
        ),
        command=(
            "VBoxManage controlvm hz049-d13 reset   # after recovery, then transcribe and grade "
            "the console screenshot with li.image.vm.lab.grade_observation"
        ),
    ),
)


@dataclass(frozen=True)
class Hz070Gate:
    """The HZ-070 verdict, recomputed from its rows.

    The construction rule *is* the requirement: a gate that declares ``PASS`` while any row is
    ``FAIL`` or ``NOT_CHECKED`` cannot be built, so ``NOT_CHECKED`` cannot render as PASS however
    a caller sets the field.  ``exit_status`` is 1 for anything but a clean PASS.
    """

    rows: tuple[GateRow, ...]
    verdict: str

    def __post_init__(self) -> None:
        if type(self.rows) is not tuple or any(not isinstance(row, GateRow) for row in self.rows):
            raise ValueError("rows must be a tuple of GateRow")
        if not self.rows:
            raise ValueError("an empty gate is not a verdict, it is an unexecuted check")
        computed = Hz070Gate.compute(self.rows)
        if self.verdict != computed:
            raise ValueError(
                f"gate verdict {self.verdict!r} does not match its rows, which say {computed!r}: "
                "NOT_CHECKED and FAIL can never be reported as PASS"
            )

    @staticmethod
    def compute(rows: Sequence[GateRow]) -> str:
        if any(row.verdict == "FAIL" for row in rows):
            return "FAIL"
        if any(row.verdict == "NOT_CHECKED" for row in rows):
            return "NOT_CHECKED"
        return "PASS"

    @property
    def exit_status(self) -> int:
        return 0 if self.verdict == "PASS" else 1

    @property
    def unclosed(self) -> tuple[str, ...]:
        return tuple(row.requirement for row in self.rows if row.verdict == "NOT_CHECKED")

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(row.requirement for row in self.rows if row.verdict == "FAIL")

    @property
    def pass_renders_forbidden(self) -> bool:
        """True only if this gate ever printed PASS over a row that is not a PASS.

        :meth:`__post_init__` makes that state unconstructable, so a report can carry this
        field as a machine-checkable proof of the rule rather than a sentence about it.
        """
        return self.verdict == "PASS" and any(row.verdict != "PASS" for row in self.rows)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": "HZ-070",
            "verdict": self.verdict,
            "exit_status": self.exit_status,
            "rows": [row.to_public_dict() for row in self.rows],
            "unclosed": list(self.unclosed),
            "failed": list(self.failed),
            "artifact_axis": dict(ARTIFACT_AXIS),
        }

    def render(self) -> str:
        lines = [f"HZ-070 gate: {self.verdict} (exit {self.exit_status})"]
        lines.extend(f"  {row.render()}" for row in self.rows)
        return "\n".join(lines)


def hz070_gate(
    closed: Sequence[GateRow] = (),
    unclosed: Sequence[GateRow] = UNCLOSED_REQUIREMENTS,
) -> Hz070Gate:
    """Assemble the gate from what was observed plus what still needs hardware.

    :data:`UNCLOSED_REQUIREMENTS` are appended as declared, so a gate built over a green test
    suite still reads ``NOT_CHECKED`` rather than quietly dropping the rows it cannot close.
    """
    rows = tuple(closed) + tuple(unclosed)
    return Hz070Gate(rows=rows, verdict=Hz070Gate.compute(rows))
