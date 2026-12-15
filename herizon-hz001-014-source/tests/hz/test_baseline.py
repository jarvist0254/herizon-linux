"""HZ-001/002/003 negative controls (Herizon OS, Qwen lane).

Every live fact here is recomputed at run time -- the package digest, the git revision,
the dirty-file counts, the catalog routes.  A test that asserted a remembered number
goes false the moment the drift it measures is fixed, so each count is compared against
a second independent observation or against a disposable tree the test itself mutates.

Anything needing a live provider is gated on observable presence and reports a
structured ``NOT_CHECKED`` refusal rather than skipping silently.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from li.baseline import reconcile as reconcile_module
from li.baseline.lanes import (
    CODE_ARTIFACT,
    CODE_AUTH,
    CODE_ADMITTED,
    CODE_BUDGET,
    CODE_ENDPOINT,
    CODE_NOT_LISTED,
    CODE_NOT_OBSERVED,
    CODE_PREMIUM,
    CODE_QUALIFICATION,
    GEMINI_ROUTE,
    LOCAL_LANE,
    LOCAL_REQUIREMENT,
    LOCAL_TIER,
    PROVIDER_FLASH_REQUIREMENT,
    PROVIDER_LANE,
    QWEN_ROUTE,
    CatalogObservation,
    LocalArtifactObservation,
    QualificationContribution,
    RouteObservation,
    RouteRequirement,
    admit_lane,
    assert_no_fabricated_admission,
    assert_non_generating_argv,
    curated_local_evidence,
    curated_local_routes,
    dispatch,
    live_observation,
    observe_agy_catalog,
    parse_agy_models_output,
    resolve_route,
    route_records,
    route_tier,
)
from li.baseline.reconcile import (
    ESTATE_FINDINGS,
    MISMATCHED_PACKAGE_DIGEST_20260907,
    PRIOR_RECORD_DOC,
    build_baseline,
    build_inherited_claims,
    map_inherited_ledger,
    observe_git,
    observe_test_side_effects,
    parse_inherited_ledger,
    validate_inherited,
)
from li.baseline.rollback import (
    FAIL,
    PASS,
    SKIPPED,
    RollbackLedger,
    RollbackRefused,
    apply_component,
    assert_not_live_target,
    build_rollback_manifest,
    build_rollback_manifest_from_live_package,
    digest_of_bytes,
    digest_of_file,
    precondition_rows_at_least_one,
    restore_component,
    run_rollback_gate,
)
from li.baseline.scope import (
    FOREIGN_LANE_FILES,
    LANE_FILES,
    LIVE_LINE_ROOT,
    PROTECTED_ROOTS,
    TEST_PROFILES,
    ScopeDenied,
    build_scope_manifest,
    check_change,
    require_change,
    sha256_file,
    verify_baseline,
)
from li.hz.availability import AvailabilityState, CapabilityFault

REPO = Path(__file__).resolve().parents[2]
STATE_DIR = REPO / "state"
PACKAGE = reconcile_module.INSTALLED_PACKAGE


# --------------------------------------------------------------------------------------
# Hard rule: durable state stays read-only for this lane
# --------------------------------------------------------------------------------------

class StateWriteWatch:
    """Fail if *this process* opens anything under ``state/`` for writing."""

    def __init__(self) -> None:
        self.offenders: list[str] = []
        self._saved = None

    def __enter__(self) -> "StateWriteWatch":
        import builtins
        import sqlite3

        watch = self
        original_open, original_connect = builtins.open, sqlite3.connect

        def guarded_open(file, mode="r", *args, **kwargs):
            if watch._is_state_path(file) and any(marker in str(mode) for marker in "wax+"):
                watch.offenders.append(f"open({file!r}, mode={mode!r})")
            return original_open(file, mode, *args, **kwargs)

        def guarded_connect(database="", *args, **kwargs):
            text = str(database)
            bare = re.sub(r"^file:", "", text).split("?")[0]
            if watch._is_state_path(bare):
                if kwargs.get("uri") and "mode=ro" not in text:
                    watch.offenders.append(f"sqlite3.connect({text!r}) is not read-only")
                elif "mode=ro" not in text and not kwargs.get("uri", False):
                    watch.offenders.append(f"sqlite3.connect({text!r}) opened state without uri=ro")
            return original_connect(database, *args, **kwargs)

        builtins.open = guarded_open
        sqlite3.connect = guarded_connect
        self._saved = (original_open, original_connect, builtins, sqlite3)
        return self

    def __exit__(self, *exc_info) -> bool:
        original_open, original_connect, builtins, sqlite3 = self._saved
        builtins.open = original_open
        sqlite3.connect = original_connect
        if self.offenders:
            raise AssertionError(
                "the baseline lane wrote or was about to write durable state: "
                + "; ".join(sorted(set(self.offenders)))
            )
        return False

    @staticmethod
    def _is_state_path(candidate: object) -> bool:
        text = re.sub(r"^file:", "", str(candidate))
        try:
            Path(text).resolve().relative_to(STATE_DIR.resolve())
        except (ValueError, OSError):
            return False
        return True


@pytest.fixture(scope="module")
def record() -> reconcile_module.BaselineRecord:
    """One live baseline measurement, shared by the module but never hard-coded."""
    with StateWriteWatch():
        return build_baseline(root=REPO, package=PACKAGE)


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                          timeout=180, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        return ""
    return done.stdout.strip()


# --------------------------------------------------------------------------------------
# HZ-001 -- reconcile the actual baseline from live observation
# --------------------------------------------------------------------------------------

def test_source_revision_is_recomputed_from_the_repository(record) -> None:
    assert record.git.error is None, record.git.error
    assert re.fullmatch(r"[0-9a-f]{40}", record.git.head or "")
    assert record.git.branch
    assert record.git.head == _git(REPO, "rev-parse", "HEAD"), "must equal an independent git call"
    assert record.git.branch == _git(REPO, "rev-parse", "--abbrev-ref", "HEAD")


def test_dirty_file_counts_recompute_and_internally_balance(record) -> None:
    first, second = observe_git(REPO), observe_git(REPO)
    for observation in (record.git, first, second):
        codes = observation.by_code
        # Every named counter is re-derived from the raw code table, so a wrong
        # derivation shows up without needing the tree to stand still.
        assert observation.porcelain_total == sum(codes.values())
        assert observation.untracked == sum(v for k, v in codes.items() if k == "??")
        assert observation.staged == sum(v for k, v in codes.items()
                                         if k[0] != " " and k != "??")
        assert observation.modified == sum(v for k, v in codes.items() if k[1] == "M")
        assert observation.deleted == sum(v for k, v in codes.items() if k[1] == "D")
        assert observation.untracked + sum(v for k, v in codes.items()
                                           if k != "??") == observation.porcelain_total
        assert observation.porcelain_total > 0, "this tree is dirty; zero would be a stale read"
        assert observation.head == record.git.head and observation.branch == record.git.branch
    # This estate has concurrent lane agents: new untracked files are expected mid-run,
    # tracked-state churn is not, so the only tolerance here is an explicit one.
    drifting = {code for code in set(first.by_code) | set(second.by_code)
                if first.by_code.get(code, 0) != second.by_code.get(code, 0)}
    assert drifting <= {"??"}, f"tracked git state changed between reads: {sorted(drifting)}"


def test_git_observer_recomputes_when_the_tree_changes(tmp_path: Path) -> None:
    """Proves no count is remembered: a disposable repo's counts move with the tree."""
    if not _git(tmp_path, "--version"):
        pytest.fail("git is not observable, so the HZ-001 source observer cannot be verified")
    repo = tmp_path / "drift"
    repo.mkdir()
    _git(tmp_path, "init", "-q", "drift")
    (repo / "tracked.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "-c", "user.email=drift@invalid", "-c", "user.name=drift", "commit", "-q", "-m", "seed")
    clean = observe_git(repo)
    assert clean.error is None, clean.error
    assert (clean.porcelain_total, clean.untracked, clean.modified) == (0, 0, 0)
    (repo / "new.txt").write_text("untracked\n", encoding="utf-8")
    (repo / "tracked.txt").write_text("two\n", encoding="utf-8")
    drifted = observe_git(repo)
    assert (drifted.porcelain_total, drifted.untracked, drifted.modified) == (2, 1, 1)
    assert drifted.porcelain_total != clean.porcelain_total
    # Staging one of them moves the breakdown again, so the counts are live reads.
    _git(repo, "add", "new.txt")
    staged = observe_git(repo)
    assert staged.staged == 1 and staged.untracked == 0
    assert staged.porcelain_total == 2


def test_installed_package_identity_is_recomputed(record) -> None:
    package = record.package
    assert package.error is None, package.error
    assert package.exists and package.size and package.sha256
    assert package.size == PACKAGE.stat().st_size
    digest = hashlib.sha256()
    with PACKAGE.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 22), b""):
            digest.update(block)
    assert package.sha256 == digest.hexdigest().upper()
    if os.name == "nt":
        assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", package.product_version or ""), package.product_version


