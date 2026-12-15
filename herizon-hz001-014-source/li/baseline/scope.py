"""HZ-002 -- isolated development scope: allowed files, owners, refusals.

The lane may only change the files listed in ``LANE_FILES``.  A proposed change is
refused with a structured :class:`li.hz.availability.CapabilityFault` in state
``DENIED`` -- never a bare bool -- for three distinct reasons, each with its own
code so automation can tell them apart:

``HZ_SCOPE_LIVE_TREE_FORBIDDEN``
    the change resolves into the live Line tree (or any other protected root),
    evaluated on the *resolved* path so ``..`` segments and a symlink/junction
    standing in for one cannot smuggle it past the check;
``HZ_SCOPE_PATH_NOT_ALLOWED``
    the resolved path is inside the isolated tree but not a declared lane file;
``HZ_SCOPE_SECOND_WRITER``
    the file already has a different registered single writer, or a different
    actor in this process has an outstanding claim on it.

Baseline digests are computed from the files as they exist now, never remembered.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from li.hz.availability import AvailabilityState, CapabilityFault

#: Isolated development root this lane owns files in.
REPO_ROOT = Path(__file__).resolve().parents[2]


def installed_program_dir() -> Path:
    """Return the installed product directory for the current user."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return base / "Programs" / "Local Intelligence"

#: HZ-002 hard boundary: the live Line product tree must never receive a lane edit.
LIVE_LINE_ROOT = r"E:\JE_Horizon\leadrescue\Lead_rescue\contractor-command-center"

#: Other roots that stay read-only for this lane.  ``local-intelligence`` is the
#: live release copy; the installed package directory is the running product.
PROTECTED_ROOTS: tuple[str, ...] = (
    LIVE_LINE_ROOT,
    r"E:\JE_Horizon\local-intelligence",
    str(installed_program_dir()),
)

#: Single-writer map, row for row from
#: ``docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md`` section B
#: (lane ``baseline``).  Paths are repo-relative with forward slashes.
LANE_FILES: dict[str, str] = {
    "li/baseline/__init__.py": "baseline",
    "li/baseline/reconcile.py": "baseline",
    "li/baseline/scope.py": "baseline",
    "li/baseline/rollback.py": "baseline",
    "li/baseline/lanes.py": "baseline",
    "tests/hz/test_baseline.py": "baseline",
}

#: Files every other HZ lane owns.  The lane is allowed to *read* them (they are in
#: the same worktree) but not to claim a second writer over them.
FOREIGN_LANE_FILES: dict[str, str] = {
    "li/hz/availability.py": "ROOT",
    "li/hz/values.py": "ROOT",
    "li/hz/policy.py": "ROOT",
    "li/hz/plan.py": "ROOT",
    "li/hz/receipt.py": "ROOT",
    "li/hz/envelope.py": "ROOT",
    "tests/hz/conftest.py": "ROOT",
    "tests/hz/test_hz_contracts.py": "ROOT",
}

#: Actor identifiers allowed to hold a claim.  ``OPERATOR`` is the owner; a lane agent
#: may only claim the files registered to it.
KNOWN_ACTORS: tuple[str, ...] = ("baseline", "ROOT", "OPERATOR", "windows", "release")

#: Bounded, offline test profiles for this lane.  ``argv`` is complete: nothing here
#: may broaden to ``pytest tests`` because the inherited suite is not side-effect
#: free (see :data:`EstateFinding` entries in ``li/baseline/reconcile.py``).
TEST_PROFILES: dict[str, tuple[str, ...]] = {
    "hz_baseline": (
        "python", "-m", "pytest", "tests/hz/test_baseline.py",
        "-q", "--no-header", "-p", "no:cacheprovider",
    ),
    "hz_contracts": (
        "python", "-m", "pytest", "tests/hz/test_hz_contracts.py",
        "-q", "--no-header", "-p", "no:cacheprovider",
    ),
}

#: Profiles this lane is forbidden to run without a separate gate.
FORBIDDEN_TEST_PROFILES: dict[str, str] = {
    "pytest_all": "the inherited suite writes state/ during a run; needs HZ-002 quarantine first",
}

_CAPABILITY = "hz.baseline.scope"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _path_key(raw: object) -> str:
    """Absolute, symlink-resolved, case-folded key for containment comparisons.

    ``strict=False`` resolution is deliberate: a proposal may name a file that does
    not exist yet, and ``..`` segments must still be collapsed against the real tree
    before they are compared with a protected root.
    """
    text = os.path.expandvars(os.path.expanduser(str(raw)))
    resolved = Path(os.path.realpath(text))
    return os.path.normcase(str(resolved))


