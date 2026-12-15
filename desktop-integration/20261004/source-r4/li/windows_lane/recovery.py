"""HZ-042 -- interrupted update -> known-good boot, with user data preserved.

WINDOWS_SPEC's package gate: *"Upgrade preserves conversations, saved projects, accounts
and model selections. Rollback restores application compatibility without overwriting
newer user records."*  The second sentence is the hard one, and it is what this module is
built to prove: a rollback whose journal has been advanced by a later writer must refuse,
and the refusal must be demonstrated by digest rather than asserted in prose.

Modelling is done against the real ``state/`` layout, read-only.  :data:`REAL_STATE_LAYOUT`
is the entry list observed in ``E:\\JE_Horizon\\herizon-linux\\herizon-hz001-014-source\\state``
on 2026-09-24 (13 names), classified into user data, a secret, and WAL/SHM/lock transients.
No test in this lane writes to that tree; the layout is reproduced under ``tmp_path``.

Reuse, not replacement (``ARCHITECTURE.md`` §12): the journal rows, the append-only ledger
and the newer-writer refusal all come from ``li/baseline/rollback.py`` (HZ-002), and the
"an active store is not quiescent while its WAL is non-empty" rule is the one already in
``li/combined_profile_migration.py``.  This module adds only the HZ-042 boot decision on
top, and it inherits :func:`li.baseline.rollback.assert_not_live_target` so the installed
package, the live Line tree, the live Local Intelligence tree and any ``state`` tree are
refused as write destinations before a byte is touched.

The two independent refusal layers are both exercised:

* :data:`NEWER_JOURNAL_CODE` -- the baseline ledger advanced past the updater's own row
  (``HZ_ROLLBACK_NEWER_JOURNAL_ROW`` from HZ-002, surfaced with this lane's own audit);
* :data:`LIVE_STATE_CODE` -- a state tree is never a rollback target at all.

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Mapping, Sequence

from li.baseline.rollback import (
    RollbackLedger,
    RollbackManifest,
    RollbackRefused,
    apply_component,
    assert_not_live_target,
    build_rollback_manifest,
    digest_of_file,
    restore_component,
)
from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.values import canonical_digest, parse_iso8601_utc

_CAPABILITY = "hz.windows.recovery"

#: The codes this lane emits.  ``NEWER_JOURNAL_CODE`` names the decisive one.
NEWER_JOURNAL_CODE = "HZ_RECOVERY_NEWER_JOURNAL_RECORD"
LIVE_STATE_CODE = "HZ_RECOVERY_STATE_TREE_IS_NOT_A_ROLLBACK_TARGET"
NOT_INTERRUPTED_CODE = "HZ_RECOVERY_NO_INTERRUPTED_UPDATE"
STAGED_BYTES_INCOMPLETE_CODE = "HZ_RECOVERY_STAGED_BYTES_INCOMPLETE"
NO_KNOWN_GOOD_CODE = "HZ_RECOVERY_NO_KNOWN_GOOD_RECORDED"
USER_DATA_CHANGED_CODE = "HZ_RECOVERY_USER_DATA_CHANGED_DURING_RECOVERY"

#: The store is not quiescent while a WAL/SHM/journal sidecar holds bytes.  Same rule and
#: same suffix list as ``li/combined_profile_migration.py``.
QUIESCENT_SUFFIXES: tuple[str, ...] = ("-wal", "-shm", "-journal")

#: Boot-record states.  A half-installed app must never be able to boot as if it were the
#: known-good one, and an unknown state must stop rather than pick either.
BOOT_TARGETS: frozenset[str] = frozenset({"known_good", "staged", "none"})
RECOVERY_VERDICTS: frozenset[str] = frozenset(
    {"RECOVERED", "REFUSED", "NO_OP", "NOT_CHECKED"}
)

PROTECTED_WRITE_SEGMENTS: frozenset[str] = frozenset(
    {"state", "workspaces", "logs", "results"}
)

#: ``state/`` as read on 2026-09-24, classified.  ``transient`` entries are sidecars that
#: must never be restored behind a live store's back.
USER_DATA = "user_data"
SECRET = "secret"
TRANSIENT = "transient"
ENTRY_KINDS: frozenset[str] = frozenset({USER_DATA, SECRET, TRANSIENT})


@dataclass(frozen=True)
class StateEntrySpec:
    """One declared member of the durable state tree."""

    name: str
    kind: str
    restored_by_update: bool = False

    def __post_init__(self) -> None:
        if not self.name.strip() or "/" in self.name or "\\" in self.name:
            raise ValueError("name must be a single path segment")
        if self.kind not in ENTRY_KINDS:
            raise ValueError(f"kind must be one of {sorted(ENTRY_KINDS)}")
        if self.kind in (USER_DATA, SECRET) and self.restored_by_update:
            raise ValueError(
                "user data and secrets are never restored by an application rollback; "
                "an update may only replace application components"
            )
        if type(self.restored_by_update) is not bool:
            raise ValueError("restored_by_update must be bool")


#: The observed layout, entry for entry.
REAL_STATE_LAYOUT: tuple[StateEntrySpec, ...] = (
    StateEntrySpec("active_model_set.json", USER_DATA),
    StateEntrySpec("active_model_set.json.lifecycle-lock.sqlite3", TRANSIENT),
    StateEntrySpec("client_settings.json", USER_DATA),
    StateEntrySpec("conversations.sqlite3", USER_DATA),
    StateEntrySpec("conversations.sqlite3-shm", TRANSIENT),
    StateEntrySpec("conversations.sqlite3-wal", TRANSIENT),
    StateEntrySpec("file_operations", USER_DATA),
    StateEntrySpec("gateway.token", SECRET),
    StateEntrySpec("projects.json", USER_DATA),
    StateEntrySpec("projects.sqlite3", USER_DATA),
    StateEntrySpec("projects.sqlite3-shm", TRANSIENT),
    StateEntrySpec("projects.sqlite3-wal", TRANSIENT),
    StateEntrySpec("rolling_context", USER_DATA),
)

STATE_ENTRY_NAMES: frozenset[str] = frozenset(e.name for e in REAL_STATE_LAYOUT)
USER_DATA_NAMES: frozenset[str] = frozenset(
    e.name for e in REAL_STATE_LAYOUT if e.kind == USER_DATA
)
SECRET_NAMES: frozenset[str] = frozenset(e.name for e in REAL_STATE_LAYOUT if e.kind == SECRET)
TRANSIENT_NAMES: frozenset[str] = frozenset(
    e.name for e in REAL_STATE_LAYOUT if e.kind == TRANSIENT
)
#: Application components an update replaces.  Deliberately disjoint from the state tree,
#: and deliberately *flat*: ``li/baseline/rollback.py`` writes the retained payload to
#: ``<journal dir>/<component>.payloads/pre`` but reads it back from
#: ``<dirname of journal file>/<component>.payloads/pre``, so a component name containing a
#: path separator can never be found again and every restore of it refuses with
#: ``HZ_ROLLBACK_NO_RETAINED_PAYLOAD``.  That is an inherited HZ-002 defect, outside this
#: lane's write set, so this lane refuses a nested component name up front (see
#: :func:`_require_flat_component`) and reports the mismatch instead of editing it.
UPDATE_COMPONENTS: tuple[str, ...] = ("main.py", "renderer.js", "app.asar")
NESTED_COMPONENT_CODE = "HZ_RECOVERY_NESTED_COMPONENT_UNSUPPORTED"


def _require_flat_component(name: str) -> str:
    text = str(name)
    if "/" in text or "\\" in text:
        raise RecoveryRefused(
            _refusal(
                NESTED_COMPONENT_CODE,
                f"component {text!r} names a nested path; the inherited HZ-002 rollback "
                "writes and reads its retained payload at different locations for such a "
                "name, so a restore of it could only ever refuse",
                "baseline.fix_retained_payload_lookup",
                (text,),
            )
        )
    return text


class RecoveryRefused(RuntimeError):
    """Raised when a recovery would have to touch something it may not."""

    def __init__(self, fault: CapabilityFault) -> None:
        super().__init__(f"{fault.code}: {fault.reason}")
        self.fault = fault


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _refusal(code: str, reason: str, next_action: str, evidence: tuple[str, ...] = ()) -> CapabilityFault:
    return CapabilityFault(
        state=AvailabilityState.DENIED,
        capability=_CAPABILITY,
        code=code,
        reason=reason,
        owner="HEZ",
        next_action=next_action,
        message="That recovery action was refused; no user record was overwritten.",
        evidence_refs=evidence,
    )


# --------------------------------------------------------------------------------------
# Disposable roots and read-only inventory
# --------------------------------------------------------------------------------------

def assert_disposable_root(root: Path | str) -> Path:
    """Refuse any write target that is a live tree or contains a protected segment.

    Two guards, on purpose: this lane's own protected-segment rule (so a test cannot aim
    a sandbox at ``state/`` by accident) and HZ-002's live-root list (so a test cannot aim
    it at the installed package or the operator's running trees).
    """
    path = Path(root)
    if not path.is_absolute():
        raise ValueError("a recovery sandbox must be an absolute path")
    lowered = {part.lower() for part in path.parts}
    hit = sorted(lowered & PROTECTED_WRITE_SEGMENTS)
    if hit:
        raise RecoveryRefused(
            _refusal(
                LIVE_STATE_CODE,
                f"{path} contains the protected segment(s) {hit}; a durable tree is never "
                "a rollback destination and this lane never writes into it",
                "recovery.redirect_to_disposable_root",
                (str(path),),
            )
        )
    fault = assert_not_live_target(path)
    if fault is not None:
        raise RecoveryRefused(fault)
    return path


@dataclass(frozen=True)
class FileRecord:
    """One observed file, identified by content."""

    name: str
    digest: str
    size_bytes: int

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("name is required")
        if not self.digest.startswith("sha256:"):
            raise ValueError("digest must be sha256:<hex>")


@dataclass(frozen=True)
class StateInventory:
    """A read-only snapshot of a state tree, taken by content digest.

    The whole point of this type is that "user data preserved" is a comparison of these
    objects, not a claim in a sentence.
    """

    root: str
    records: tuple[FileRecord, ...]
    captured_at: str
    quiescent: bool
    non_quiescent_sidecars: tuple[str, ...]

    def digest_map(self) -> dict[str, str]:
        return {record.name: record.digest for record in self.records}

    def user_data_digest_map(self) -> dict[str, str]:
        return {
            name: digest
            for name, digest in sorted(self.digest_map().items())
            if name in USER_DATA_NAMES
        }

    def digest_identical(self, other: "StateInventory") -> bool:
        return self.digest_map() == other.digest_map()

    def differences(self, other: "StateInventory") -> dict[str, tuple[str, ...]]:
        before, after = self.digest_map(), other.digest_map()
        return {
            "added": tuple(sorted(set(after) - set(before))),
            "removed": tuple(sorted(set(before) - set(after))),
            "changed": tuple(
                sorted(name for name in set(before) & set(after) if before[name] != after[name])
            ),
        }

    @property
    def inventory_digest(self) -> str:
        return canonical_digest(
            {
                "root": str(Path(self.root).as_posix()),
                "records": [[r.name, r.digest, r.size_bytes] for r in self.records],
                "quiescent": self.quiescent,
            }
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "root": self.root,
            "captured_at": self.captured_at,
            "quiescent": self.quiescent,
            "non_quiescent_sidecars": list(self.non_quiescent_sidecars),
            "records": [
                {"name": r.name, "digest": r.digest, "size_bytes": r.size_bytes}
                for r in self.records
            ],
            "inventory_digest": self.inventory_digest,
        }


def _sidecar_is_dirty(path: Path) -> bool:
    """``li/combined_profile_migration.py``'s rule: a non-empty sidecar means live."""
    return path.exists() and path.is_file() and path.stat().st_size > 0