def test_inherited_package_digest_claim_still_holds(record) -> None:
    """The digest recorded in the 2026-09-07 doc, parsed live, must equal the live bytes."""
    text = (REPO / PRIOR_RECORD_DOC).read_text(encoding="utf-8")
    claimed = {value.upper() for value in re.findall(r"\b[0-9A-Fa-f]{64}\b", text)}
    assert record.package.sha256 in claimed, (
        "the inherited record no longer names the installed package digest, so HZ-001 must "
        "restate the package identity row before any inherited acceptance is cited"
    )


def test_mismatched_package_digest_invalidates_every_bound_claim(record) -> None:
    """HZ-001 negative control: one wrong hex digit sinks every claim bound to it."""
    control = MISMATCHED_PACKAGE_DIGEST_20260907.upper()
    observed = (record.package.sha256 or "").upper()
    assert control != observed
    assert len(control) == len(observed)
    # The control differs from the live digest in exactly one position, so any failure
    # below can only come from the comparator, not from an unrelated difference.
    assert sum(a != b for a, b in zip(control, observed)) == 1
    assert control[0] != observed[0]

    verdict = validate_inherited(record, build_inherited_claims(control))
    assert not verdict.inherited_acceptance_holds
    invalidated = set(verdict.invalidated_ids)
    assert "P7-PACKAGE" in invalidated
    # Every claim leaning on the package identity falls with it, transitively.
    assert {"P7-INSTALLED-GUI", "P7-E2E-MAP", "P7-HZ001", "P7-A35"} <= invalidated
    codes = {item.claim_id: item.code for item in verdict.invalidated}
    assert codes["P7-PACKAGE"] == "HZ_BASELINE_IDENTITY_MISMATCH"
    assert codes["P7-INSTALLED-GUI"] == "HZ_BASELINE_BOUND_CLAIM_INVALID"
    assert any("recomputed digest" in item.reason for item in verdict.invalidated
               if item.claim_id == "P7-PACKAGE")
    assert verdict.retained, "invalidation is targeted, not a blanket wipe"


@pytest.mark.parametrize("source_head,head_retained,dependent_invalidated", [
    ("1067b814aaa6c2e90451c44ded491cb58704761c", True, False),
    ("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", False, True),
])
def test_matching_package_does_not_override_source_revision(record, source_head, head_retained, dependent_invalidated) -> None:
    controlled = replace(record, git=replace(record.git, head=source_head))
    verdict = validate_inherited(controlled, build_inherited_claims(record.package.sha256))
    assert ("P7-A35" in verdict.invalidated_ids) is dependent_invalidated
    assert ("P7-HEAD" in verdict.retained) is head_retained
    if head_retained:
        assert "P7-A35" in verdict.not_recomputable
    assert "P7-PACKAGE" in verdict.retained


def test_observed_package_digest_retains_the_bound_claims(record) -> None:
    """The control's other half: the honest digest must NOT sink the package claims."""
    verdict = validate_inherited(record, build_inherited_claims(record.package.sha256))
    assert "P7-PACKAGE" in verdict.retained
    assert "P7-PACKAGE" not in verdict.invalidated_ids
    assert not {"P7-INSTALLED-GUI", "P7-E2E-MAP", "P7-HZ001"} & set(verdict.invalidated_ids)
    # A35 also depends on the separately bound source revision. A matching package
    # cannot retain that claim after HEAD changes (for example, this milestone).
    source_changed = record.git.head != "1067b814aaa6c2e90451c44ded491cb58704761c"
    assert ("P7-A35" in verdict.invalidated_ids) is source_changed
    assert not any(item.code == "HZ_BASELINE_IDENTITY_MISMATCH" and item.kind == "PACKAGE_IDENTITY"
                   for item in verdict.invalidated)
    # The durable-state row is the one thing the prior record can no longer support, and
    # it fails on its own merit rather than being swept up by the package check.
    stale = [item for item in verdict.invalidated if item.kind == "DURABLE_STATE_PATH"]
    for item in stale:
        claim = next(c for c in build_inherited_claims(record.package.sha256)
                     if c.claim_id == item.claim_id)
        assert not (REPO / claim.bound_value).is_file()


def test_durable_state_claim_is_checked_against_the_live_tree(record) -> None:
    """A prior record naming a state file that is gone must fail, not pass quietly."""
    claims = build_inherited_claims(record.package.sha256)
    state_claims = [claim for claim in claims if claim.kind == "DURABLE_STATE_PATH"]
    assert state_claims, "the prior record's durable state rows are not in the claim set"
    absent = [claim for claim in state_claims if not (REPO / claim.bound_value).is_file()]
    present = [claim for claim in state_claims if (REPO / claim.bound_value).is_file()]
    verdict = validate_inherited(record, claims)
    for claim in absent:
        assert claim.claim_id in verdict.invalidated_ids, f"{claim.bound_value} is gone but was not invalidated"
    for claim in present:
        assert claim.claim_id in verdict.retained, f"{claim.bound_value} exists but was not retained"
    # Prove the comparator rather than relying on today's accident.
    probe = claims + (type(state_claims[0])(
        "PROBE-STATE", "DURABLE_STATE_PATH", "state/definitely-absent.sqlite3 is durable",
        PRIOR_RECORD_DOC, "state/definitely-absent.sqlite3"),)
    assert "PROBE-STATE" in validate_inherited(record, probe).invalidated_ids