def _contains(root_key: str, candidate_key: str) -> bool:
    if candidate_key == root_key:
        return True
    sep = os.sep if os.sep in root_key else "/"
    return candidate_key.startswith(root_key.rstrip("\\/") + sep)


def _resolve_components(raw: object) -> str:
    """Lexical normalisation only -- keeps an unresolvable reparse path comparable."""
    text = os.path.expandvars(os.path.expanduser(str(raw)))
    return os.path.normcase(os.path.normpath(text))


def _has_reparse_ancestor(raw: object) -> str | None:
    """Return the first ancestor of ``raw`` that is a symlink or junction."""
    path = Path(_resolve_components(raw))
    for candidate in (path, *path.parents):
        try:
            if candidate.is_symlink():
                return str(candidate)
        except OSError:  # pragma: no cover - defensive on odd Windows states
            return str(candidate)
    return None


def _denied(code: str, reason: str, next_action: str, evidence: tuple[str, ...]) -> CapabilityFault:
    return CapabilityFault(
        state=AvailabilityState.DENIED,
        capability=_CAPABILITY,
        code=code,
        reason=reason,
        owner="HEZ",
        next_action=next_action,
        message="That file change is outside what this lane is allowed to write.",
        evidence_refs=evidence,
    )


@dataclass(frozen=True)
class ScopeManifest:
    """Declared scope plus the baseline digests measured when it was built."""

    root: str
    allowed_paths: tuple[str, ...]
    owners: dict[str, str]
    baseline_digests: dict[str, str]
    test_profiles: dict[str, tuple[str, ...]]
    forbidden_profiles: dict[str, str]
    protected_roots: tuple[str, ...]
    missing_paths: tuple[str, ...] = ()
    drift: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.allowed_paths:
            raise ValueError("a scope manifest must declare at least one allowed path")
        if set(self.allowed_paths) - set(self.owners):
            raise ValueError("every allowed path needs a registered single writer")

    @property
    def fingerprint(self) -> str:
        import json

        payload = json.dumps(
            {
                "allowed": sorted(self.allowed_paths),
                "owners": dict(sorted(self.owners.items())),
                "digests": dict(sorted(self.baseline_digests.items())),
                "profiles": {k: list(v) for k, v in sorted(self.test_profiles.items())},
            },
            sort_keys=True,
        )
        return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def is_allowed(self, relative: str) -> bool:
        return relative.replace("\\", "/") in set(self.allowed_paths)


def build_scope_manifest(root: Path | str = REPO_ROOT) -> ScopeManifest:
    """Measure the lane's allowed files and their current digests."""
    root_path = Path(root).resolve()
    allowed = tuple(sorted(LANE_FILES))
    owners = dict(LANE_FILES)
    owners.update(FOREIGN_LANE_FILES)
    digests: dict[str, str] = {}
    missing: list[str] = []
    for relative in allowed:
        candidate = root_path / relative
        if candidate.is_file():
            digests[relative] = sha256_file(candidate)
        else:
            missing.append(relative)
    return ScopeManifest(
        root=str(root_path),
        allowed_paths=allowed,
        owners=owners,
        baseline_digests=digests,
        test_profiles=dict(TEST_PROFILES),
        forbidden_profiles=dict(FORBIDDEN_TEST_PROFILES),
        protected_roots=tuple(PROTECTED_ROOTS),
        missing_paths=tuple(missing),
    )


def verify_baseline(manifest: ScopeManifest) -> tuple[str, ...]:
    """Files whose live digest differs from the manifest digest (never remembered)."""
    drift: list[str] = []
    root_path = Path(manifest.root)
    for relative, recorded in sorted(manifest.baseline_digests.items()):
        candidate = root_path / relative
        if not candidate.is_file():
            drift.append(f"{relative}: missing")
            continue
        if sha256_file(candidate) != recorded:
            drift.append(f"{relative}: digest differs from manifest")
    return tuple(drift)