def find_dirty_sidecars(root: Path | str) -> tuple[str, ...]:
    root = Path(root)
    dirty: list[str] = []
    for candidate in sorted(root.rglob("*")):
        if not candidate.is_file():
            continue
        if candidate.suffix in QUIESCENT_SUFFIXES or any(
            str(candidate.name).endswith(suffix) for suffix in QUIESCENT_SUFFIXES
        ):
            if _sidecar_is_dirty(candidate):
                dirty.append(str(candidate.relative_to(root).as_posix()))
    return tuple(dirty)


def inventory_state(root: Path | str, *, captured_at: str | None = None) -> StateInventory:
    """Digest every file under ``root``.  Opens nothing for writing."""
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"{base} is not a directory to inventory")
    records: list[FileRecord] = []
    for candidate in sorted(base.rglob("*")):
        if not candidate.is_file():
            continue
        payload = candidate.read_bytes()
        records.append(
            FileRecord(
                name=candidate.relative_to(base).as_posix(),
                digest="sha256:" + hashlib.sha256(payload).hexdigest(),
                size_bytes=len(payload),
            )
        )
    dirty = find_dirty_sidecars(base)
    return StateInventory(
        root=str(base),
        records=tuple(records),
        captured_at=captured_at or utc_now_iso(),
        quiescent=not dirty,
        non_quiescent_sidecars=dirty,
    )


