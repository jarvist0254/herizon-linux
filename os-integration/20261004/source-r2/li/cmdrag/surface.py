"""What is actually surfaceable in this build — HZ-046.

ARCHITECTURE §13 non-negotiable #2 (as the lane brief states it): a command is **never**
marked supported because it merely appears in ``PATH``.  This module is the only place in
:mod:`li.cmdrag` that turns inventory plus manifests into a claim, and it is a strict
three-way classifier:

``exact``
    a passive :class:`~li.cmdrag.manifest.CommandManifest` exists, its ``exe_path`` is
    the path the inventory actually observed, and the record still hashes to the digest
    that was filed.  Only here is command text handed to a caller, and only with
    ``state=AVAILABLE``.
``needs_manifest``
    installed but not manifested — an *absent* manifest.  State is ``NOT_CHECKED``, which
    :data:`li.hz.availability.NON_SUCCESS_STATES` already forbids as success, and the
    decision carries no command text at all.
``unsupported``
    a manifest exists but no longer corresponds to the installed command (path moved,
    record tampered/stale), or the manifest names something that is not installed.

Two structural guarantees, both tested:

* :meth:`SurfaceDecision.__post_init__` refuses any decision whose state is a
  non-success state *and* which carries command text, so ``NOT_CHECKED`` cannot be
  rendered as success even by a hand-built record;
* the operator copy (:attr:`~SurfaceDecision.reason`) is passed through
  :func:`assert_no_success_claim` at construction, and :meth:`SurfaceDecision.render`
  emits only a fixed ``name: classification (code) [state]`` line — there is no free
  text in the rendered claim for ``supported``/``ready`` to hide in.

A successful help probe changes nothing here: probe output is not a manifest, so a
probed-but-unmanifested command stays ``needs_manifest``.
"""
from __future__ import annotations

import collections.abc
import re
from dataclasses import dataclass
from typing import Mapping

from li.hz.availability import (
    NON_SUCCESS_STATES,
    OWNER_HEZ,
    AvailabilityState,
    CapabilityFault,
)
from li.cmdrag.inventory import Inventory
from li.cmdrag.manifest import CommandManifest, digest_matches
from li.cmdrag.probes import ProbeBatch

SURFACE_EXACT = "exact"
SURFACE_NEEDS_MANIFEST = "needs_manifest"
SURFACE_UNSUPPORTED = "unsupported"
SURFACE_CLASSIFICATIONS: tuple[str, ...] = (SURFACE_EXACT, SURFACE_NEEDS_MANIFEST, SURFACE_UNSUPPORTED)

#: The one legal state per classification.  A caller may not relabel a decision by
#: handing in a friendlier state with the same classification.
SURFACE_STATE_TABLE: dict[str, AvailabilityState] = {
    SURFACE_EXACT: AvailabilityState.AVAILABLE,
    SURFACE_NEEDS_MANIFEST: AvailabilityState.NOT_CHECKED,
    SURFACE_UNSUPPORTED: AvailabilityState.UNAVAILABLE,
}

#: Wording that would turn a non-success state into a success claim.  Matched as whole
#: words so ``unsupported`` never trips its own guard.
SUCCESS_TOKENS: tuple[str, ...] = (
    "supported",
    "ready",
    "available",
    "works",
    "ok",
    "verified working",
    "can run",
)
_SUCCESS_RE = re.compile(
    r"\b(" + "|".join(re.escape(token) for token in SUCCESS_TOKENS) + r")\b", re.I
)

CODE_STALE_DIGEST = "CMDRAG_MANIFEST_STALE"
CODE_PATH_MOVED = "CMDRAG_MANIFEST_PATH_MOVED"
CODE_NOT_INSTALLED = "CMDRAG_NOT_INSTALLED"
CODE_NEEDS_MANIFEST = "CMDRAG_MANIFEST_NOT_CHECKED"
CODE_PROBE_NOT_MANIFEST = "CMDRAG_PROBE_IS_NOT_A_MANIFEST"


class SurfaceError(ValueError):
    """A surface decision that would claim more than this build observed."""


def assert_no_success_claim(state: AvailabilityState, text: str) -> str:
    """Reject rendered prose that implies success for a state which is not success."""
    if state.value not in NON_SUCCESS_STATES:
        return text
    match = _SUCCESS_RE.search(text)
    if match is not None:
        raise SurfaceError(
            f"{state.value} cannot be rendered as success (found {match.group(1)!r}): {text!r}"
        )
    return text