def check_change(
    path: object,
    actor: str,
    *,
    manifest: ScopeManifest | None = None,
    claims: dict[str, str] | None = None,
    resolver=None,
) -> CapabilityFault | None:
    """Return ``None`` when ``actor`` may write ``path``, else the structured refusal.

    ``resolver`` is injectable so a symlink/junction semantic can be proven even when
    the host denies link creation; ``claims`` is the live single-writer ledger.
    """
    manifest = manifest or build_scope_manifest()
    resolve = resolver or _path_key
    candidate_key = resolve(path)
    lexical_key = _resolve_components(path)
    evidence = (str(path), candidate_key)

    # 1. Live-tree protection, evaluated on the resolved path *and* every ancestor of
    #    the lexical path, so neither ``..`` segments nor a link defeats the refusal.
    for protected in manifest.protected_roots:
        protected_key = _path_key(protected)
        if _contains(protected_key, candidate_key) or _contains(protected_key, lexical_key):
            return _denied(
                "HZ_SCOPE_LIVE_TREE_FORBIDDEN",
                f"resolved target {candidate_key} is inside the protected live root {protected}",
                "scope.relocate_to_isolated_tree",
                evidence + (protected,),
            )
    reparse = _has_reparse_ancestor(path)
    if reparse is not None and not _contains(_path_key(manifest.root), candidate_key):
        return _denied(
            "HZ_SCOPE_LIVE_TREE_FORBIDDEN",
            f"path traverses the reparse point {reparse} and resolves outside the isolated tree",
            "scope.remove_link_and_retry",
            evidence + (reparse,),
        )

    # 2. One writer per file, from the registered ownership map.  This runs before the
    #    declared-scope test so a file belonging to another lane reports the specific
    #    reason ("that lane owns it") rather than the generic one ("outside my scope").
    if actor not in KNOWN_ACTORS:
        return _denied(
            "HZ_SCOPE_UNKNOWN_ACTOR",
            f"actor {actor!r} is not a registered writer identity",
            "scope.register_actor",
            evidence,
        )
    root_key = _path_key(manifest.root)
    relative = _relative(candidate_key, root_key)
    registered = manifest.owners.get(relative) if relative is not None else None
    if registered is not None and registered != actor:
        return _denied(
            "HZ_SCOPE_SECOND_WRITER",
            f"{relative} is registered to single writer {registered!r}, not {actor!r}",
            "scope.handoff_with_owner",
            evidence + (f"owner={registered}", f"actor={actor}"),
        )

    # 3. Declared-scope membership on the resolved path.
    if relative is None or not manifest.is_allowed(relative):
        return _denied(
            "HZ_SCOPE_PATH_NOT_ALLOWED",
            f"resolved target {candidate_key} is not one of the declared lane files",
            "scope.declare_file",
            evidence,
        )

    # 4. Live claims held inside this process for the same file.
    holder = (claims or {}).get(relative)
    if holder is not None and holder != actor:
        return _denied(
            "HZ_SCOPE_SECOND_WRITER",
            f"{relative} already has an outstanding write claim held by {holder!r}",
            "scope.wait_for_claim_release",
            evidence + (f"claim_holder={holder}", f"actor={actor}"),
        )
    return None


def require_change(
    path: object,
    actor: str,
    *,
    manifest: ScopeManifest | None = None,
    claims: dict[str, str] | None = None,
    resolver=None,
) -> str:
    """Same rule as :func:`check_change`, raising on refusal instead of returning."""
    fault = check_change(path, actor, manifest=manifest, claims=claims, resolver=resolver)
    if fault is not None:
        raise ScopeDenied(fault)
    return str(path)


def relative_of(path: object, root: object = REPO_ROOT) -> str | None:
    """Repo-relative forward-slash form of ``path`` on the resolved key."""
    return _relative(_path_key(path), _path_key(root))


def _relative(candidate_key: str, root_key: str) -> str | None:
    if not _contains(root_key, candidate_key):
        return None
    tail = candidate_key[len(root_key):].lstrip("\\/")
    return tail.replace("\\", "/")


class ScopeDenied(Exception):
    """Raised by :func:`require_change`; carries the structured refusal."""

    def __init__(self, fault: CapabilityFault) -> None:
        super().__init__(f"{fault.code}: {fault.reason}")
        self.fault = fault


__all__ = [
    "FOREIGN_LANE_FILES",
    "FORBIDDEN_TEST_PROFILES",
    "KNOWN_ACTORS",
    "LANE_FILES",
    "LIVE_LINE_ROOT",
    "PROTECTED_ROOTS",
    "REPO_ROOT",
    "TEST_PROFILES",
    "ScopeDenied",
    "ScopeManifest",
    "build_scope_manifest",
    "check_change",
    "relative_of",
    "require_change",
    "sha256_file",
    "verify_baseline",
]