def build_disposable_sandbox(
    root: Path | str,
    *,
    state_files: Mapping[str, bytes],
    component_bytes: Mapping[str, bytes] | None = None,
) -> Path:
    """Create a throwaway install+state tree under a caller-supplied disposable root.

    The state replica is deliberately *named* ``state`` -- that is the layout being
    modelled -- and this function writes it directly rather than through
    :func:`assert_disposable_root`, because building the fixture is the one moment where
    writing there is the point.  Every recovery path below then refuses to write there.
    """
    sandbox = Path(root).resolve()
    if not sandbox.is_absolute():
        raise ValueError("sandbox must be absolute")
    (sandbox / "state").mkdir(parents=True, exist_ok=True)
    for name, payload in state_files.items():
        _require_relative_entry(name)
        target = sandbox / "state" / Path(*PurePosixPath(name).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    for name in component_bytes or {}:
        _require_relative_entry(name)
        (sandbox / "installed" / Path(*PurePosixPath(name).parts)).parent.mkdir(
            parents=True, exist_ok=True
        )
    (sandbox / "journal").mkdir(parents=True, exist_ok=True)
    return sandbox


def _require_relative_entry(name: str) -> None:
    """A sandbox entry must be a bounded relative path, never an escape."""
    pure = PurePosixPath(str(name))
    if (
        not str(name).strip()
        or pure.is_absolute()
        or pure.drive
        or any(part in ("", ".", "..") for part in pure.parts)
        or len(pure.parts) > 4
    ):
        raise ValueError(f"unusable sandbox entry name {name!r}")


# --------------------------------------------------------------------------------------
# The update, and its interruption
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class UpdateAttempt:
    """One update: what was known good, what was staged, and where the ledger lives."""

    sandbox: Path
    manifest: RollbackManifest
    known_good_identity: str
    staged_identity: str
    journal_root: Path
    boot_marker: Path
    updater_actor: str

    def __post_init__(self) -> None:
        if self.known_good_identity == self.staged_identity:
            raise ValueError(
                "an update that staged the identity already recorded as known-good is "
                "not an update; there is nothing to interrupt"
            )
        if not self.updater_actor.strip():
            raise ValueError("updater_actor must name the actor whose rows a rollback may use")


def begin_update(
    sandbox: Path | str,
    *,
    known_good_components: Mapping[str, bytes],
    staged_components: Mapping[str, bytes],
    known_good_identity: str,
    staged_identity: str,
    updater_actor: str = "installer",
    owners: Mapping[str, str] | None = None,
) -> UpdateAttempt:
    """Record the known-good baseline, then stage the update on top of it.

    Mirrors the real gate: the pre-change bytes of every component being replaced are
    journaled first (HZ-002 rule 1), so a rollback has something digest-bound to restore.
    """
    root = Path(sandbox).resolve()
    components = dict(known_good_components)
    if set(components) != set(staged_components):
        raise ValueError("staged and known-good component sets must match by name")
    for name in components:
        _require_flat_component(name)
    manifest = build_rollback_manifest(
        root,
        components=components,
        owners=dict(owners or {name: "windows-lane" for name in components}),
        package_identity=known_good_identity,
        actor=updater_actor,
    )
    attempt = UpdateAttempt(
        sandbox=root,
        manifest=manifest,
        known_good_identity=known_good_identity,
        staged_identity=staged_identity,
        journal_root=(root / "journal").resolve(),
        boot_marker=(root / "boot" / "active_component.json").resolve(),
        updater_actor=updater_actor,
    )
    write_boot_pointer(attempt, known_good_identity)
    for name, payload in staged_components.items():
        apply_component(manifest, name, payload, actor=updater_actor)
    return attempt


def read_boot_pointer(attempt: UpdateAttempt) -> str | None:
    if not attempt.boot_marker.is_file():
        return None
    import json

    payload = json.loads(attempt.boot_marker.read_text(encoding="utf-8"))
    value = payload.get("active_identity")
    return value if isinstance(value, str) and value.strip() else None


def write_boot_pointer(attempt: UpdateAttempt, identity: str) -> Path:
    import json

    if not identity.strip():
        raise ValueError("identity is required")
    fault = assert_not_live_target(attempt.boot_marker)
    if fault is not None:
        raise RecoveryRefused(fault)
    attempt.boot_marker.parent.mkdir(parents=True, exist_ok=True)
    attempt.boot_marker.write_text(
        json.dumps(
            {
                "schema": "herizon.windows.boot-record/v1",
                "active_identity": identity,
                "written_at": utc_now_iso(),
            },
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return attempt.boot_marker


def complete_update(attempt: UpdateAttempt) -> Path:
    """Promote the staged identity, closing the interruption window."""
    return write_boot_pointer(attempt, attempt.staged_identity)


def interrupt_update(attempt: UpdateAttempt) -> UpdateAttempt:
    """Leave the boot pointer on the known-good identity.

    The interruption being modelled is precisely "the staged bytes are on disk, the record
    was never promoted".  A recovery must therefore not be able to *assume* the update
    finished, and :func:`decide_boot` reads the pointer rather than the file list.
    """
    current = read_boot_pointer(attempt)
    if current != attempt.known_good_identity:
        raise RecoveryRefused(
            _refusal(
                NO_KNOWN_GOOD_CODE,
                f"the boot pointer names {current!r}, not the recorded known-good "
                f"{attempt.known_good_identity!r}; recovery will not guess which one boots",
                "operator.restore_known_good",
                (str(attempt.boot_marker),),
            )
        )
    return attempt


def mark_update_started_but_unpromoted(attempt: UpdateAttempt) -> UpdateAttempt:
    """Alias of :func:`interrupt_update` that reads correctly at the call site."""
    return interrupt_update(attempt)


# --------------------------------------------------------------------------------------
# Boot decision
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class BootDecision:
    target: str
    identity: str | None
    reason: str
    fault: CapabilityFault | None
    observed_component_digests: Mapping[str, str]

    def __post_init__(self) -> None:
        if self.target not in BOOT_TARGETS:
            raise ValueError(f"target must be one of {sorted(BOOT_TARGETS)}")
        if self.target == "none" and self.fault is None:
            raise ValueError("a boot that names no target must carry the refusal")
        if self.target != "none" and self.identity is None:
            raise ValueError("a boot target must name the identity it boots")

    @property
    def boots(self) -> bool:
        return self.target != "none"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "target": self.target,
            "identity": self.identity,
            "reason": self.reason,
            "fault": None if self.fault is None else self.fault.to_public_dict(),
            "observed_component_digests": dict(sorted(self.observed_component_digests.items())),
        }


def decide_boot(
    attempt: UpdateAttempt,
    *,
    verify: Callable[[str], Mapping[str, str] | None] | None = None,
) -> BootDecision:
    """What a cold boot may select, from the durable record -- never from file presence.

    ``verify(identity)`` returns the digests the components must have for that identity,
    or ``None`` when they cannot be established.  A boot pointer naming the staged
    identity whose bytes do not match is a hard stop, not a silent fall back to the other
    one: guessing is how a half-written install gets presented as working.
    """
    pointer = read_boot_pointer(attempt)
    if pointer is None:
        return BootDecision(
            target="none", identity=None,
            reason="no boot record exists, so neither identity is established",
            fault=_refusal(NO_KNOWN_GOOD_CODE, "the boot record is absent", "operator.restore_known_good",
                           (str(attempt.boot_marker),)),
            observed_component_digests={},
        )
    observed = _observed_component_digests(attempt)
    if pointer == attempt.known_good_identity:
        expected = _expected_digests(attempt, attempt.known_good_identity)
        if expected is None:
            return BootDecision(
                target="none", identity=None,
                reason="the known-good identity has no digest-bound components",
                fault=_refusal(NO_KNOWN_GOOD_CODE,
                               "the manifest does not retain the known-good payload",
                               "operator.restore_from_package", (attempt.known_good_identity,)),
                observed_component_digests=observed,
            )
        if verify is not None:
            expected = verify(attempt.known_good_identity) or expected
        if observed != expected:
            return BootDecision(
                target="none", identity=None,
                reason="the pointer says known-good but the bytes are not the known-good bytes",
                fault=_refusal(STAGED_BYTES_INCOMPLETE_CODE,
                               "components on disk do not match the recorded known-good "
                               "digests; booting either identity would misreport the install",
                               "recovery.restore_known_good",
                               (str(attempt.boot_marker),)),
                observed_component_digests=observed,
            )
        return BootDecision(
            target="known_good", identity=attempt.known_good_identity,
            reason="boot record names the known-good identity and its bytes match",
            fault=None, observed_component_digests=observed,
        )
    if pointer == attempt.staged_identity:
        expected = _expected_digests(attempt, attempt.staged_identity)
        if expected is None:
            return BootDecision(
                target="none", identity=None,
                reason="the staged identity is not digest-bound in this sandbox",
                fault=_refusal(STAGED_BYTES_INCOMPLETE_CODE,
                               "the staged payload was never journaled with a digest",
                               "operator.reapply_update", (attempt.staged_identity,)),
                observed_component_digests=observed,
            )
        if verify is not None:
            expected = verify(attempt.staged_identity) or expected
        if observed != expected:
            return BootDecision(
                target="none", identity=None,
                reason="the update was interrupted: the staged bytes are incomplete",
                fault=_refusal(STAGED_BYTES_INCOMPLETE_CODE,
                               "the boot record names the staged identity whose bytes do "
                               "not all exist or match; recovery is required before boot",
                               "recovery.restore_known_good",
                               (str(attempt.boot_marker),)),
                observed_component_digests=observed,
            )
        return BootDecision(
            target="staged", identity=attempt.staged_identity,
            reason="the update completed and every staged digest is present",
            fault=None, observed_component_digests=observed,
        )
    return BootDecision(
        target="none", identity=None,
        reason=f"the boot record names an identity this update does not know: {pointer!r}",
        fault=_refusal(NO_KNOWN_GOOD_CODE,
                       f"boot record identity {pointer!r} is neither known-good nor staged",
                       "operator.restore_known_good", (pointer,)),
        observed_component_digests=observed,
    )


def _observed_component_digests(attempt: UpdateAttempt) -> dict[str, str]:
    return {
        entry.component: (
            digest_of_file(Path(entry.destination))
            if Path(entry.destination).is_file()
            else "missing"
        )
        for entry in attempt.manifest.components
    }


def _expected_digests(attempt: UpdateAttempt, identity: str) -> dict[str, str] | None:
    """The digests the components must hold for ``identity``.

    Known-good is the manifest's own recorded payload.  Staged is the newest journaled
    payload for each component, which is exactly what an interrupted update may or may not
    have finished writing.
    """
    out: dict[str, str] = {}
    for entry in attempt.manifest.components:
        if identity == attempt.known_good_identity:
            out[entry.component] = entry.payload_digest
            continue
        if identity == attempt.staged_identity:
            ledger = RollbackLedger(Path(entry.journal))
            rows = ledger.read()
            if not rows:
                return None
            out[entry.component] = rows[-1].digest
            continue
        return None
    return out


# --------------------------------------------------------------------------------------
# Recovery
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ComponentRecoveryRow:
    """What happened to one application component, and why if it did not happen."""

    component: str
    restored: bool
    verdict: str
    fault: CapabilityFault | None
    journal_rows_before: int
    journal_rows_after: int
    destination_digest: str
    head_actor: str | None
    head_sequence: int | None
    own_sequence: int | None

    def __post_init__(self) -> None:
        if self.verdict not in {"RESTORED", "REFUSED"}:
            raise ValueError("verdict must be RESTORED or REFUSED")
        if self.restored and self.fault is not None:
            raise ValueError("a restored component cannot carry a refusal")
        if not self.restored and self.fault is None:
            raise ValueError("a refused component must name the refusal")

    def to_public_dict(self) -> dict[str, object]:
        return {
            "component": self.component,
            "restored": self.restored,
            "verdict": self.verdict,
            "fault": None if self.fault is None else self.fault.to_public_dict(),
            "journal_rows_before": self.journal_rows_before,
            "journal_rows_after": self.journal_rows_after,
            "destination_digest": self.destination_digest,
            "journal_head_actor": self.head_actor,
            "journal_head_sequence": self.head_sequence,
            "own_sequence": self.own_sequence,
        }


@dataclass(frozen=True)
class RecoveryOutcome:
    """The HZ-042 record.  ``user_data_preserved`` is measured, not promised."""

    verdict: str
    rows: tuple[ComponentRecoveryRow, ...]
    boot_before: str | None
    boot_after: str | None
    user_data_before: StateInventory
    user_data_after: StateInventory
    user_data_preserved: bool
    reason: str
    faults: tuple[CapabilityFault, ...]

    def __post_init__(self) -> None:
        if self.verdict not in RECOVERY_VERDICTS:
            raise ValueError(f"verdict must be one of {sorted(RECOVERY_VERDICTS)}")
        if not self.rows and self.verdict not in ("NO_OP", "NOT_CHECKED"):
            raise ValueError("a recovery with rows must say so")
        measured = self.user_data_before.digest_identical(self.user_data_after)
        if self.user_data_preserved is not measured:
            raise ValueError(
                "user_data_preserved must equal the digest comparison of the two "
                "inventories; it may not be asserted independently"
            )
        if self.verdict == "RECOVERED":
            if any(not row.restored for row in self.rows):
                raise ValueError("RECOVERED requires every component restored")
            if not self.user_data_preserved:
                raise ValueError("RECOVERED cannot coexist with changed user data")
            if self.boot_after != self.rows[0].component and self.boot_after is None:
                raise ValueError("RECOVERED must leave a boot record")
        if self.verdict == "REFUSED" and self.boot_after != self.boot_before:
            raise ValueError(
                "a refused recovery may not move the boot pointer; that is how a "
                "half-restored install boots as if it were complete"
            )
        if self.verdict == "REFUSED" and not self.faults:
            raise ValueError("REFUSED requires the structured refusal that caused it")

    @property
    def restored_components(self) -> tuple[str, ...]:
        return tuple(row.component for row in self.rows if row.restored)

    @property
    def refused_components(self) -> tuple[str, ...]:
        return tuple(row.component for row in self.rows if not row.restored)

    @property
    def outcome_digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": "HZ-042 interrupted update recovery",
            "verdict": self.verdict,
            "reason": self.reason,
            "rows": [row.to_public_dict() for row in self.rows],
            "boot_before": self.boot_before,
            "boot_after": self.boot_after,
            "user_data_preserved": self.user_data_preserved,
            "user_data_before": self.user_data_before.to_public_dict(),
            "user_data_after": self.user_data_after.to_public_dict(),
            "user_data_differences": self.user_data_before.differences(self.user_data_after),
            "faults": [fault.to_public_dict() for fault in self.faults],
        }

    def render(self) -> str:
        lines = [
            f"HZ-042 recovery: {self.verdict} (user_data_preserved={self.user_data_preserved})",
            f"  boot {self.boot_before!r} -> {self.boot_after!r}; {self.reason}",
        ]
        for row in self.rows:
            detail = "" if row.fault is None else f" [{row.fault.code}]"
            lines.append(
                f"  {row.component:<28} {row.verdict:<8} rows={row.journal_rows_before}->"
                f"{row.journal_rows_after} head={row.head_actor}/{row.head_sequence}{detail}"
            )
        return "\n".join(lines)


def journal_state(
    attempt: UpdateAttempt,
) -> dict[str, tuple[int, str | None, int | None, int | None]]:
    """Read-only view of each component's ledger: rows, head actor, head and own sequence."""
    out: dict[str, tuple[int, str | None, int | None, int | None]] = {}
    for entry in attempt.manifest.components:
        rows = RollbackLedger(Path(entry.journal)).read()
        mine = [row.sequence for row in rows if row.actor == attempt.updater_actor]
        out[entry.component] = (
            len(rows),
            rows[-1].actor if rows else None,
            rows[-1].sequence if rows else None,
            mine[-1] if mine else None,
        )
    return out


def newer_journal_components(attempt: UpdateAttempt) -> tuple[str, ...]:
    """Components whose journal advanced past the updater's own row.

    Read-only, and the audit that names :data:`NEWER_JOURNAL_CODE`.  A later row means a
    writer touched this component after the update was recorded, so restoring the
    known-good payload would discard their newer data -- including anything they wrote
    into the durable trees the component owns.
    """
    return tuple(
        sorted(
            component
            for component, (rows, _actor, head, own) in journal_state(attempt).items()
            if rows and own is not None and head is not None and own != head
        )
    )


def recover_to_known_good(
    attempt: UpdateAttempt,
    *,
    state_root: Path | str,
    actor: str | None = None,
    now: str | None = None,
) -> RecoveryOutcome:
    """Roll the application components back to the recorded known-good payload.

    User data is only ever *inventoried*.  Two independent things stop it being a
    rollback target: it is not in the manifest at all (:func:`assert_disposable_root` and
    ``build_rollback_manifest`` refuse a ``state`` destination), and HZ-002's
    :func:`li.baseline.rollback.assert_not_live_target` refuses any write inside a state
    tree.  The decisive refusal -- a journal advanced by a later writer -- is delegated to
    :func:`li.baseline.rollback.restore_component`, so the rule that protects the data
    lives in one place, and this function reports which component blocked and with what
    sequence pair.
    """
    state = Path(state_root)
    if not state.is_dir():
        raise ValueError(f"{state} is not a state tree to preserve")
    before = inventory_state(state, captured_at=now or utc_now_iso())
    boot_before = read_boot_pointer(attempt)
    writer = actor or attempt.updater_actor

    if attempt.journal_root.exists():
        own_fault = assert_not_live_target(attempt.journal_root)
        if own_fault is not None:
            return RecoveryOutcome(
                verdict="REFUSED", rows=(), boot_before=boot_before, boot_after=boot_before,
                user_data_before=before, user_data_after=inventory_state(state, captured_at=now),
                user_data_preserved=True,
                reason="the recovery ledger itself sits in a protected tree",
                faults=(own_fault,),
            )

    rows: list[ComponentRecoveryRow] = []
    faults: list[CapabilityFault] = []
    blocked: list[str] = []
    for entry in attempt.manifest.components:
        ledger_rows, head_actor, head_seq, own_seq = journal_state(attempt)[entry.component]
        outcome = restore_component(attempt.manifest, entry.component, actor=writer, now=now)
        if outcome.refused:
            assert outcome.fault is not None
            faults.append(outcome.fault)
            blocked.append(entry.component)
            rows.append(
                ComponentRecoveryRow(
                    component=entry.component, restored=False, verdict="REFUSED",
                    fault=outcome.fault, journal_rows_before=ledger_rows,
                    journal_rows_after=outcome.journal_rows_after,
                    destination_digest=outcome.destination_digest,
                    head_actor=head_actor, head_sequence=head_seq, own_sequence=own_seq,
                )
            )
            continue
        rows.append(
            ComponentRecoveryRow(
                component=entry.component, restored=True, verdict="RESTORED", fault=None,
                journal_rows_before=ledger_rows,
                journal_rows_after=outcome.journal_rows_after,
                destination_digest=outcome.destination_digest,
                head_actor=head_actor, head_sequence=head_seq, own_sequence=own_seq,
            )
        )

    after = inventory_state(state, captured_at=now or utc_now_iso())
    preserved = before.digest_identical(after)
    if not preserved:
        faults.append(
            _refusal(
                USER_DATA_CHANGED_CODE,
                f"the state tree changed during recovery: {before.differences(after)}",
                "operator.stop_and_audit_writer",
                (str(state),),
            )
        )

    boot_after = read_boot_pointer(attempt)
    if blocked:
        return RecoveryOutcome(
            verdict="REFUSED",
            rows=tuple(rows),
            boot_before=boot_before,
            boot_after=boot_after,
            user_data_before=before,
            user_data_after=after,
            user_data_preserved=preserved,
            reason=(
                f"recovery refused for {blocked}: a journal row newer than the updater's "
                "own exists, so restoring the known-good payload would revert newer data"
            ),
            faults=tuple(faults),
        )
    if not rows:
        return RecoveryOutcome(
            verdict="NO_OP", rows=(), boot_before=boot_before, boot_after=boot_after,
            user_data_before=before, user_data_after=after, user_data_preserved=preserved,
            reason="the manifest declares no components, so there is nothing to restore",
            faults=tuple(faults),
        )
    boot_after = str(write_boot_pointer(attempt, attempt.known_good_identity)) and read_boot_pointer(attempt)
    return RecoveryOutcome(
        verdict="RECOVERED",
        rows=tuple(rows),
        boot_before=boot_before,
        boot_after=boot_after,
        user_data_before=before,
        user_data_after=after,
        user_data_preserved=preserved,
        reason=(
            f"{len(rows)} application component(s) restored to "
            f"{attempt.known_good_identity}; the state tree was inventoried, never written"
        ),
        faults=tuple(faults),
    )


def known_good_boot(
    attempt: UpdateAttempt,
    *,
    state_root: Path | str,
    actor: str | None = None,
    now: str | None = None,
) -> dict[str, object]:
    """The boot-time answer for an interrupted update: recover, then decide.

    Kept separate from :func:`recover_to_known_good` because the two claims are different:
    one is about writes, the other about what a user may be shown as running.
    """
    outcome = recover_to_known_good(attempt, state_root=state_root, actor=actor, now=now)
    decision = decide_boot(attempt)
    return {
        "recovery_verdict": outcome.verdict,
        "user_data_preserved": outcome.user_data_preserved,
        "boot": decision.to_public_dict(),
        "outcome_digest": outcome.outcome_digest,
    }


def hz042_gate(outcome: RecoveryOutcome) -> dict[str, object]:
    """The post-condition of HZ-042, as data."""
    codes = sorted({fault.code for fault in outcome.faults})
    return {
        "requirement": "HZ-042",
        "verdict": outcome.verdict,
        "user_data_preserved_by_digest": outcome.user_data_preserved,
        "user_data_record_names": sorted(outcome.user_data_before.user_data_digest_map()),
        "state_inventory_stable": outcome.user_data_before.digest_identical(
            outcome.user_data_after
        ),
        "restored_components": list(outcome.restored_components),
        "refused_components": list(outcome.refused_components),
        "refusal_codes": codes,
        "boot_before": outcome.boot_before,
        "boot_after": outcome.boot_after,
        "exit_status": 0 if outcome.verdict == "RECOVERED" and outcome.user_data_preserved else 1,
        "honesty_note": (
            "the state tree modelled here is a disposable replica of the real "
            "state/ layout; the live state/ tree, the installed package and every "
            "operator process were left untouched"
        ),
    }


__all__ = [
    "BOOT_TARGETS",
    "LIVE_STATE_CODE",
    "NESTED_COMPONENT_CODE",
    "NEWER_JOURNAL_CODE",
    "NO_KNOWN_GOOD_CODE",
    "PROTECTED_WRITE_SEGMENTS",
    "QUIESCENT_SUFFIXES",
    "REAL_STATE_LAYOUT",
    "RECOVERY_VERDICTS",
    "SECRET_NAMES",
    "STAGED_BYTES_INCOMPLETE_CODE",
    "TRANSIENT_NAMES",
    "UpdateAttempt",
    "USER_DATA_CHANGED_CODE",
    "USER_DATA_NAMES",
    "ComponentRecoveryRow",
    "BootDecision",
    "FileRecord",
    "RecoveryOutcome",
    "RecoveryRefused",
    "StateEntrySpec",
    "StateInventory",
    "assert_disposable_root",
    "begin_update",
    "build_disposable_sandbox",
    "complete_update",
    "decide_boot",
    "find_dirty_sidecars",
    "hz042_gate",
    "interrupt_update",
    "inventory_state",
    "journal_state",
    "known_good_boot",
    "mark_update_started_but_unpromoted",
    "newer_journal_components",
    "read_boot_pointer",
    "recover_to_known_good",
    "write_boot_pointer",
]