@dataclass(frozen=True)
class SurfaceDecision:
    """One command's honest classification."""

    name: str
    classification: str
    state: AvailabilityState
    command_text: str | None = None
    code: str | None = None
    reason: str | None = None
    manifest_digest: str | None = None
    exe_path: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise SurfaceError("name is required")
        if self.classification not in SURFACE_CLASSIFICATIONS:
            raise SurfaceError(f"classification must be one of {SURFACE_CLASSIFICATIONS}")
        if not isinstance(self.state, AvailabilityState):
            raise SurfaceError("state must be an AvailabilityState")
        expected = SURFACE_STATE_TABLE[self.classification]
        if self.state is not expected:
            raise SurfaceError(
                f"{self.classification} carries state {expected.value}, not {self.state.value}"
            )
        # The load-bearing rule: NOT_CHECKED / UNAVAILABLE can never hold command text,
        # so there is nothing for a caller to put on a command line.
        if self.state.value in NON_SUCCESS_STATES and self.command_text is not None:
            raise SurfaceError(
                f"{self.state.value} may not carry command text; that is a success claim"
            )
        if self.classification == SURFACE_EXACT and self.command_text != self.name:
            raise SurfaceError("an exact decision must carry the inventory's own command text")
        if self.classification != SURFACE_EXACT and (self.code is None or self.reason is None):
            raise SurfaceError("a non-exact decision must name a code and a reason")
        if self.reason is not None:
            # Operator copy is checked before it can ever reach a panel: a NOT_CHECKED
            # decision whose reason reads like a success claim is refused at construction.
            assert_no_success_claim(self.state, self.reason)
        if self.command_text is not None and self.command_text != self.name:
            raise SurfaceError("command_text must be the inventory's own exact text")

    @property
    def allowed(self) -> bool:
        return self.state.value not in NON_SUCCESS_STATES

    @property
    def surfaceable(self) -> bool:
        return self.classification == SURFACE_EXACT

    def fault(self) -> CapabilityFault | None:
        if self.state.value not in NON_SUCCESS_STATES:
            return None
        return CapabilityFault(
            state=self.state,
            capability="cmdrag.command_surface",
            code=self.code or "CMDRAG_NOT_CHECKED",
            reason=self.reason or "not observed",
            owner=OWNER_HEZ,
            next_action="cmdrag.capture_manifest",
            evidence_refs=tuple(filter(None, (f"manifest://{self.name}", self.manifest_digest))),
        )

    def render(self) -> str:
        # Only the claim part is a claim; the command name is data (a command could be
        # called ``ok``) and must not be able to trip the guard on its own.
        claim = (
            self.classification
            if self.code is None
            else f"{self.classification} ({self.code})"
        )
        assert_no_success_claim(self.state, claim)
        return f"{self.name}: {claim} [{self.state.value}]"

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "classification": self.classification,
            "state": self.state.value,
            "command_text": self.command_text,
            "code": self.code,
            "reason": self.reason,
            "manifest_digest": self.manifest_digest,
            "exe_path": self.exe_path,
            "allowed": self.allowed,
            "rendered": self.render(),
        }


@dataclass(frozen=True)
class SurfaceReport:
    """Every command this build can talk about, classified once."""

    decisions: tuple[SurfaceDecision, ...] = ()
    coverage_total: int = 0
    coverage_manifested: int = 0
    notice: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.decisions, tuple) or any(
            not isinstance(d, SurfaceDecision) for d in self.decisions
        ):
            raise SurfaceError("decisions must be a tuple of SurfaceDecision")
        names = [d.name for d in self.decisions]
        if len(names) != len(set(names)):
            raise SurfaceError("duplicate command in surface report")
        exact = self.count(SURFACE_EXACT)
        if exact > self.coverage_manifested:
            raise SurfaceError(
                "more commands surfaced than manifests filed: PATH presence is not a manifest"
            )
        if self.coverage_manifested > self.coverage_total:
            raise SurfaceError("manifested cannot exceed total")
        if not self.notice:
            raise SurfaceError("a surface report must carry the partial-coverage notice")

    def count(self, classification: str) -> int:
        return sum(1 for d in self.decisions if d.classification == classification)

    def decision_for(self, name: str) -> SurfaceDecision | None:
        for decision in self.decisions:
            if decision.name == name:
                return decision
        return None

    def exact_commands(self) -> tuple[str, ...]:
        """The only command texts this build will hand to a caller."""
        return tuple(d.command_text for d in self.decisions if d.command_text is not None)

    def summary(self) -> dict[str, int]:
        return {key: self.count(key) for key in SURFACE_CLASSIFICATIONS}

    def render_lines(self) -> tuple[str, ...]:
        return tuple(d.render() for d in self.decisions)

    def to_public_dict(self) -> dict[str, object]:
        return {
            "summary": self.summary(),
            "coverage": {
                "total": self.coverage_total,
                "manifested": self.coverage_manifested,
                "needs_manifest": self.count(SURFACE_NEEDS_MANIFEST),
                "unsupported": self.count(SURFACE_UNSUPPORTED),
            },
            "notice": self.notice,
            "decisions": [d.to_public_dict() for d in self.decisions],
        }