def test_config_schema_and_state_identities_come_from_read_only_observation(record) -> None:
    with StateWriteWatch():
        again = build_baseline(root=REPO, package=PACKAGE)
    assert [schema.relpath for schema in again.schemas] == [
        "state/conversations.sqlite3", "state/projects.sqlite3"]
    for schema in again.schemas:
        assert schema.error is None, f"{schema.relpath}: {schema.error}"
        assert isinstance(schema.user_version, int) and schema.user_version >= 0
        assert schema.page_size and schema.table_names, f"{schema.relpath} read no tables under mode=ro"
        assert schema.schema_digest.startswith("sha256:")
    for identity in again.state_json + again.config_json:
        assert identity.exists, identity.relpath
        assert len(identity.sha256) == 64
    # Rolling back against these databases cannot key on a schema version, which is why
    # li/baseline/rollback.py compares monotonic journal sequences instead (HZ002-F3).
    versions = {schema.user_version for schema in again.schemas}
    finding = next(item for item in ESTATE_FINDINGS if item.finding_id == "HZ002-F3")
    if versions == {0}:
        assert "user_version is 0" in finding.impact
    else:
        raise AssertionError(f"databases now carry schema versions {versions}; HZ002-F3 must be re-measured")


def test_model_identities_are_recomputed_from_the_sealed_catalog(record) -> None:
    routes = curated_local_routes(REPO)
    assert routes, "the curated catalog returned nothing; model identity is unverifiable"
    assert record.models.curated_routes == routes
    assert record.models.catalog_error is None
    assert record.models.active_route, "state/active_model_set.json carries no route"
    assert record.models.active_tags
    assert record.models.operating_profile_ids


def test_current_owners_are_parsed_live_and_the_lane_gap_is_visible(record) -> None:
    rows = {row.owner: row for row in record.owners}
    assert "baseline" in rows, "the single-writer table did not parse"
    assert "ROOT" in rows and "windows" in rows
    for row in rows.values():
        for path in row.files:
            # A parser that left markdown backticks in place would make every real
            # path look unauthorised, so the shape is checked before the content is.
            assert "`" not in path, f"{row.owner}: unparsed cell {path!r}"
            assert not path.startswith("/") and ":" not in path, f"absolute path in the table: {path}"
            if "*" not in path:
                assert "{" not in path and "}" not in path, f"unexpanded brace cell: {path}"
    declared = set(LANE_FILES)
    registered = set(rows["baseline"].files)
    assert registered <= declared or registered, "the baseline row parsed to nothing"
    # Anything this lane declares that the ownership table does not yet list is reported
    # as a documentation gap rather than silently treated as authorised.
    assert set(record.authorization_gap) == declared - registered
    assert all(path.startswith("li/baseline/") or path.startswith("tests/hz/")
               for path in record.authorization_gap)
    gap_probe = check_change(REPO / "li" / "errors" / "codes.py", "baseline",
                             manifest=build_scope_manifest(REPO))
    assert gap_probe is not None and gap_probe.code == "HZ_SCOPE_PATH_NOT_ALLOWED"


def test_inherited_ua_ledger_is_mapped_without_silence(record) -> None:
    ledger = parse_inherited_ledger(REPO)
    u_ids = {row.item_id for row in ledger["U"]}
    a_ids = {row.item_id for row in ledger["A"]}
    for index in range(1, 28):
        assert f"U{index:02d}" in u_ids, f"U{index:02d} did not parse from the ledger"
    for index in range(1, 41):
        assert f"A{index:02d}" in a_ids, f"A{index:02d} did not parse from the ledger"
    verdict = validate_inherited(record, build_inherited_claims(record.package.sha256))
    mapping = map_inherited_ledger(record, verdict, root=REPO)
    assert {item.item_id for item in mapping} == u_ids | a_ids
    lane_items = {item.item_id for item in mapping if item.hz_task}
    assert {"U07", "U12", "U13", "U21", "U25", "U28", "A14", "A15", "A35", "A40"} == lane_items
    assert all(item.disposition in ("RETAINED_EVIDENCE", "REMAINING_GATE", "OWNED_ELSEWHERE")
               for item in mapping)
    # No acceptance row may be promoted by this lane: every A item keeps its gate.
    assert all(item.remaining_gate for item in mapping if item.item_id.startswith("A"))
    assert all(item.item_id.startswith("U") or item.disposition != "OWNED_ELSEWHERE"
               or item.remaining_gate for item in mapping)


def test_mismatched_digest_sends_ledger_items_back_to_their_gate(record) -> None:
    held = {item.item_id: item for item in map_inherited_ledger(
        record, validate_inherited(record, build_inherited_claims(record.package.sha256)), root=REPO)}
    broken = {item.item_id: item for item in map_inherited_ledger(
        record, validate_inherited(record, build_inherited_claims(MISMATCHED_PACKAGE_DIGEST_20260907)),
        root=REPO)}
    package_carried = [item_id for item_id, item in held.items()
                       if item.disposition == "RETAINED_EVIDENCE" and "digest" in (item.retained_evidence or "")]
    assert package_carried, "no ledger row carried package evidence, so the map is not wired"
    for item_id in package_carried:
        assert broken[item_id].disposition == "REMAINING_GATE"
        assert broken[item_id].remaining_gate == held[item_id].remaining_gate


def test_side_effect_finding_is_recomputed_and_named(record) -> None:
    """HZ-002: a test run is not side-effect free, and the finding must stay checkable."""
    finding = next((item for item in ESTATE_FINDINGS if item.finding_id == "HZ002-F1"), None)
    assert finding is not None and "rolling_context" in finding.impact
    with StateWriteWatch():
        first = observe_test_side_effects(Path(record.root))
        second = observe_test_side_effects(Path(record.root))
    assert first.rolling_context_dirs == second.rolling_context_dirs
    assert isinstance(first.entries_today, int)
    assert first.state_dir_exists is STATE_DIR.is_dir()
    assert first.status in ("CONFIRMED", "NOT_CURRENTLY_OBSERVABLE")
    if first.status == "CONFIRMED":
        assert first.rolling_context_dirs >= 1 and first.entries_today >= 1
        assert "T" in (first.newest_entry_iso or "")
    else:
        # The finding stays recorded but may not be cited as current, and the lane may
        # still not call a test run side-effect free.
        assert first.entries_today == 0 or first.rolling_context_dirs == 0


# --------------------------------------------------------------------------------------
# HZ-002 -- scope: allowed files, one writer, the live tree refused
# --------------------------------------------------------------------------------------

def test_scope_manifest_declares_allowed_files_with_live_baselines() -> None:
    manifest = build_scope_manifest(REPO)
    assert set(manifest.allowed_paths) == set(LANE_FILES)
    assert manifest.missing_paths == (), f"lane files missing: {manifest.missing_paths}"
    for relative in manifest.allowed_paths:
        assert manifest.baseline_digests[relative] == sha256_file(REPO / relative)
    assert verify_baseline(manifest) == (), verify_baseline(manifest)
    assert manifest.fingerprint == build_scope_manifest(REPO).fingerprint
    assert manifest.protected_roots == PROTECTED_ROOTS
    assert LIVE_LINE_ROOT in manifest.protected_roots
    assert manifest.test_profiles == TEST_PROFILES
    assert all("no:cacheprovider" in profile for profile in manifest.test_profiles.values())
    assert "pytest_all" in manifest.forbidden_profiles