def classify_command(
    name: str,
    *,
    inventory: Inventory,
    manifests: Mapping[str, CommandManifest],
    expected_digest: str | None = None,
) -> SurfaceDecision:
    """Classify one command name against the inventory plus the passive manifests."""
    if not isinstance(name, str) or not name:
        raise SurfaceError("name is required")
    entry = inventory.entry_for(name)
    manifest = manifests.get(name)

    if manifest is None:
        if entry is None:
            return SurfaceDecision(
                name=name,
                classification=SURFACE_UNSUPPORTED,
                state=AvailabilityState.UNAVAILABLE,
                code=CODE_NOT_INSTALLED,
                reason="neither installed nor manifested; there is nothing to surface",
            )
        return SurfaceDecision(
            name=name,
            classification=SURFACE_NEEDS_MANIFEST,
            state=AvailabilityState.NOT_CHECKED,
            code=CODE_NEEDS_MANIFEST,
            reason="present on disk only; no passive manifest was captured",
            exe_path=entry.exe_path,
        )

    if entry is None:
        return SurfaceDecision(
            name=name,
            classification=SURFACE_UNSUPPORTED,
            state=AvailabilityState.UNAVAILABLE,
            code=CODE_NOT_INSTALLED,
            reason="a manifest exists but the command is not in the scanned inventory",
            manifest_digest=manifest.digest,
            exe_path=manifest.exe_path,
        )

    if entry.exe_path != manifest.exe_path:
        return SurfaceDecision(
            name=name,
            classification=SURFACE_UNSUPPORTED,
            state=AvailabilityState.UNAVAILABLE,
            code=CODE_PATH_MOVED,
            reason=(
                "the manifest describes a different executable than the one now installed"
            ),
            manifest_digest=manifest.digest,
            exe_path=entry.exe_path,
        )

    if expected_digest is not None and not digest_matches(manifest, expected_digest):
        return SurfaceDecision(
            name=name,
            classification=SURFACE_UNSUPPORTED,
            state=AvailabilityState.UNAVAILABLE,
            code=CODE_STALE_DIGEST,
            reason="the filed manifest digest no longer matches the record",
            manifest_digest=manifest.digest,
            exe_path=entry.exe_path,
        )

    return SurfaceDecision(
        name=name,
        classification=SURFACE_EXACT,
        state=AvailabilityState.AVAILABLE,
        command_text=entry.name,
        manifest_digest=manifest.digest,
        exe_path=entry.exe_path,
    )


def classify_surface(
    inventory: Inventory,
    manifests: Mapping[str, CommandManifest],
    *,
    expected_digests: Mapping[str, str] | None = None,
    probe_batch: ProbeBatch | None = None,
) -> SurfaceReport:
    """Classify every inventory command plus every manifested name.

    ``probe_batch`` is accepted so a caller can record that probing happened, but it is
    deliberately **not** an input to any classification: probe output is not a manifest
    and cannot promote a command out of ``needs_manifest``.
    """
    if not isinstance(inventory, Inventory):
        raise SurfaceError("inventory must be a li.cmdrag.inventory.Inventory")
    if not isinstance(manifests, collections.abc.Mapping):
        raise SurfaceError("manifests must be a mapping of name -> CommandManifest")
    expected = dict(expected_digests or {})
    for name in expected:
        if not isinstance(name, str) or not name:
            raise SurfaceError("expected_digests keys must be command names")

    order: list[str] = [entry.name for entry in inventory.entries]
    for name in sorted(manifests):
        if name not in order:
            order.append(name)

    decisions = tuple(
        classify_command(
            name,
            inventory=inventory,
            manifests=manifests,
            expected_digest=expected.get(name),
        )
        for name in order
    )
    coverage = inventory.coverage()
    if probe_batch is not None:
        # Belt and braces on the rule above: if a probed command somehow came out of this
        # report as ``exact``, the probe has just manufactured support, so refuse.
        for result in probe_batch.results:
            decision = next((d for d in decisions if d.name == result.name), None)
            if decision is not None and decision.classification == SURFACE_EXACT:
                raise SurfaceError(
                    f"{result.name}: an executed help probe cannot make a command exact"
                )
    return SurfaceReport(
        decisions=decisions,
        coverage_total=coverage.total,
        coverage_manifested=coverage.manifested,
        notice=coverage.notice,
    )


def probe_advisories(probe_batch: ProbeBatch) -> tuple[SurfaceDecision, ...]:
    """Record accepted probe output as ``needs_manifest`` — never as support.

    Kept separate from :func:`classify_surface` so the "probing cannot manufacture
    support" rule is visible in one place and directly testable.
    """
    if not isinstance(probe_batch, ProbeBatch):
        raise SurfaceError("probe_batch must be a ProbeBatch")
    return tuple(
        SurfaceDecision(
            name=result.name,
            classification=SURFACE_NEEDS_MANIFEST,
            state=AvailabilityState.NOT_CHECKED,
            code=CODE_PROBE_NOT_MANIFEST,
            reason="help output was observed, but a probe is not a passive manifest",
            exe_path=result.exe_path,
        )
        for result in probe_batch.results
    )