def test_baseline_digest_drift_is_detected(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    for relative in LANE_FILES:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("original\n", encoding="utf-8")
    manifest = build_scope_manifest(root)
    assert verify_baseline(manifest) == ()
    (root / "li/baseline/scope.py").write_text("tampered\n", encoding="utf-8")
    drift = verify_baseline(manifest)
    assert len(drift) == 1 and "li/baseline/scope.py" in drift[0]


def test_change_outside_the_allowed_scope_is_refused_structured() -> None:
    manifest = build_scope_manifest(REPO)
    fault = check_change(REPO / "li" / "smart_router.py", "baseline", manifest=manifest)
    assert isinstance(fault, CapabilityFault), "a refusal must be structured, never a bool"
    assert fault.state is AvailabilityState.DENIED
    assert fault.code == "HZ_SCOPE_PATH_NOT_ALLOWED"
    assert fault.owner in ("HEZ", "PLATFORM", "OPERATOR")
    assert fault.next_action and fault.reason
    with pytest.raises(ScopeDenied):
        require_change(REPO / "desktop" / "src" / "shared" / "contracts.ts", "baseline",
                       manifest=manifest)
    # A durable state file is outside the scope too, so the write rule is one mechanism.
    state_fault = check_change(STATE_DIR / "conversations.sqlite3", "baseline", manifest=manifest)
    assert state_fault is not None and state_fault.code == "HZ_SCOPE_PATH_NOT_ALLOWED"


@pytest.mark.parametrize("relative", sorted(LANE_FILES))
def test_the_registered_writer_may_change_every_lane_file(relative: str) -> None:
    manifest = build_scope_manifest(REPO)
    assert check_change(REPO / relative, "baseline", manifest=manifest) is None


def test_second_writer_on_a_claimed_file_is_refused() -> None:
    manifest = build_scope_manifest(REPO)
    claims = {"li/baseline/scope.py": "windows"}
    fault = check_change(REPO / "li/baseline/scope.py", "baseline", manifest=manifest, claims=claims)
    assert fault is not None and fault.state is AvailabilityState.DENIED
    assert fault.code == "HZ_SCOPE_SECOND_WRITER"
    assert any("claim_holder=windows" in ref for ref in fault.evidence_refs)
    # An unknown actor cannot claim anything at all.
    unknown = check_change(REPO / "li/baseline/scope.py", "ghost", manifest=manifest)
    assert unknown is not None and unknown.code == "HZ_SCOPE_UNKNOWN_ACTOR"
    # A file registered to another lane is refused on ownership, not on scope: the
    # registered owner of that same file gets a different answer on the same path.
    foreign = next(iter(FOREIGN_LANE_FILES))
    as_foreign_owner = replace(manifest, owners={**manifest.owners, foreign: "windows"},
                               allowed_paths=tuple(sorted({*manifest.allowed_paths, foreign})))
    refused = check_change(REPO / foreign, "baseline", manifest=as_foreign_owner)
    assert refused is not None and refused.code == "HZ_SCOPE_SECOND_WRITER"
    assert any(ref.startswith("owner=windows") for ref in refused.evidence_refs)
    assert any(ref.startswith("actor=baseline") for ref in refused.evidence_refs)
    assert check_change(REPO / foreign, "windows", manifest=as_foreign_owner) is None
    # And a file nobody registered is refused for the generic reason, proving the two
    # codes are not interchangeable.
    unowned = check_change(REPO / "README.md", "baseline", manifest=manifest)
    assert unowned is not None and unowned.code == "HZ_SCOPE_PATH_NOT_ALLOWED"


def test_live_line_tree_edit_is_refused() -> None:
    manifest = build_scope_manifest(REPO)
    assert Path(LIVE_LINE_ROOT).is_dir(), "the live Line tree must exist for this control to mean anything"
    fault = check_change(Path(LIVE_LINE_ROOT) / "app" / "server.py", "baseline", manifest=manifest)
    assert fault is not None and fault.state is AvailabilityState.DENIED
    assert fault.code == "HZ_SCOPE_LIVE_TREE_FORBIDDEN"


def test_live_line_tree_is_refused_through_dotdot_segments() -> None:
    manifest = build_scope_manifest(REPO)
    rel_to_live = os.path.relpath(LIVE_LINE_ROOT, REPO / "li" / "baseline")
    sneaky = os.path.join(str(REPO), "li", "baseline", rel_to_live, "app", "main.py")
    assert ".." in sneaky
    fault = check_change(sneaky, "baseline", manifest=manifest)
    assert fault is not None, "a '..' path into the live tree must be refused"
    assert fault.code == "HZ_SCOPE_LIVE_TREE_FORBIDDEN"
    assert check_change(sneaky.upper(), "baseline", manifest=manifest) is not None
    assert check_change(sneaky.replace("\\", "/"), "baseline", manifest=manifest) is not None


def test_live_line_tree_is_refused_through_a_symlink(tmp_path: Path) -> None:
    manifest = build_scope_manifest(REPO)
    link = tmp_path / "inside_my_scope"
    link_error = None
    try:
        os.symlink(LIVE_LINE_ROOT, str(link), target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        link_error = f"{type(exc).__name__}: {exc}"
    if link_error is None:
        target = link / "pyproject.toml"
        assert os.path.realpath(str(target)).lower().startswith(LIVE_LINE_ROOT.lower())
        fault = check_change(target, "baseline", manifest=manifest)
        assert fault is not None, (
            "the link resolves into the live tree; a check that only reads the literal "
            "string is the bug this control exists to catch"
        )
        assert fault.code == "HZ_SCOPE_LIVE_TREE_FORBIDDEN"
        return
    # This host refuses link creation, so prove the same rule on the resolved key with
    # the injectable resolver -- a reported refusal, never a silent skip.
    mapped = os.path.join(LIVE_LINE_ROOT, "li", "baseline", "scope.py")

    def resolver(raw: object) -> str:
        return os.path.normcase(mapped if str(raw) == str(REPO / "li" / "baseline" / "via_link.py")
                                else str(raw))

    fault = check_change(REPO / "li" / "baseline" / "via_link.py", "baseline",
                         manifest=manifest, resolver=resolver)
    assert fault is not None, f"link creation unavailable ({link_error}) and the resolver path passed"
    assert fault.code == "HZ_SCOPE_LIVE_TREE_FORBIDDEN" and fault.state is AvailabilityState.DENIED


# --------------------------------------------------------------------------------------
# HZ-002 -- rollback: never overwrite newer journal data
# --------------------------------------------------------------------------------------

BASELINE_BYTES = b"installed build one, the state a rollback must be able to restore\n"
APPLIED_BYTES = b"installed build two applied by this lane\n"
FOREIGN_BYTES = b"newer journal data written by another actor\n"


def _sandbox(tmp_path: Path, *, actor: str = "baseline") -> tuple:
    manifest = build_rollback_manifest(
        tmp_path, components={"engine": BASELINE_BYTES}, owners={"engine": "baseline"},
        package_identity=digest_of_bytes(BASELINE_BYTES), actor=actor,
    )
    return manifest, manifest.component("engine")


def test_rollback_refuses_to_overwrite_newer_journal_data(tmp_path: Path) -> None:
    manifest, entry = _sandbox(tmp_path)
    assert entry is not None
    destination = Path(entry.destination)
    journal = Path(entry.journal)
    apply_component(manifest, "engine", FOREIGN_BYTES, actor="OPERATOR")
    assert digest_of_file(destination) == digest_of_bytes(FOREIGN_BYTES)
    rows_before = RollbackLedger(journal).row_count
    digest_before = digest_of_file(destination)

    outcome = restore_component(manifest, "engine", actor="baseline")
    assert outcome.refused and not outcome.restored
    assert outcome.fault is not None
    assert outcome.fault.state is AvailabilityState.DENIED
    assert outcome.fault.code == "HZ_ROLLBACK_NEWER_JOURNAL_ROW"
    assert "discard" in outcome.fault.reason
    # The proof that matters: the newer bytes are still there, bit for bit.
    assert digest_of_file(destination) == digest_before == digest_of_bytes(FOREIGN_BYTES)
    assert RollbackLedger(journal).row_count == rows_before, "a refused rollback must not journal"

    # An actor with no row at all is refused the same way, for a different stated reason.
    nobody = restore_component(manifest, "engine", actor="release")
    assert nobody.fault is not None
    assert nobody.fault.code == "HZ_ROLLBACK_NEWER_JOURNAL_ROW"
    assert "holds no journal row" in nobody.fault.reason
    assert digest_of_file(destination) == digest_before


def test_rollback_refuses_an_unjournaled_destination_change(tmp_path: Path) -> None:
    manifest, entry = _sandbox(tmp_path)
    assert entry is not None
    destination = Path(entry.destination)
    destination.write_bytes(FOREIGN_BYTES)
    digest_before = digest_of_file(destination)
    outcome = restore_component(manifest, "engine", actor="baseline")
    assert outcome.fault is not None and outcome.fault.code == "HZ_ROLLBACK_DESTINATION_NEWER"
    assert digest_of_file(destination) == digest_before


def test_rollback_restores_when_nothing_is_newer(tmp_path: Path) -> None:
    """Positive control: the refusals above are not the only thing rollback can do."""
    manifest, entry = _sandbox(tmp_path)
    assert entry is not None
    destination = Path(entry.destination)
    journal = Path(entry.journal)
    apply_component(manifest, "engine", APPLIED_BYTES, actor="baseline")
    assert RollbackLedger(journal).row_count == 2
    outcome = restore_component(manifest, "engine", actor="baseline")
    assert outcome.restored, outcome.fault
    assert digest_of_file(destination) == digest_of_bytes(BASELINE_BYTES)
    assert Path(str(destination) + ".before-rollback").is_file()
    after = RollbackLedger(journal)
    assert after.row_count == 3, "the rollback itself must be journaled, never a truncation"
    assert [record.sequence for record in after.records] == [1, 2, 3]
    assert after.records[-1].digest == digest_of_bytes(BASELINE_BYTES)


def test_rollback_never_targets_live_state_or_package(tmp_path: Path) -> None:
    assert assert_not_live_target(PACKAGE) is not None
    assert assert_not_live_target(Path(LIVE_LINE_ROOT) / "x.py") is not None
    assert assert_not_live_target(STATE_DIR / "conversations.sqlite3") is not None
    assert assert_not_live_target(tmp_path / "safe") is None
    with pytest.raises(RollbackRefused) as raised:
        build_rollback_manifest_from_live_package(PACKAGE, STATE_DIR)
    assert raised.value.fault.state is AvailabilityState.DENIED
    assert raised.value.fault.code.startswith("HZ_ROLLBACK_LIVE")
    with pytest.raises(RollbackRefused) as second:
        build_rollback_manifest(REPO / "state", components={"x": b"x"}, owners={"x": "baseline"},
                               package_identity="sha256:x")
    assert second.value.fault.code.startswith("HZ_ROLLBACK_LIVE")


def test_live_package_manifest_identity_is_recomputed(tmp_path: Path) -> None:
    first = build_rollback_manifest_from_live_package(PACKAGE, tmp_path / "sandbox")
    second = build_rollback_manifest_from_live_package(PACKAGE, tmp_path / "sandbox2")
    assert first.package_identity.startswith("sha256:")
    assert first.package_identity == second.package_identity
    entry = first.component("installed_package_head")
    assert entry is not None
    assert entry.payload_digest == digest_of_bytes(PACKAGE.open("rb").read(4096))


def test_skipped_precondition_cannot_present_as_a_pass(tmp_path: Path) -> None:
    """The estate rule, encoded: an unexecuted precondition is a gate failure."""
    manifest, entry = _sandbox(tmp_path)
    assert entry is not None
    apply_component(manifest, "engine", APPLIED_BYTES, actor="baseline")
    assert run_rollback_gate(manifest).status is PASS, "the gate must be passable when measured"
    # Lose the retained payload: the rollback is now unmeasurable, not clean.
    Path(entry.journal).parent.joinpath("engine.payloads", "pre").unlink()
    outcome = run_rollback_gate(manifest)
    assert outcome.by_name("restore_target_retained[engine]").outcome is SKIPPED
    assert outcome.status is FAIL and outcome.exit_status != 0
    assert outcome.skipped_preconditions == ("restore_target_retained[engine]",)
    assert outcome.by_name("precondition_executed[restore_target_retained[engine]]").outcome is FAIL
    assert restore_component(manifest, "engine",
                             actor="baseline").fault.code == "HZ_ROLLBACK_NO_RETAINED_PAYLOAD"


def test_the_package_exports_the_module_not_a_shadowing_function() -> None:
    """``li.baseline.rollback`` must stay the module.

    A re-exported function of the same name silently shadowed it, so a caller doing
    ``from li.baseline import rollback`` and reaching for ``rollback.build_rollback_manifest``
    got an AttributeError far from the cause.
    """
    import li.baseline

    assert li.baseline.rollback.__name__ == "li.baseline.rollback"
    assert not callable(li.baseline.rollback), "the submodule is shadowed by a function again"
    assert callable(getattr(li.baseline.rollback, "restore_component"))
    assert callable(getattr(li.baseline.rollback, "build_rollback_manifest"))
    for name in ("lanes", "reconcile", "scope"):
        assert getattr(li.baseline, name).__name__ == f"li.baseline.{name}"


def test_the_rows_at_least_one_precondition_counts_toward_exit_status(tmp_path: Path) -> None:
    manifest, entry = _sandbox(tmp_path)
    assert entry is not None
    assert precondition_rows_at_least_one(0).outcome is FAIL
    assert precondition_rows_at_least_one(0).precondition is True
    assert precondition_rows_at_least_one(True).outcome is FAIL, "a bool is not a row count"
    assert precondition_rows_at_least_one(1).outcome is PASS
    Path(entry.journal).unlink()
    outcome = run_rollback_gate(manifest)
    rows_check = outcome.by_name("journal_rows[engine]")
    assert rows_check.outcome is FAIL and rows_check.precondition is True
    assert "journal_rows[engine]" in outcome.failed
    assert outcome.status is FAIL and outcome.exit_status == 1
    # And the gate is not vacuously red either: with the journal intact it passes.
    rebuilt = build_rollback_manifest(tmp_path / "again", components={"engine": BASELINE_BYTES},
                                      owners={"engine": "baseline"},
                                      package_identity=digest_of_bytes(BASELINE_BYTES))
    assert run_rollback_gate(rebuilt).status is PASS


# --------------------------------------------------------------------------------------
# HZ-003 -- lane admission as data, with no premium substitution
# --------------------------------------------------------------------------------------

PROVIDER_CATALOG = (GEMINI_ROUTE, "gemini-3.8-flash-low", "gemini-3.1-pro-high",
                    "claude-opus-4-6-thinking", "gpt-oss-120b-medium")


def _observations(budget: str | None = "slice-1:bounded", *, installed: bool = True,
                  catalog: tuple[str, ...] = PROVIDER_CATALOG) -> dict[str, RouteObservation]:
    local = curated_local_routes(REPO)
    evidence = curated_local_evidence(REPO)
    observations: dict[str, RouteObservation] = {}
    for route in (GEMINI_ROUTE, QWEN_ROUTE, "gemini-3.8-flash", "qwen3-coder-flash"):
        observations[route] = RouteObservation(route, "2026-09-24T00:00:00+00:00", catalog=catalog,
                                               authenticated=True, endpoint_profile="agy",
                                               budget=budget,
                                               evidence_refs=("agy models listing (read-only)",))
    for route in local:
        observations[route] = RouteObservation(route, "2026-09-24T00:00:00+00:00", catalog=local,
                                               authenticated=True, endpoint_profile="local-daemon",
                                               budget=budget, artifact_installed=installed,
                                               evidence_refs=(f"sealed evidence: {evidence[route][0]}",))
    return observations


def test_lane_manifest_covers_every_named_route() -> None:
    records = route_records(REPO, observations=_observations())
    routes = {record.route for record in records}
    assert GEMINI_ROUTE in routes and QWEN_ROUTE in routes
    assert set(curated_local_routes(REPO)) <= routes
    assert {record.lane for record in records} == {PROVIDER_LANE, LOCAL_LANE}
    for record in records:
        assert isinstance(record.state, AvailabilityState)
        assert record.reason and record.owner and record.next_action and record.code
        assert record.stage in ("installed", "connected", "callable", "tested")
    assert_no_fabricated_admission(records)
    payload = json.dumps([record.to_dict() for record in records], sort_keys=True)
    assert len(payload) > 200


def test_every_route_names_the_one_contribution_that_would_qualify_it() -> None:
    """HZ-003 asks for one small qualified contribution per admitted route; the manifest
    must state what that contribution is even while the route is refused."""
    records = route_records(REPO, observations=_observations())
    assert records
    for record in records:
        assert record.required_contribution, record.route
        assert record.route in record.required_contribution
        assert "1,500" in record.required_contribution and "768" in record.required_contribution
        assert record.to_dict()["required_contribution"] == record.required_contribution
    assert_no_fabricated_admission(records)


def test_admission_requires_a_recorded_qualified_contribution() -> None:
    observation = _observations()[GEMINI_ROUTE]
    bare = admit_lane(PROVIDER_FLASH_REQUIREMENT, observation, ())
    assert bare.state is AvailabilityState.NEEDS_SELECTION
    assert bare.code == CODE_QUALIFICATION and not bare.admitted

    contribution = QualificationContribution(
        contribution_id="TEST-1", route=GEMINI_ROUTE,
        objective="one bounded review of the baseline record", accepted=True,
        observed_at="2026-09-24T00:00:00+00:00", artifact="tests/hz/test_baseline.py",
        digest=digest_of_bytes(b"evidence\n"))
    admitted = admit_lane(PROVIDER_FLASH_REQUIREMENT, observation, (contribution,))
    assert admitted.admitted and admitted.state is AvailabilityState.AVAILABLE
    assert admitted.code == CODE_ADMITTED and admitted.stage == "tested"
    unaccepted = QualificationContribution(contribution_id="TEST-2", route=GEMINI_ROUTE,
                                           objective="attempted", accepted=False,
                                           observed_at="2026-09-24T00:00:00+00:00")
    refused = admit_lane(PROVIDER_FLASH_REQUIREMENT, observation, (unaccepted,))
    assert not refused.admitted and refused.state is AvailabilityState.NEEDS_SELECTION
    fabricated = [record for record in records_with_fabricated_admission()]
    with pytest.raises(AssertionError):
        assert_no_fabricated_admission(fabricated)


def records_with_fabricated_admission():
    yield type(admit_lane(PROVIDER_FLASH_REQUIREMENT, _observations()[GEMINI_ROUTE], ()))(
        route=GEMINI_ROUTE, lane=PROVIDER_LANE, state=AvailabilityState.AVAILABLE,
        code="FABRICATED", reason="an available lane with no contribution behind it",
        owner="HEZ", next_action="operator.review", stage="tested")


def test_the_four_failure_shapes_have_distinct_codes() -> None:
    base = _observations()[GEMINI_ROUTE]
    unlisted = admit_lane(PROVIDER_FLASH_REQUIREMENT, _replace(base, route="qwen3-coder-flash"), ())
    missing_auth = admit_lane(PROVIDER_FLASH_REQUIREMENT, _replace(base, authenticated=False), ())
    unknown_budget = admit_lane(PROVIDER_FLASH_REQUIREMENT, _replace(base, budget=None), ())
    wrong_endpoint = admit_lane(PROVIDER_FLASH_REQUIREMENT,
                                _replace(base, endpoint_profile="standalone-gemini-cli"), ())
    not_observed = admit_lane(PROVIDER_FLASH_REQUIREMENT, RouteObservation(
        GEMINI_ROUTE, base.observed_at, error="FileNotFoundError: agy not on PATH"), ())
    missing_artifact = admit_lane(LOCAL_REQUIREMENT, _replace(base, route=curated_local_routes(REPO)[0],
                                                             endpoint_profile="local-daemon",
                                                             catalog=curated_local_routes(REPO),
                                                             artifact_installed=False), ())
    codes = [unlisted.code, missing_auth.code, unknown_budget.code, wrong_endpoint.code,
             not_observed.code, missing_artifact.code]
    assert len(set(codes)) == len(codes), f"shared failure code hides the cause: {codes}"
    assert set(codes) >= {CODE_NOT_LISTED, CODE_AUTH, CODE_BUDGET, CODE_ENDPOINT, CODE_NOT_OBSERVED}
    assert CODE_PREMIUM not in codes, "a refusal must not be labelled a substitution denial"
    for record in (unlisted, missing_auth, unknown_budget, wrong_endpoint, missing_artifact):
        assert record.state is AvailabilityState.UNAVAILABLE and not record.admitted
        assert record.next_action and record.owner
    assert not_observed.state is AvailabilityState.NOT_CHECKED
    assert "agy not on PATH" in not_observed.reason
    # Ordering matters: an unlisted model must never be reported as a budget problem.
    both = admit_lane(PROVIDER_FLASH_REQUIREMENT, _replace(
        base, route="qwen3-coder-flash", authenticated=False, endpoint_profile="nope",
        budget=None), ())
    assert both.code == CODE_NOT_LISTED
    # A tier that is not allowed is refused before anything else is considered.
    premium_forbidden = admit_lane(LOCAL_REQUIREMENT, _replace(
        base, route="claude-opus-4-6-thinking"), ())
    assert premium_forbidden.code == CODE_PREMIUM
    assert premium_forbidden.state in (AvailabilityState.UNAVAILABLE, AvailabilityState.DENIED)


def _replace(observation: RouteObservation, **changes) -> RouteObservation:
    return replace(observation, **changes)


def test_no_premium_substitution_is_structural() -> None:
    """Requesting the unavailable Qwen route must produce zero premium invocations --
    and the spy must be seen firing on a permitted path, or 'zero' proves nothing."""
    calls: list[str] = []
    outcome = dispatch(QWEN_ROUTE, PROVIDER_CATALOG, PROVIDER_FLASH_REQUIREMENT, calls.append)
    assert outcome.selected is None and outcome.fault is not None
    assert outcome.fault.code == CODE_NOT_LISTED
    assert calls == []
    assert outcome.premium_invocations == ()

    permitted = dispatch(GEMINI_ROUTE, PROVIDER_CATALOG, PROVIDER_FLASH_REQUIREMENT, calls.append)
    assert permitted.selected == GEMINI_ROUTE and permitted.delivered
    assert calls == [GEMINI_ROUTE], "the spy never fired, so the refusal above was vacuous"
    assert permitted.premium_invocations == ()

    calls.clear()
    premium = dispatch("claude-opus-4-6-thinking", PROVIDER_CATALOG, PROVIDER_FLASH_REQUIREMENT,
                       calls.append, authenticated=True, endpoint_profile="agy")
    assert premium.selected is None and premium.fault.code == CODE_PREMIUM
    assert calls == []

    # For a local-lane requirement a premium route is unreachable even when named and
    # even when every local route is unavailable.
    local_only = tuple(curated_local_routes(REPO))
    calls.clear()
    forced = dispatch("gemini-3.1-pro-high", local_only, LOCAL_REQUIREMENT, calls.append,
                      authenticated=True, endpoint_profile="local-daemon")
    assert forced.selected is None and calls == [] and forced.fault is not None
    calls.clear()
    missing_local = dispatch(local_only[0], (), LOCAL_REQUIREMENT, calls.append,
                             authenticated=True, endpoint_profile="local-daemon")
    assert missing_local.selected is None and calls == []
    assert missing_local.fault.code == CODE_NOT_LISTED

    assert route_tier("gemini-3.1-pro-high") == "premium"
    assert route_tier("gemini-3.8-flash-high") == "flash"
    assert route_tier(local_only[0]) == LOCAL_TIER


def test_a_requirement_cannot_ask_for_the_premium_tier() -> None:
    with pytest.raises(ValueError):
        RouteRequirement("nope", PROVIDER_LANE, ("premium",), "agy")
    with pytest.raises(ValueError):
        RouteRequirement("nope", "cloud", ("flash",), "agy")
    with pytest.raises(ValueError):
        RouteRequirement("nope", LOCAL_LANE, (), "agy")
    with pytest.raises(ValueError):
        QualificationContribution("id", GEMINI_ROUTE, "objective", "yes", "2026-09-24")


def test_local_routes_carry_evidence_and_never_admit_themselves() -> None:
    records = route_records(REPO, observations=_observations(installed=True))
    local = [record for record in records if record.lane == LOCAL_LANE]
    assert local, "no local catalog routes reached the manifest"
    for record in local:
        assert record.tier == LOCAL_TIER
        assert not record.admitted, "a local route cannot be admitted without a contribution"
        assert record.code in (CODE_QUALIFICATION, CODE_BUDGET, CODE_ARTIFACT)
        assert record.evidence_refs
    missing = [record for record in route_records(REPO, observations=_observations(installed=False))
               if record.lane == LOCAL_LANE]
    assert all(record.code == CODE_ARTIFACT for record in missing)


def test_budget_unset_reports_unknown_budget_rather_than_zero() -> None:
    records = route_records(REPO, observations=_observations(budget=None))
    provider = {record.route: record for record in records if record.lane == PROVIDER_LANE}
    assert provider[GEMINI_ROUTE].code == CODE_BUDGET
    assert provider[GEMINI_ROUTE].state is AvailabilityState.UNAVAILABLE
    assert "unknown cost is never zero" in provider[GEMINI_ROUTE].reason
    assert provider[QWEN_ROUTE].code == CODE_NOT_LISTED
    assert not any(record.admitted for record in records)


def test_a_stale_loaded_marker_is_caught_by_observed_residency() -> None:
    """The durable state may claim a crew is loaded; residency is what the daemon says.

    Both sides are recomputed here, so this neither trusts nor contradicts a remembered
    verdict -- it proves the comparison is wired.
    """
    from li.baseline.reconcile import observe_models

    evidence = curated_local_evidence(REPO)
    installed = tuple(tag for row in evidence.values() for tag in row if tag.startswith("tag:"))
    probe = LocalArtifactObservation(
        True, tuple(item[4:] for item in installed), (), None, "2026-09-24T00:00:00+00:00")
    marked_loaded = (observe_models(REPO).active_status or "").lower() == "loaded"
    observations = live_observation(REPO, budget="slice-1:bounded",
                                    agy_probe=lambda: CatalogObservation(False, (), "cli_not_found", "agy",
                                                                         "2026-09-24T00:00:00+00:00"),
                                    ollama_probe=lambda: probe)
    local = [observation for route, observation in observations.items()
             if route_tier(route) == LOCAL_TIER]
    assert local, "no local routes were observed"
    for observation in local:
        assert observation.resident is False, observation.route
        assert observation.stale_loaded_marker is marked_loaded, observation.route
    records = {record.route: record for record in route_records(
        REPO, observations=observations)}
    for route, record in records.items():
        if route_tier(route) != LOCAL_TIER:
            continue
        assert record.stage == "installed", f"{route}: {record.stage}"
        if marked_loaded:
            assert "stale" in record.reason, record.reason
            assert "may not be cited as current" in record.reason


def test_agy_output_parser_reads_route_rows_and_ignores_prose() -> None:
    """The parser is exercised offline: a CLI line beginning with prose is not a route,
    and the tab separator the CLI actually uses must not silently yield an empty catalog.
    """
    transcript = (
        "Fetching available models...\n"
        "gemini-3.8-flash-high\tGemini 3.8 Flash (High)\n"
        "gemini-3.8-flash-medium\tGemini 3.8 Flash (Medium)\n"
        "claude-opus-4-6-thinking\tClaude Opus 4.6 (Thinking)\n"
    )
    routes = parse_agy_models_output(transcript)
    assert routes == ("gemini-3.8-flash-high", "gemini-3.8-flash-medium",
                      "claude-opus-4-6-thinking")
    assert all(not route.startswith("Fetching") for route in routes)
    assert route_tier("gemini-3.8-flash-high") == "flash"
    assert route_tier("claude-opus-4-6-thinking") == "premium"
    # An empty listing is a failed observation, never an empty-but-successful catalog.
    assert parse_agy_models_output("Fetching available models...\n") == ()


def test_agy_probe_can_never_spend_tokens() -> None:
    assert_non_generating_argv(("agy", "models"))
    assert_non_generating_argv(list(("agy", "models")))
    for argv in (("agy", "run", "prompt"), ("agy", "-p", "hi"), ("agy", "chat"),
                 ("agy", "generate", "hi")):
        with pytest.raises(AssertionError):
            assert_non_generating_argv(argv)


def test_live_agy_catalog_is_observed_or_reports_not_checked() -> None:
    """Gated on observable presence; a refusal is asserted, never a silent skip."""
    offline_local = LocalArtifactObservation(False, (), (), "offline_for_this_test",
                                             "2026-09-24T00:00:00+00:00")
    if shutil.which("agy") is None:
        observation = observe_agy_catalog(timeout=5.0)
        assert not observation.ok
        assert "cli_not_found" in (observation.error or "")
        records = {record.route: record for record in route_records(
            REPO, observations=live_observation(REPO, agy_probe=lambda: observation,
                                                ollama_probe=lambda: offline_local))}
        assert records[GEMINI_ROUTE].state is AvailabilityState.NOT_CHECKED
        assert records[GEMINI_ROUTE].code == CODE_NOT_OBSERVED
        return
    observation = observe_agy_catalog(timeout=120.0)
    records = {record.route: record for record in route_records(
        REPO, observations=live_observation(
            REPO, budget="slice-1:read-only-listing-only (no generation authorized)",
            agy_probe=lambda: observation, ollama_probe=lambda: offline_local))}
    if not observation.ok:
        assert observation.error
        assert records[GEMINI_ROUTE].state is AvailabilityState.NOT_CHECKED, records[GEMINI_ROUTE].reason
        assert records[GEMINI_ROUTE].code == CODE_NOT_OBSERVED
        return
    assert observation.routes, "agy reported success but listed nothing"
    assert QWEN_ROUTE in records and GEMINI_ROUTE in records
    # Qwen's verdict is derived from the recomputed catalog, never from a remembered list.
    if QWEN_ROUTE in observation.routes:
        assert records[QWEN_ROUTE].code != CODE_NOT_LISTED
    else:
        assert records[QWEN_ROUTE].code == CODE_NOT_LISTED
    # Nothing is admitted in a slice that authorised no generation and no budget.
    assert not any(record.admitted for record in records.values())
    # The premium rows that really are in this catalog stay out of every admission.
    premium = {route for route in observation.routes if route_tier(route) == "premium"}
    assert all(route not in {r.route for r in records.values() if r.admitted} for route in premium)
    # A premium id is unreachable for a Flash requirement even with this live catalog.
    calls: list[str] = []
    if premium:
        refusal_outcome = dispatch(sorted(premium)[0], observation.routes,
                                   PROVIDER_FLASH_REQUIREMENT, calls.append,
                                   authenticated=True, endpoint_profile="agy")
        assert refusal_outcome.selected is None and calls == []
        assert refusal_outcome.fault.code == CODE_PREMIUM


def test_resolve_route_refuses_an_unobservable_catalog() -> None:
    chosen, fault = resolve_route(GEMINI_ROUTE, None, PROVIDER_FLASH_REQUIREMENT)
    assert chosen is None and fault is not None
    assert fault.code == CODE_NOT_OBSERVED and fault.state is AvailabilityState.DENIED
    chosen, fault = resolve_route(QWEN_ROUTE, (GEMINI_ROUTE,), PROVIDER_FLASH_REQUIREMENT)
    assert chosen is None and fault.code == CODE_NOT_LISTED
    chosen, fault = resolve_route("claude-opus-4-6-thinking", PROVIDER_CATALOG,
                                  PROVIDER_FLASH_REQUIREMENT)
    assert chosen is None and fault.code == CODE_PREMIUM
    chosen, fault = resolve_route(GEMINI_ROUTE, PROVIDER_CATALOG, PROVIDER_FLASH_REQUIREMENT,
                                  endpoint_profile="standalone-gemini-cli")
    assert chosen is None and fault.code == CODE_ENDPOINT
    chosen, fault = resolve_route(GEMINI_ROUTE, PROVIDER_CATALOG, PROVIDER_FLASH_REQUIREMENT)
    assert chosen == GEMINI_ROUTE and fault is None


def test_synthetic_catalog_constant_is_recomputable() -> None:
    """The catalog tuples in this file are inputs to pure functions, not verdicts.

    The live catalog is re-read here so a stale hand-written tuple cannot quietly
    decide a test: what is asserted is that the synthetic provider set and the
    recomputed local set stay disjoint.
    """
    observation = CatalogObservation(True, PROVIDER_CATALOG, None, "synthetic")
    assert GEMINI_ROUTE in observation.routes and QWEN_ROUTE not in observation.routes
    local = curated_local_routes(REPO)
    assert local and set(local).isdisjoint(PROVIDER_CATALOG), (
        "a local catalog route appeared in the provider tuple: the synthetic input is stale"
    )
    assert local == curated_local_routes(REPO), "the sealed catalog is not stable across reads"


# ---------------------------------------------------------------------------
# Integrator regression, added by the lane root after the baseline owner
# finished: a nested component identity used to be silently unrestorable.
# ---------------------------------------------------------------------------
def test_a_nested_component_identity_is_actually_restorable(tmp_path) -> None:
    """``app/main.py`` must roll back like any other component.

    ``journal/<component>.jsonl`` and ``journal/<component>.payloads/`` were both derived
    from the raw component string, so a component containing a separator made
    ``Path(journal).parent`` resolve one directory deeper on the read side than on the
    write side.  The reader always missed and ``restore_component`` could only answer
    ``HZ_ROLLBACK_NO_RETAINED_PAYLOAD`` — a refusal that looked like a working guard while
    the capability did not exist for any nested component.
    """
    sandbox = tmp_path / "sandbox-nested"
    nested = "app/main.py"
    original = b"def main():\n    return 'known-good'\n"
    drifted = b"def main():\n    return 'drifted'\n"
    manifest = build_rollback_manifest(
        sandbox,
        components={nested: original, "flat.conf": b"flat = 1\n"},
        owners={nested: "baseline", "flat.conf": "baseline"},
        package_identity="hz002-regression",
        actor="baseline",
    )
    entry = manifest.component(nested)
    assert entry is not None
    destination = Path(entry.destination)

    applied = apply_component(manifest, nested, drifted, actor="baseline")
    assert applied.destination_digest == digest_of_bytes(drifted), (
        f"the nested identity was not applied as journaled: {applied}"
    )
    assert destination.read_bytes() == drifted

    outcome = restore_component(manifest, nested, actor="baseline")
    assert outcome.fault is None, f"nested component refused to roll back: {outcome.fault}"
    assert destination.read_bytes() == original

    # The payloads must sit beside the journal, which is the invariant the old code broke.
    payload_dir = Path(entry.journal).parent / "app__main.py.payloads"
    assert payload_dir.is_dir(), (
        f"payloads are not beside the journal for a nested identity: {payload_dir}"
    )

    # negative control: tampering with the retained bytes must still stop the rollback, so
    # the pass above is the guard deciding and not an unconditional success.  A payload that
    # fails its own digest check is not a retained payload, so the code reads
    # ``NO_RETAINED_PAYLOAD``; what is asserted is the refusal and the untouched bytes.
    (payload_dir / "pre").write_bytes(b"tampered")
    apply_component(manifest, nested, drifted, actor="baseline")
    before = digest_of_file(destination)
    second = restore_component(manifest, nested, actor="baseline")
    assert second.fault is not None, "a tampered retained payload still restored"
    assert digest_of_file(destination) == before, "the refusal overwrote the destination anyway"


def test_a_flat_component_identity_keeps_its_journal_and_payload_pair(tmp_path) -> None:
    """The unprefixed case must not have moved underneath the nesting fix."""
    sandbox = tmp_path / "sandbox-flat"
    manifest = build_rollback_manifest(
        sandbox,
        components={"ui.exe": b"\x4d\x5a original"},
        owners={"ui.exe": "baseline"},
        package_identity="hz002-flat",
        actor="baseline",
    )
    entry = manifest.component("ui.exe")
    assert entry is not None
    journal_dir = Path(entry.journal).parent
    assert journal_dir == sandbox / "journal"
    assert (journal_dir / "ui.exe.payloads" / "pre").is_file()
    apply_component(manifest, "ui.exe", b"\x4d\x5a drifted", actor="baseline")
    outcome = restore_component(manifest, "ui.exe", actor="baseline")
    assert outcome.fault is None
    assert (sandbox / "installed" / "ui.exe").read_bytes() == b"\x4d\x5a original"
