"""HZ-062 semantic workspace: ACL-first, OS-neutral, freshness-visible exact fallback.

Every rule in the brief is asserted together with a **discriminating negative control** --
the paired assertion that would fail if the mechanism under test were replaced by
something vacuous (a filter that denies everything, a normalizer that collapses every
path to one value, a comparator that matches substrings, an always-``UNAVAILABLE`` facet,
a result that always answers ``PARTIAL``).

Offline and deterministic: ``tmp_path`` only, an injected frozen clock, injected adapters,
no socket, no model, no GPU, no real device.  Anything that would need one is asserted as
``NOT_CHECKED``, never as a pass (ARCHITECTURE §13 #3).
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.plan import PlanStep
from li.workspace import (
    AclScope,
    Facet,
    FacetOutcome,
    Listed,
    OcrFacet,
    RootGrant,
    SemanticWorkspace,
    actions_facet,
    apps_facet,
    availability_ladder,
    embeddings_facet,
    rag_index_facet,
    reverify,
    settings_facet,
    walk_listing,
)
from li.workspace import ocr as ocr_module
from li.workspace.acl import AclPartition, redact
from li.workspace.contract import (
    FACETS,
    Candidate,
    Ref,
    WorkspaceContractError,
    WorkspaceHit,
    WorkspaceQuery,
    WorkspaceResult,
    make_provenance,
    normalize_target,
    parse_ref,
)
from li.workspace.fallback import (
    ExactFallback,
    is_exact_match,
    normalize_text,
    scan as exact_scan,
)
from li.workspace.freshness import (
    CODE_NO_VERIFIER,
    CODE_TARGET_CHANGED,
    CODE_TARGET_UNREADABLE,
    Freshness,
    IndexState,
    Reverification,
    fixed_clock,
    index_state,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FROZEN = "2026-09-24T00:00:00+00:00"
YESTERDAY = "2026-09-23T00:00:00+00:00"

#: A secret whose every 4-character window contains a non-hexadecimal letter, so a
#: substring hit in a result blob cannot coincidentally collide with a ``sha256`` digest.
SECRET = "Sup3r-Sekrit-Qz7LmVx9Wk"
POSIX_ROOT = "/srv/jeh/docs"
WINDOWS_ROOT = "C:\\srv\\jeh\\docs"
DOCS = "documents/alpha.txt"
VAULT = "secrets/notes.txt"
DOCS_WIRE = "docs://documents/alpha.txt"
VAULT_WIRE = "docs://secrets/notes.txt"

_LANE_MODULES = (
    "li/workspace/__init__.py",
    "li/workspace/contract.py",
    "li/workspace/acl.py",
    "li/workspace/freshness.py",
    "li/workspace/fallback.py",
    "li/workspace/ocr.py",
)


# --------------------------------------------------------------------- helpers


def clock():
    return fixed_clock(FROZEN)


def record_grants():
    return (
        RootGrant("apps", facets=(Facet.APPS,)),
        RootGrant("settings", facets=(Facet.SETTINGS,)),
        RootGrant("actions", facets=(Facet.ACTIONS,)),
    )


def make_scope(
    *,
    root: str = POSIX_ROOT,
    root_id: str = "docs",
    denied_namespaces: tuple[str, ...] = (),
    denied_facets: tuple[str, ...] = (),
    allow_secret: bool = False,
    with_records: bool = False,
) -> AclScope:
    grants = (RootGrant(root_id, root),)
    if with_records:
        grants = grants + record_grants()
    return AclScope(
        authority_id="auth-0001",
        grants=grants,
        denied_namespaces=tuple(denied_namespaces),
        denied_facets=tuple(denied_facets),
        allow_secret=allow_secret,
    )


def entry(
    location: str,
    payload: str | bytes | None = "alpha contents",
    *,
    observed_at: str | None = FROZEN,
    classification: str = "internal",
    secret_values: tuple[str, ...] = (),
    metadata: dict | None = None,
    index_generation: str | None = None,
    unreadable: bool = False,
) -> Listed:
    return Listed(
        location=location,
        payload=payload.encode("utf-8") if isinstance(payload, str) else payload,
        observed_at=observed_at,
        classification=classification,
        secret_values=tuple(secret_values),
        metadata={"size": "17", "type": "text"} if metadata is None else metadata,
        index_generation=index_generation,
        unreadable=unreadable,
    )


def static_listing(*entries: Listed, opened: list[str] | None = None):
    """A listing that hands out fixed entries and records what it was asked to read.

    It deliberately does *not* filter by scope -- that is the point.  An over-broad or
    buggy backend must still be unable to leak, because the ACL partition runs after the
    backend and before any score is computed.
    """

    def _listing(scoped: AclScope):
        out = []
        for item in entries:
            if opened is not None and item.payload is not None:
                opened.append(str(item.location))
            out.append(item)
        return out

    return _listing


def spy_scorer(sink: list[str]):
    def _score(candidate: Candidate, query: WorkspaceQuery) -> float:
        sink.append(candidate.ref.wire)
        return 1.0 if candidate.terms else 0.0

    return _score


def fragments(value: str, minimum: int = 4) -> tuple[str, ...]:
    return tuple(
        value[start : start + width]
        for width in range(minimum, len(value) + 1)
        for start in range(0, len(value) - width + 1)
    )


def assert_no_secret(blob: str, secret: str = SECRET) -> None:
    folded = blob.casefold()
    for fragment in fragments(secret):
        assert fragment.casefold() not in folded, fragment


def stale_index_facet(query: WorkspaceQuery, scoped: AclScope) -> FacetOutcome:
    """A candidate generator whose snapshot is a day old."""
    ref = scoped.resolve(f"{POSIX_ROOT}/{DOCS}")
    return FacetOutcome(
        facet=Facet.CONTENT,
        state=AvailabilityState.AVAILABLE,
        candidates=(
            Candidate(
                ref=ref,
                facet=Facet.CONTENT,
                obj_type="file",
                label=ref.name,
                terms=("alpha", "contents"),
                excerpt="alpha contents",
                digest="sha256:" + ("b" * 64),
                observed_at=YESTERDAY,
                index_generation="gen-2026-09-23",
                provenance_source="derived",
            ),
        ),
    )


def empty_index_facet(query: WorkspaceQuery, scoped: AclScope) -> FacetOutcome:
    return FacetOutcome(facet=Facet.CONTENT, state=AvailabilityState.AVAILABLE)


def reject_any_index_facet(query: WorkspaceQuery, scoped: AclScope) -> FacetOutcome:
    raise AssertionError("the deterministic exact path must not consult an index")


class _App:
    """Duck-typed stand-in for ``InstalledAppRecord`` (the real record rejects secrets)."""

    def __init__(self, name: str, **fields: str) -> None:
        self.name = name
        self.app_id = f"reg:{name}"
        self.source = "registry_uninstall"
        self.presence = "installed"
        for key, value in fields.items():
            setattr(self, key, value)


def _boom(location: str) -> bytes:
    raise PermissionError(f"the adapter may not reopen {location}")


# ------------------------------------------------ 1. the query contract (§7, §5.4)


def test_the_contract_exposes_exactly_the_eight_facets_section_names():
    assert FACETS == (
        "filename",
        "metadata",
        "content",
        "ocr",
        "embeddings",
        "apps",
        "settings",
        "actions",
    )
    assert set(Facet) == set(FACETS)
    assert Facet.EMBEDDINGS == "embeddings"
    # negative control: a facet the contract does not have is refused, not ignored
    with pytest.raises(WorkspaceContractError):
        WorkspaceQuery(query_id="q", text="alpha", facets=("vibes",))
    with pytest.raises(WorkspaceContractError):
        Candidate(ref=parse_ref(DOCS), facet="thumbnail", obj_type="file", label="x")


def test_query_facet_order_is_canonical_so_the_digest_is_order_free():
    one = WorkspaceQuery(query_id="q", text="alpha", facets=("ocr", "filename"))
    other = WorkspaceQuery(query_id="q", text="alpha", facets=("filename", "ocr"))
    assert one.facets == ("filename", "ocr") == other.facets
    assert one.digest() == other.digest()
    # negative control: a genuinely different facet set is a different digest
    assert WorkspaceQuery(query_id="q", text="alpha", facets=("filename",)).digest() != one.digest()


def test_a_hit_carries_source_provenance_index_state_freshness_observed_at_digest_trust():
    ref = parse_ref(DOCS, roots={"docs": POSIX_ROOT})
    digest = "sha256:" + ("a" * 64)
    freshness = Freshness(state=IndexState.FRESH, observed_at=FROZEN, age_seconds=0)
    hit = WorkspaceHit(
        ref=ref,
        source=Facet.CONTENT,
        provenance=make_provenance(ref, digest=digest, observed_at=FROZEN),
        index_state=IndexState.FRESH,
        freshness=freshness,
        observed_at=FROZEN,
        digest=digest,
        trust="trusted",
        label=ref.name,
    )
    assert hit.source == "content"
    assert hit.provenance.ref == ref.wire
    assert hit.index_state is IndexState.FRESH
    assert hit.freshness is freshness
    assert hit.observed_at == freshness.observed_at == hit.provenance.observed_at
    assert hit.digest == hit.provenance.digest
    assert hit.trust == hit.provenance.trust == "trusted"
    assert hit.usable_for_action is True
    assert json.loads(json.dumps(hit.to_public_dict()))["provenance"]["digest"] == digest


def test_a_hit_may_not_report_a_digest_that_disagrees_with_its_own_provenance():
    """Anti-laundering: the flattened fields are checked against the evidence they cite."""
    ref = parse_ref(DOCS, roots={"docs": POSIX_ROOT})
    shared = dict(
        ref=ref,
        source=Facet.CONTENT,
        index_state=IndexState.FRESH,
        freshness=Freshness(state=IndexState.FRESH, observed_at=FROZEN, age_seconds=0),
        observed_at=FROZEN,
        trust="trusted",
        label="alpha.txt",
    )
    with pytest.raises(WorkspaceContractError, match="provenance digest"):
        WorkspaceHit(
            provenance=make_provenance(
                ref, digest="sha256:" + ("a" * 64), observed_at=FROZEN
            ),
            digest="sha256:" + ("c" * 64),
            **shared,
        )
    # negative control: the same hit with a matching digest constructs fine
    ok = WorkspaceHit(
        provenance=make_provenance(ref, digest="sha256:" + ("a" * 64), observed_at=FROZEN),
        digest="sha256:" + ("a" * 64),
        **shared,
    )
    assert ok.digest == "sha256:" + ("a" * 64)


def test_a_hit_may_not_look_fresher_than_the_index_it_came_from():
    ref = parse_ref(DOCS, roots={"docs": POSIX_ROOT})
    digest = "sha256:" + ("a" * 64)
    with pytest.raises(WorkspaceContractError, match="fresher"):
        WorkspaceHit(
            ref=ref,
            source=Facet.CONTENT,
            provenance=make_provenance(ref, digest=digest, observed_at=FROZEN),
            index_state=IndexState.STALE,
            freshness=Freshness(state=IndexState.FRESH, observed_at=FROZEN, age_seconds=0),
            observed_at=FROZEN,
            digest=digest,
            trust="trusted",
            label="alpha.txt",
        )
    # negative control: honestly-stale constructs, and is candidate-only
    stale = WorkspaceHit(
        ref=ref,
        source=Facet.CONTENT,
        provenance=make_provenance(ref, digest=digest, observed_at=YESTERDAY),
        index_state=IndexState.STALE,
        freshness=Freshness.evaluate(YESTERDAY, now=FROZEN, max_age_seconds=900),
        observed_at=YESTERDAY,
        digest=digest,
        trust="trusted",
        label="alpha.txt",
    )
    assert stale.stale is True
    assert stale.usable_for_action is False
    assert stale.candidate_only is True
    assert stale.action_fault() is not None


def test_a_hit_reference_is_a_registered_ref_the_planner_accepts_unchanged():
    hit_ref = parse_ref(f"{POSIX_ROOT}/{DOCS}", roots={"docs": POSIX_ROOT})
    step = PlanStep(
        step_id="step-01",
        capability="files.open",
        capability_version="1",
        target=hit_ref.wire,
        postcondition="the named document is open",
    )
    assert step.target == DOCS_WIRE
    assert step.effect.value == "READ"
    # negative control: free text is still refused by the planner
    with pytest.raises(ValueError):
        PlanStep(
            step_id="step-01",
            capability="files.open",
            capability_version="1",
            target="that alpha thing",
            postcondition="the named document is open",
        )


def test_a_query_may_not_carry_a_raw_string_target():
    with pytest.raises(WorkspaceContractError):
        WorkspaceQuery(query_id="q", text="alpha", targets=("documents/alpha.txt",))
    # negative control: the builder normalizes it into a Ref and that is accepted
    built = WorkspaceQuery.build("q", "alpha", targets=["documents/alpha.txt"])
    assert isinstance(built.targets[0], Ref)


# ------------------------------------------------------- 2. OS-neutrality (§13 #12)


def _tree(relative: str) -> ast.Module:
    return ast.parse((REPO_ROOT / relative).read_text(encoding="utf-8"))


def _code_strings(tree: ast.Module) -> list[str]:
    """String constants that are *data*, excluding docstrings (prose about the rules)."""
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def test_no_lane_module_imports_a_registry_native_api_or_windows_probe():
    forbidden = {
        "winreg",
        "ctypes",
        "msvcrt",
        "wintypes",
        "pywintypes",
        "win32api",
        "win32con",
        "win32file",
        "platform",
    }
    for relative in _LANE_MODULES:
        tree = _tree(relative)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not imported & forbidden, f"{relative} imports {imported & forbidden}"
        attributes = {
            f"{node.value.id}.{node.attr}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
        }
        assert not any(name.endswith(".windll") for name in attributes), relative


def test_the_same_scan_does_flag_the_windows_inventory_reference():
    """Proves the scan above discriminates: that module really does import ``winreg``."""
    sourced = {
        alias.name.split(".")[0]
        for node in ast.walk(_tree("li/capabilities/windows_inventory.py"))
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "winreg" in sourced


_WATCH = (
    "winreg",
    "ctypes",
    "_ctypes",
    "msvcrt",
    "wintypes",
    "pywintypes",
    "win32api",
    "win32con",
    "win32file",
    "win32security",
)


def _platform_modules(extra_imports: str) -> set[str]:
    """Modules the interpreter had loaded, and which *that* import additionally pulled.

    Measured as a delta because a Windows CPython already loads ``winreg`` from ``site``
    before any user code runs -- an absolute check would test the OS, not the import.
    """
    script = (
        "import sys, json\n"
        f"watch = {(_WATCH,)!r}[0]\n"
        "base = {m for m in sys.modules if m in watch}\n"
        f"{extra_imports}\n"
        "print(json.dumps(sorted({m for m in sys.modules if m in watch} - base)))\n"
    )
    run = subprocess.run(
        [sys.executable, "-B", "-c", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert run.returncode == 0, run.stderr
    return set(json.loads(run.stdout))


def test_importing_the_lane_pulls_no_windows_module_into_sys_modules():
    assert _platform_modules("import li.workspace, li.workspace.contract, li.workspace.acl") == set()
    assert _platform_modules("import li.workspace.freshness, li.workspace.fallback") == set()
    assert _platform_modules("import li.workspace.ocr") == set()
    # negative control: the same delta probe *does* report the platform modules the
    # Windows-coupled baseline module pulls, so the three checks above are evidence.
    coupled = _platform_modules("import li.file_operations")
    assert "ctypes" in coupled, coupled


#: A single letter (not the tail of a scheme name) followed by ``:`` and a separator --
#: the shape of a Windows drive-anchored path.  ``docs://`` must not match it, because a
#: registered reference is exactly what the contract is allowed to emit.
DRIVE_SHAPE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")


def test_no_shared_contract_string_encodes_a_drive_letter_or_names_a_native_api():
    for relative in _LANE_MODULES:
        for text in _code_strings(_tree(relative)):
            assert not any(
                marker in text for marker in ("winreg", "windll", "ctypes", "msvcrt")
            ), f"{relative} names a native API in data: {text[:60]!r}"
            assert not DRIVE_SHAPE.search(text), (
                f"{relative} carries a volume-anchored literal: {text[:60]!r}"
            )
    # negative control: the probe does fire on the shape it is meant to catch, and does
    # not fire on the registered-reference form the contract is allowed to emit.
    assert DRIVE_SHAPE.search("C:\\srv\\jeh\\docs\\documents\\alpha.txt")
    assert not DRIVE_SHAPE.search("docs://documents/alpha.txt")
    assert not DRIVE_SHAPE.search("apps://")


def test_the_same_query_serialises_identically_in_both_spellings():
    posix = WorkspaceQuery.build(
        "q-portable",
        "alpha",
        granted_roots={"docs": POSIX_ROOT},
        targets=[f"{POSIX_ROOT}/{DOCS}"],
    )
    windows = WorkspaceQuery.build(
        "q-portable",
        "alpha",
        granted_roots={"docs": WINDOWS_ROOT},
        targets=["C:\\srv\\jeh\\docs\\documents\\alpha.txt"],
    )
    assert posix.canonical() == windows.canonical()
    assert posix.digest() == windows.digest()
    assert posix.targets[0].wire == windows.targets[0].wire == DOCS_WIRE
    # negative control: a different location is not collapsed onto the same form
    other = WorkspaceQuery.build(
        "q-portable",
        "alpha",
        granted_roots={"docs": POSIX_ROOT},
        targets=[f"{POSIX_ROOT}/documents/beta.txt"],
    )
    assert other.digest() != posix.digest()


def test_a_windows_spelling_is_normalised_not_rejected_and_keeps_its_volume_for_reopen():
    windows = parse_ref(
        "C:\\srv\\jeh\\docs\\documents\\alpha.txt", roots={"docs": WINDOWS_ROOT}
    )
    posix = parse_ref("/srv/jeh/docs/documents/alpha.txt", roots={"docs": POSIX_ROOT})
    assert windows.kind == posix.kind == "registered"
    assert windows.location == "c:/srv/jeh/docs/documents/alpha.txt"
    assert posix.location == "/srv/jeh/docs/documents/alpha.txt"
    # negative control: an unrelated volume is *not* quietly mapped onto the granted one
    elsewhere = parse_ref("D:\\other\\documents\\alpha.txt", roots={"docs": WINDOWS_ROOT})
    assert elsewhere.kind == "rooted" and elsewhere.root_id == ""
    assert (
        make_scope(root=WINDOWS_ROOT).decide(elsewhere, facet=Facet.FILENAME).permitted
        is False
    )


@pytest.mark.parametrize(
    "raw",
    [
        "documents/alpha.txt",
        "documents\\alpha.txt",
        PurePosixPath("documents/alpha.txt"),
        PureWindowsPath("documents\\alpha.txt"),
    ],
)
def test_every_pathlike_spelling_normalizes_to_the_same_components(raw):
    assert normalize_target(raw) == ("", ("documents", "alpha.txt"), False)
    # negative control: an escaping component is refused, never normalized into a target
    with pytest.raises(WorkspaceContractError):
        normalize_target("documents/../secrets/notes.txt")
    with pytest.raises(WorkspaceContractError):
        normalize_target("documents/alpha\x00.txt")


# --------------------------------------------------------------- 3. ACL before ranking


def test_a_secret_in_a_denied_namespace_is_filtered_before_ranking_and_never_appears(
    no_network,
):
    scored: list[str] = []
    entries = (
        entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents"),
        entry(f"{POSIX_ROOT}/{VAULT}", f"note token={SECRET}"),
    )
    ws = SemanticWorkspace(
        listing=static_listing(*entries), clock=clock(), scorer=spy_scorer(scored)
    )
    result = ws.search(
        WorkspaceQuery(query_id="q", text="token"),
        make_scope(denied_namespaces=("secrets",)),
    )

    assert VAULT_WIRE not in {hit.ref.wire for hit in result.hits}
    blob = result.canonical()
    assert VAULT_WIRE not in blob
    assert "secrets/notes.txt" not in blob
    assert_no_secret(blob)
    # the decisive claim: ranking was provably never reached for that candidate
    assert VAULT_WIRE not in scored
    assert result.denied == 1
    assert result.denied_by == (("secrets", 1),)
    assert result.status != "COMPLETE"
    # negative control 1: the spy does fire for the permitted candidate
    assert DOCS_WIRE in scored
    # negative control 2: grant the namespace and the same record is ranked and returned
    open_scored: list[str] = []
    granted = SemanticWorkspace(
        listing=static_listing(*entries), clock=clock(), scorer=spy_scorer(open_scored)
    ).search(WorkspaceQuery(query_id="q", text="token"), make_scope())
    assert VAULT_WIRE in open_scored
    assert VAULT_WIRE in {hit.ref.wire for hit in granted.hits}
    assert granted.denied == 0


def test_a_denied_candidate_cannot_be_rescued_by_being_the_best_match():
    scored: list[str] = []

    def greedy(candidate: Candidate, query: WorkspaceQuery) -> float:
        # "sekrit" is the token the vault body contributes, so this scorer *wants* the
        # denied record: rank is what a filter-after-ranking bug would have rescued it.
        scored.append(candidate.ref.wire)
        return 1_000.0 if "sekrit" in candidate.terms else 1.0

    entries = (
        entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents"),
        entry(f"{POSIX_ROOT}/{VAULT}", f"token={SECRET}", secret_values=(SECRET,)),
    )
    refused = SemanticWorkspace(
        listing=static_listing(*entries), clock=clock(), scorer=greedy
    ).search(
        WorkspaceQuery(query_id="q", text=SECRET[:6]),
        make_scope(denied_namespaces=("secrets",)),
    )
    assert VAULT_WIRE not in scored
    assert SECRET not in refused.canonical()
    assert refused.hits and refused.hits[0].ref.wire == DOCS_WIRE
    # negative control: with the namespace granted the same scorer ranks it first
    open_scored: list[str] = []
    allowed = SemanticWorkspace(
        listing=static_listing(*entries), clock=clock(), scorer=greedy
    ).search(WorkspaceQuery(query_id="q", text=SECRET[:6]), make_scope())
    assert VAULT_WIRE in open_scored or VAULT_WIRE in scored
    assert allowed.hits and allowed.hits[0].ref.wire == VAULT_WIRE
    # the value is redacted even for a granted caller: a grant is not a disclosure
    assert SECRET not in allowed.canonical()


def test_partition_is_the_only_route_and_carries_no_denied_record_in_any_field():
    scoped = make_scope(denied_namespaces=("secrets",))
    pool = (
        Candidate(
            ref=scoped.resolve(f"{POSIX_ROOT}/{VAULT}"),
            facet=Facet.FILENAME,
            obj_type="file",
            label=SECRET,
        ),
        Candidate(
            ref=scoped.resolve(f"{POSIX_ROOT}/{DOCS}"),
            facet=Facet.FILENAME,
            obj_type="file",
            label="alpha.txt",
        ),
    )
    partition = scoped.partition(pool)
    assert isinstance(partition, AclPartition)
    assert [c.ref.wire for c in partition.permitted] == [DOCS_WIRE]
    assert partition.denied_count == 1
    assert SECRET not in json.dumps(partition.counts_by_namespace())
    assert SECRET not in json.dumps([d.ref.wire for d in partition.denied])
    assert partition.keys() == frozenset(c.key for c in partition.permitted)
    # negative control: the same call with the namespace allowed keeps both
    assert len(make_scope().partition(pool).permitted) == 2


def test_access_defaults_to_deny_and_a_grant_is_what_opens_it():
    ungranted = AclScope(authority_id="auth-0001")
    decision = ungranted.decide(parse_ref(f"{POSIX_ROOT}/{DOCS}"), facet=Facet.FILENAME)
    assert decision.permitted is False
    assert decision.code == "HZ_WORKSPACE_NO_GRANTS"
    assert decision.fault().state is AvailabilityState.DENIED
    # negative control: one matching grant permits the same reference
    granted = make_scope().decide(
        parse_ref(f"{POSIX_ROOT}/{DOCS}", roots={"docs": POSIX_ROOT}),
        facet=Facet.FILENAME,
    )
    assert granted.permitted is True and granted.fault() is None


def test_a_secret_classified_record_is_refused_unless_the_scope_explicitly_carries_it():
    scoped = make_scope()
    denied = scoped.decide(
        scoped.resolve(f"{POSIX_ROOT}/{DOCS}"), facet=Facet.CONTENT, classification="secret"
    )
    assert denied.permitted is False
    assert denied.code == "HZ_WORKSPACE_CLASSIFICATION_DENIED"
    # negative control
    carrying = make_scope(allow_secret=True)
    assert (
        carrying.decide(
            carrying.resolve(f"{POSIX_ROOT}/{DOCS}"),
            facet=Facet.CONTENT,
            classification="secret",
        ).permitted
        is True
    )


def test_a_denied_facet_is_never_evaluated_by_its_backend():
    calls: list[str] = []

    def provider(query: WorkspaceQuery, scoped: AclScope) -> FacetOutcome:
        calls.append("settings")
        return FacetOutcome(facet=Facet.SETTINGS, state=AvailabilityState.AVAILABLE)

    scoped = make_scope(with_records=True, denied_facets=("settings",))
    ws = SemanticWorkspace(
        listing=static_listing(), providers={Facet.SETTINGS: provider}, clock=clock()
    )
    result = ws.search(
        WorkspaceQuery(query_id="q", text="anything", facets=("settings",)), scoped
    )
    assert calls == [], "a refused facet was still run"
    assert result.facet("settings").state is AvailabilityState.DENIED
    assert result.facet("settings").code == "HZ_WORKSPACE_FACET_DENIED"
    # negative control: the same provider runs once the facet is in scope
    ws.search(
        WorkspaceQuery(query_id="q2", text="anything", facets=("settings",)),
        make_scope(with_records=True),
    )
    assert calls == ["settings"]


def test_a_permitted_record_keeps_the_file_but_loses_the_credential_value():
    scoped = make_scope()
    ws = SemanticWorkspace(
        listing=static_listing(
            entry(
                f"{POSIX_ROOT}/{DOCS}",
                f"alpha contents token={SECRET}",
                secret_values=(SECRET,),
            )
        ),
        clock=clock(),
    )
    result = ws.search(WorkspaceQuery(query_id="q", text="alpha"), scoped)
    assert DOCS_WIRE in result.canonical()
    assert SECRET not in result.canonical()
    assert "[redacted]" in result.canonical()
    # negative control: a record with no credential keeps its excerpt verbatim
    plain = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents")), clock=clock()
    ).search(WorkspaceQuery(query_id="q", text="alpha"), scoped)
    assert "alpha contents" in plain.canonical()
    assert "[redacted]" not in plain.canonical()


def test_redact_replaces_every_case_variant_and_leaves_other_text_alone():
    assert (
        redact("Token=AbC token=abc nothing", ("abc",))
        == "Token=[redacted] token=[redacted] nothing"
    )
    # longest needle first: the short secret is a prefix of the long one, so replacing the
    # long one first is what keeps any of it from surviving inside the replacement
    assert redact("x token=Sup3r-Sekrit end", ("Sup3r-Sekrit", "Sup3r")) == (
        "x token=[redacted] end"
    )
    # negative control: no needle, no change
    assert redact("nothing", ()) == "nothing"


def test_the_walked_listing_never_opens_a_denied_namespace(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    (docs / "documents").mkdir(parents=True)
    (docs / "secrets").mkdir()
    (docs / "documents" / "alpha.txt").write_text("alpha contents", encoding="utf-8")
    (docs / "secrets" / "notes.txt").write_text(f"token={SECRET}", encoding="utf-8")

    reads: list[str] = []
    original = Path.read_bytes

    def spy(self: Path) -> bytes:
        reads.append(self.name)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", spy)

    result = SemanticWorkspace(listing=walk_listing(), clock=clock()).search(
        WorkspaceQuery(query_id="q", text="token"),
        make_scope(root=docs.as_posix(), denied_namespaces=("secrets",)),
    )
    assert "notes.txt" not in reads, "a denied namespace was opened"
    assert "alpha.txt" in reads
    assert_no_secret(result.canonical())
    # never listed at all, so there is nothing even to count as refused
    assert result.hits == ()
    # negative control: grant the namespace and the same walk does open and find it
    reads.clear()
    shown = SemanticWorkspace(listing=walk_listing(), clock=clock()).search(
        WorkspaceQuery(query_id="q", text="token"), make_scope(root=docs.as_posix())
    )
    assert "notes.txt" in reads
    assert any("secrets" in hit.ref.wire for hit in shown.hits)


def test_the_walk_classifies_a_credential_named_file_without_opening_it(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "session_token.txt").write_text(f"token={SECRET}", encoding="utf-8")
    (docs / "notes.txt").write_text("notes", encoding="utf-8")
    scoped = make_scope(root=docs.as_posix())
    listed = {Path(item.location).name: item for item in walk_listing()(scoped)}
    assert listed["session_token.txt"].payload is None, "it was opened"
    assert listed["session_token.txt"].classification == "secret"
    # negative control: an ordinary file is opened and stays internal
    assert listed["notes.txt"].payload == b"notes"
    assert listed["notes.txt"].classification == "internal"


# ----------------------------------------------------------- 4. freshness and the gate


def test_the_max_age_rule_decides_fresh_then_stale():
    fresh = Freshness.evaluate(FROZEN, now=FROZEN, max_age_seconds=900)
    aged = Freshness.evaluate(YESTERDAY, now=FROZEN, max_age_seconds=900)
    assert (fresh.state, aged.state) == (IndexState.FRESH, IndexState.STALE)
    assert (fresh.age_seconds, aged.age_seconds) == (0, 86_400)
    # boundary control: exactly at the limit is still inside the rule
    assert (
        Freshness.evaluate(
            "2026-09-23T23:45:00+00:00", now=FROZEN, max_age_seconds=900
        ).state
        is IndexState.FRESH
    )
    assert index_state(None, now=FROZEN, max_age_seconds=900) is IndexState.UNKNOWN
    assert (
        index_state(FROZEN, now=FROZEN, max_age_seconds=900, present=False)
        is IndexState.UNKNOWN
    )


def test_an_unprovable_record_is_stale_not_maybe():
    for observed in (None, "", "yesterday", "2026-13-45T99:00:00+00:00"):
        freshness = Freshness.evaluate(observed, now=FROZEN, max_age_seconds=900)
        assert freshness.state is IndexState.UNKNOWN, observed
        assert freshness.usable_for_action is False, observed
    # a record stamped in the future is no proof of currency either
    future = Freshness.evaluate("2026-09-25T00:00:00+00:00", now=FROZEN, max_age_seconds=900)
    assert future.state is IndexState.UNKNOWN and future.usable_for_action is False
    # negative control: a real stamp inside the window is usable
    assert Freshness.evaluate(FROZEN, now=FROZEN, max_age_seconds=900).usable_for_action is True


def test_usable_for_action_is_exactly_not_stale_and_trusted():
    table = {
        (state.value, trust): Freshness(
            state=state, observed_at=FROZEN, age_seconds=0, trust=trust
        ).usable_for_action
        for state in IndexState
        for trust in ("trusted", "untrusted", "stale")
    }
    assert table == {
        ("fresh", "trusted"): True,
        ("fresh", "untrusted"): False,
        ("fresh", "stale"): False,
        ("stale", "trusted"): False,
        ("stale", "untrusted"): False,
        ("stale", "stale"): False,
        ("unknown", "trusted"): False,
        ("unknown", "untrusted"): False,
        ("unknown", "stale"): False,
    }
    # negative control: a digest that no longer matches voids a fresh state
    assert (
        Freshness(
            state=IndexState.FRESH, observed_at=FROZEN, age_seconds=0, digest_matches=False
        ).usable_for_action
        is False
    )


def test_a_stale_index_generates_candidates_only_and_never_a_complete_read():
    scoped = make_scope()
    ws = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents")),
        providers={Facet.CONTENT: stale_index_facet},
        clock=clock(),
        index_present=True,
        index_observed_at=YESTERDAY,
        index_generation="gen-2026-09-23",
    )
    result = ws.search(
        WorkspaceQuery(query_id="q", text="alpha.txt", facets=("content", "filename")), scoped
    )
    assert result.index_state is IndexState.STALE
    derived = [hit for hit in result.hits if hit.index_state is IndexState.STALE]
    assert derived and all(hit.usable_for_action is False for hit in derived)
    assert result.stale == len(derived)
    assert result.status == "PARTIAL"
    assert "stale=" in result.summary()
    # the index-free route is still actionable
    assert any(hit.exact and hit.usable_for_action for hit in result.hits)
    # negative control: require_fresh drops the leads instead of presenting them as answers
    strict = ws.search(
        WorkspaceQuery(
            query_id="q", text="alpha.txt", facets=("content",), require_fresh=True
        ),
        scoped,
    )
    assert all(hit.usable_for_action for hit in strict.hits)
    assert strict.stale >= 1


def test_the_action_gate_reopens_and_verifies_the_current_target():
    scoped = make_scope()
    ws = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents")), clock=clock()
    )
    result = ws.search(WorkspaceQuery(query_id="q", text="alpha.txt"), scoped)
    hit = next(hit for hit in result.hits if hit.source == Facet.CONTENT)
    assert hit.digest == "sha256:" + hashlib.sha256(b"alpha contents").hexdigest()

    ok = ws.reopen(hit, lambda location: b"alpha contents")
    assert ok.ok is True and ok.state is IndexState.FRESH and ok.fault() is None
    moved = ws.reopen(hit, lambda location: b"alpha contents (edited)")
    assert moved.ok is False and moved.code == CODE_TARGET_CHANGED
    assert moved.state is IndexState.STALE and moved.fault() is not None
    assert ws.reopen(hit, _boom).code == CODE_TARGET_UNREADABLE
    assert ws.reopen(hit, None).code == CODE_NO_VERIFIER
    assert ws.reopen(hit, lambda location: None).ok is False
    # negative control: a passing verdict is reachable, so the four failures above are the
    # gate deciding and not a fixture that can never pass
    assert ok.digest == hit.digest


def test_a_reverification_cannot_claim_success_without_a_fresh_digest():
    with pytest.raises(ValueError, match="fresh digest"):
        Reverification(ok=True, digest=None, observed_at=FROZEN, state=IndexState.STALE)
    with pytest.raises(ValueError, match="structured code"):
        Reverification(ok=False, digest=None, observed_at=None, state=IndexState.UNKNOWN)
    # negative control: an honest passing record builds
    assert Reverification(
        ok=True, digest="sha256:" + ("a" * 64), observed_at=FROZEN, state=IndexState.FRESH
    ).ok is True


def test_reverify_is_a_standalone_hook_and_reports_the_same_verdict():
    scoped = make_scope()
    ref = scoped.resolve(f"{POSIX_ROOT}/{DOCS}")

    def hit_for(observed_at: str, digest: str) -> WorkspaceHit:
        return WorkspaceHit(
            ref=ref,
            source=Facet.CONTENT,
            provenance=make_provenance(ref, digest=digest, observed_at=observed_at),
            index_state=IndexState.STALE,
            freshness=Freshness.evaluate(observed_at, now=FROZEN, max_age_seconds=900),
            observed_at=observed_at,
            digest=digest,
            trust="trusted",
            label="alpha.txt",
        )

    stale_digest = "sha256:" + ("d" * 64)
    hit = hit_for(YESTERDAY, stale_digest)
    assert hit.usable_for_action is False
    changed = reverify(hit, reader=lambda location: b"", now=FROZEN)
    assert changed.ok is False and changed.code == CODE_TARGET_CHANGED
    # negative control: the reopened bytes matching the cited digest is what clears it
    current = "sha256:" + hashlib.sha256(b"alpha contents").hexdigest()
    cleared = reverify(hit_for(YESTERDAY, current), reader=lambda location: b"alpha contents", now=FROZEN)
    assert cleared.ok is True and cleared.state is IndexState.FRESH


# --------------------------------------------------------- 5. deterministic fallback


def test_the_exact_fallback_finds_the_target_with_no_index_at_all():
    scoped = make_scope()
    ws = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents")), clock=clock()
    )
    query = WorkspaceQuery.build(
        "q",
        "alpha.txt",
        granted_roots={"docs": POSIX_ROOT},
        targets=[f"{POSIX_ROOT}/{DOCS}"],
    )
    result = ws.search(query, scoped)
    exact = [hit for hit in result.hits if hit.exact]
    assert exact and {hit.ref.wire for hit in exact} == {DOCS_WIRE}
    assert any(hit.usable_for_action for hit in exact)
    assert result.exact_fallback_used is True
    assert result.index_state is IndexState.UNKNOWN
    assert result.fallback_reason == "index_absent"
    # negative control: a name that is not listed produces no exact hit
    missing = ws.search(
        WorkspaceQuery.build("q2", "gamma.txt", granted_roots={"docs": POSIX_ROOT}), scoped
    )
    assert [hit for hit in missing.hits if hit.exact] == []


@pytest.mark.parametrize("condition", ["absent", "empty", "stale"])
def test_the_exact_fallback_returns_the_target_whatever_the_index_is_doing(condition):
    scoped = make_scope()
    listing = static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents"))
    kwargs = {"clock": clock()}
    if condition == "empty":
        kwargs.update(index_present=True, index_observed_at=FROZEN)
        provider = empty_index_facet
    elif condition == "stale":
        kwargs.update(
            index_present=True, index_observed_at=YESTERDAY, index_generation="gen-old"
        )
        provider = stale_index_facet
    else:
        provider = empty_index_facet
    ws = SemanticWorkspace(
        listing=listing, providers={Facet.CONTENT: provider}, **kwargs
    )
    result = ws.search(
        WorkspaceQuery(query_id="q", text="alpha.txt", facets=("filename", "content")), scoped
    )
    found = [hit for hit in result.hits if hit.exact and hit.ref.wire == DOCS_WIRE]
    assert found, condition
    assert any(hit.usable_for_action for hit in found), condition
    if condition == "absent":
        # an absent index is a refusal, not an empty answer
        assert result.facet("content").state is AvailabilityState.UNAVAILABLE
        assert result.facet("content").code == "HZ_WORKSPACE_INDEX_ABSENT"
    elif condition == "empty":
        assert result.facet("content").state is AvailabilityState.AVAILABLE
        assert result.facet("content").candidates == 0
    else:
        assert result.index_state is IndexState.STALE


def test_the_exact_fallback_never_consults_an_index_backend():
    scoped = make_scope()
    ws = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents")),
        providers={Facet.EMBEDDINGS: reject_any_index_facet},
        clock=clock(),
    )
    # only the filename facet is asked: the poisoned backend is never reached
    result = ws.search(
        WorkspaceQuery(query_id="q", text="alpha.txt", facets=("filename",)), scoped
    )
    assert any(hit.exact and hit.ref.wire == DOCS_WIRE for hit in result.hits)
    # negative control: a *failing* semantic facet is reported, not swallowed
    both = ws.search(
        WorkspaceQuery(query_id="q", text="alpha.txt", facets=("embeddings", "filename")),
        scoped,
    )
    assert both.facet("embeddings").state is AvailabilityState.UNAVAILABLE
    assert both.facet("embeddings").code == "HZ_WORKSPACE_FACET_BACKEND_FAILED"
    assert any(hit.exact and hit.ref.wire == DOCS_WIRE for hit in both.hits)


def test_exact_ordering_is_stable_across_runs_and_input_order():
    scoped = make_scope()
    entries = [
        entry(f"{POSIX_ROOT}/documents/beta.txt", "beta body"),
        entry(f"{POSIX_ROOT}/documents/alpha.txt", "alpha body"),
        entry(f"{POSIX_ROOT}/archive/alpha.txt", "alpha body"),
    ]
    orders = [entries, list(reversed(entries)), [entries[1], entries[2], entries[0]]]
    signatures = []
    for items in orders:
        result = SemanticWorkspace(listing=static_listing(*items), clock=clock()).search(
            WorkspaceQuery(query_id="q", text="alpha.txt", facets=("filename",)), scoped
        )
        signatures.append([hit.ref.wire for hit in result.hits])
    assert signatures[0] == signatures[1] == signatures[2]
    exact = [hit.ref.wire for hit in result.hits if hit.exact]
    assert exact == ["docs://archive/alpha.txt", "docs://documents/alpha.txt"]
    # negative control: a different needle gives a different answer, so this is not a stub
    other = SemanticWorkspace(listing=static_listing(*entries), clock=clock()).search(
        WorkspaceQuery(query_id="q", text="beta.txt", facets=("filename",)), scoped
    )
    assert [hit.ref.wire for hit in other.hits if hit.exact] == ["docs://documents/beta.txt"]


def test_exact_comparison_is_case_folded_and_path_normalised_but_not_fuzzy():
    scoped = make_scope()
    candidate = Candidate(
        ref=scoped.resolve(f"{POSIX_ROOT}/documents/alpha.txt"),
        facet=Facet.FILENAME,
        obj_type="file",
        label="alpha.txt",
        terms=("alpha",),
    )
    for spelling in (
        "alpha.txt",
        "ALPHA.TXT",
        "documents/alpha.txt",
        "documents\\ALPHA.txt",
        "docs://documents/alpha.txt",
        "  alpha.txt  ",
        PureWindowsPath("DOCUMENTS\\alpha.TXT"),
    ):
        assert is_exact_match(str(spelling), candidate), spelling
    # negative control: a prefix, a near-miss and a wrong directory are NOT exact
    for wrong in ("alph", "alpha.tx", "alpha.txtx", "gamma.txt", "document/alpha.txt"):
        assert not is_exact_match(wrong, candidate), wrong
    assert normalize_text("documents\\ALPHA.txt") == normalize_text("Documents/alpha.txt")


def test_the_fallback_refuses_to_call_an_incomplete_scan_conclusive():
    scoped = make_scope()
    pool = [
        Candidate(
            ref=scoped.resolve(f"{POSIX_ROOT}/{DOCS}"),
            facet=Facet.FILENAME,
            obj_type="file",
            label="alpha.txt",
        )
    ]
    whole = ExactFallback(
        query_text="alpha.txt", matches=exact_scan("alpha.txt", pool), examined=1
    )
    assert whole.found is True and whole.conclusive is True
    # negative control: one unreadable entry makes "it is not there" unclaimable
    partial = ExactFallback(
        query_text="gamma.txt", matches=(), examined=2, unreadable=1, complete=False
    )
    assert partial.found is False and partial.conclusive is False


def test_the_result_digest_is_independent_of_hash_randomisation():
    script = (
        "import sys; sys.path.insert(0, %r)\n"
        "from li.workspace import SemanticWorkspace, Listed, fixed_clock\n"
        "from li.workspace.acl import AclScope, RootGrant\n"
        "from li.workspace.contract import WorkspaceQuery\n"
        "scoped = AclScope(authority_id='a', grants=(RootGrant('docs', %r),))\n"
        "def listing(sc):\n"
        "    return [Listed(location=%r, payload=b'beta', observed_at=%r, metadata={'size':'4'}),\n"
        "            Listed(location=%r, payload=b'alpha', observed_at=%r, metadata={'size':'5'})]\n"
        "ws = SemanticWorkspace(listing=listing, clock=fixed_clock(%r))\n"
        "q = WorkspaceQuery(query_id='q', text='alpha.txt', facets=('filename','metadata','content'))\n"
        "print(ws.search(q, scoped).canonical())\n"
    ) % (
        str(REPO_ROOT),
        POSIX_ROOT,
        f"{POSIX_ROOT}/documents/beta.txt",
        FROZEN,
        f"{POSIX_ROOT}/documents/alpha.txt",
        FROZEN,
        FROZEN,
    )
    digests = set()
    for seed in ("0", "1", "982451653"):
        run = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
            env=dict(os.environ, PYTHONHASHSEED=seed),
        )
        assert run.returncode == 0, run.stderr
        digests.add(run.stdout.strip())
    assert len(digests) == 1, digests
    blob = digests.pop()
    # negative control: the stability is over a multi-hit ordering, not one item
    assert blob.count(DOCS_WIRE) >= 3
    assert '"status":"PARTIAL"' in blob or '"status":"COMPLETE"' in blob


# ----------------------------------------------------------------- 6. the OCR facet


def test_ocr_without_an_engine_reports_unavailable_with_a_code_not_an_empty_answer():
    probe = OcrFacet(None).probe()
    assert probe.state is AvailabilityState.UNAVAILABLE
    assert probe.code == ocr_module.CODE_ENGINE_ABSENT
    assert probe.conclusive is False
    assert probe.candidates == ()
    # and in a live search the caller sees the state, not a blank result
    scoped = make_scope()
    result = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/scan.png", b"png-bytes")), clock=clock()
    ).search(
        WorkspaceQuery(query_id="q", text="invoice", facets=("ocr", "filename")), scoped
    )
    assert result.facet("ocr").state is AvailabilityState.UNAVAILABLE
    assert result.facet("ocr").code == ocr_module.CODE_ENGINE_ABSENT
    assert result.status != "COMPLETE"
    # negative control: the same query with an injected engine produces an OCR hit
    with_engine = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/scan.png", b"png-bytes")),
        ocr=OcrFacet(lambda location, payload: "invoice total 42"),
        clock=clock(),
    ).search(WorkspaceQuery(query_id="q", text="invoice", facets=("ocr",)), scoped)
    assert with_engine.facet("ocr").state is AvailabilityState.AVAILABLE
    assert [hit.source for hit in with_engine.hits] == ["ocr"]


def test_a_facet_may_not_return_candidates_beside_a_non_success_state():
    candidate = Candidate(ref=parse_ref(DOCS), facet=Facet.OCR, obj_type="file", label="a.png")
    with pytest.raises(WorkspaceContractError):
        FacetOutcome(
            facet=Facet.OCR,
            state=AvailabilityState.UNAVAILABLE,
            code="HZ_TEST",
            candidates=(candidate,),
        )
    with pytest.raises(WorkspaceContractError):
        FacetOutcome(facet=Facet.OCR, state=AvailabilityState.DENIED)
    # negative control: the same candidate under AVAILABLE is fine and conclusive
    ok = FacetOutcome(facet=Facet.OCR, state=AvailabilityState.AVAILABLE, candidates=(candidate,))
    assert ok.conclusive is True and ok.fault() is None


def test_an_ocr_engine_that_raises_is_an_unavailable_facet_not_a_blank_page():
    def broken(location: str, payload: bytes) -> str:
        raise RuntimeError("engine died")

    outcome = OcrFacet(broken).read([(parse_ref("scan.png"), b"png")], observed_at=FROZEN)
    assert outcome.state is AvailabilityState.UNAVAILABLE
    assert outcome.code == ocr_module.CODE_ENGINE_FAILED
    assert outcome.candidates == () and outcome.unreadable == 1
    assert outcome.conclusive is False
    # negative control: a page that really is blank is a completed read, marked as such
    blank = OcrFacet(lambda location, payload: "   ").read(
        [(parse_ref("scan.png"), b"png")], observed_at=FROZEN
    )
    assert blank.state is AvailabilityState.AVAILABLE and len(blank.candidates) == 1
    assert ocr_module.CODE_NO_TEXT.casefold() in blank.candidates[0].terms


def test_a_partial_ocr_run_is_degraded_and_a_low_confidence_guess_is_not_a_match():
    def sometimes(location: str, payload: bytes):
        if location.endswith("b.png"):
            raise RuntimeError("one page failed")
        return "readable page"

    mixed = OcrFacet(sometimes).read(
        [(parse_ref("a.png"), b"1"), (parse_ref("b.png"), b"2")], observed_at=FROZEN
    )
    assert mixed.state is AvailabilityState.DEGRADED
    assert mixed.code == ocr_module.CODE_ENGINE_FAILED
    assert len(mixed.candidates) == 1 and mixed.unreadable == 1

    unsure = OcrFacet(
        lambda location, payload: ocr_module.OcrReading(text="probably", confidence=0.2),
        min_confidence=0.5,
    ).read([(parse_ref("a.png"), b"1")], observed_at=FROZEN)
    assert unsure.state is AvailabilityState.UNAVAILABLE  # the only guess was below the floor
    assert unsure.unreadable == 1 and unsure.candidates == ()
    # negative control: above the floor, the same engine is conclusive
    confident = OcrFacet(
        lambda location, payload: ocr_module.OcrReading(text="clear text", confidence=0.9),
        min_confidence=0.5,
    ).read([(parse_ref("a.png"), b"1")], observed_at=FROZEN)
    assert confident.state is AvailabilityState.AVAILABLE and confident.conclusive is True


def test_ocr_skips_an_artifact_it_cannot_use_rather_than_failing():
    outcome = OcrFacet(lambda location, payload: "unexpected").read(
        [(parse_ref("notes.txt"), b"hi")], observed_at=FROZEN
    )
    assert outcome.state is AvailabilityState.AVAILABLE
    assert outcome.skipped == 1 and outcome.candidates == ()
    # negative control: a usable suffix does produce a candidate
    capable = OcrFacet(lambda location, payload: "scanned text").read(
        [(parse_ref("scan.pdf"), b"hi")], observed_at=FROZEN
    )
    assert capable.candidates and capable.skipped == 0


def test_a_disabled_ocr_facet_is_disabled_with_a_code_and_is_never_success():
    outcome = OcrFacet(lambda location, payload: "text", enabled=False).probe()
    assert outcome.state is AvailabilityState.DISABLED
    assert outcome.code == ocr_module.CODE_FACET_DISABLED
    assert outcome.state.value in NON_SUCCESS_STATES
    assert outcome.conclusive is False


# --------------------------------------------- index deletion and the re-verify handoff


def snapshot_index_facet(index_file: Path, *, generation: str = "gen-1"):
    """A content facet backed by a file the caller can delete mid-test."""

    def _provide(query: WorkspaceQuery, scoped: AclScope) -> FacetOutcome:
        rows = json.loads(index_file.read_text(encoding="utf-8"))
        return FacetOutcome(
            facet=Facet.CONTENT,
            state=AvailabilityState.AVAILABLE,
            candidates=tuple(
                Candidate(
                    ref=scoped.resolve(row["path"]),
                    facet=Facet.CONTENT,
                    obj_type="file",
                    label=row["path"].replace("\\", "/").rsplit("/", 1)[-1],
                    terms=tuple(row["excerpt"].split()),
                    excerpt=row["excerpt"],
                    digest=row["digest"],
                    observed_at=row["observed_at"],
                    index_generation=generation,
                    provenance_source="derived",
                )
                for row in rows
            ),
        )

    return _provide


def snapshot_rows(body: str) -> str:
    return json.dumps(
        [
            {
                "path": f"{POSIX_ROOT}/{DOCS}",
                "excerpt": body,
                "digest": "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest(),
                "observed_at": FROZEN,
            }
        ]
    )


def test_deleting_the_index_entirely_still_returns_the_exact_target(tmp_path):
    scoped = make_scope()
    index_file = tmp_path / "index.json"
    index_file.write_text(snapshot_rows("snapshot of alpha"), encoding="utf-8")
    ws = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents")),
        providers={Facet.CONTENT: snapshot_index_facet(index_file)},
        clock=clock(),
        index_present=True,
        index_observed_at=FROZEN,
        index_generation="gen-1",
    )
    query = WorkspaceQuery(query_id="q", text="alpha.txt", facets=("filename", "content"))
    before = ws.search(query, scoped)
    assert {hit.ref.wire for hit in before.hits} == {DOCS_WIRE}
    assert len(before.hits) > 1, "the index row and the live listing should both answer"
    assert before.facet("content").candidate_count == 1

    # the index is now gone: same query, same answer for the named target
    index_file.unlink()
    assert not index_file.exists()
    after = ws.search(query, scoped)
    exact = [hit for hit in after.hits if hit.exact]
    assert {hit.ref.wire for hit in exact} == {DOCS_WIRE}
    assert all(hit.usable_for_action for hit in exact)
    # and the loss is *reported*, not absorbed: the content facet did not run
    assert after.facet("content").state is AvailabilityState.UNAVAILABLE
    assert after.facet("content").code == "HZ_WORKSPACE_FACET_BACKEND_FAILED"
    assert after.status == "PARTIAL"
    assert after.complete is False
    # negative control: restore the file and the index row answers again
    index_file.write_text(snapshot_rows("snapshot of alpha"), encoding="utf-8")
    restored = ws.search(query, scoped)
    assert restored.facet("content").state is AvailabilityState.AVAILABLE
    assert restored.facet("content").candidate_count == 1


def test_a_stale_candidate_becomes_actionable_only_after_the_adapter_reopens_it():
    scoped = make_scope()
    body = "snapshot of alpha"
    digest = "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()

    def provider(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        ref = scope.resolve(f"{POSIX_ROOT}/{DOCS}")
        return FacetOutcome(
            facet=Facet.CONTENT,
            state=AvailabilityState.AVAILABLE,
            candidates=(
                Candidate(
                    ref=ref,
                    facet=Facet.CONTENT,
                    obj_type="file",
                    label=ref.name,
                    terms=tuple(body.split()),
                    excerpt=body,
                    digest=digest,
                    observed_at=YESTERDAY,
                    index_generation="gen-yesterday",
                    provenance_source="derived",
                ),
            ),
        )

    ws = SemanticWorkspace(
        listing=static_listing(),
        providers={Facet.CONTENT: provider},
        clock=clock(),
        index_present=True,
        index_observed_at=YESTERDAY,
        index_generation="gen-yesterday",
    )
    result = ws.search(
        WorkspaceQuery(query_id="q", text="alpha.txt", facets=("content",)), scoped
    )
    assert len(result.hits) == 1
    lead = result.hits[0]
    assert lead.index_state is IndexState.STALE
    assert lead.usable_for_action is False
    assert lead.action_fault().code.startswith("HZ_WORKSPACE")
    assert result.candidate_only_hits == (lead,)

    # the §7 handoff: reopen and verify the *current* target before any effect
    verified = ws.reopen(lead, lambda location: body.encode("utf-8"))
    assert verified.ok is True and verified.digest == digest
    moved = ws.reopen(lead, lambda location: b"the target changed" )
    assert moved.ok is False and moved.code == CODE_TARGET_CHANGED
    assert moved.fault().to_public_dict()["safe_to_retry"] is False


def test_a_windows_input_never_reaches_the_wire_form_of_a_result():
    scoped = make_scope(root=WINDOWS_ROOT)
    ws = SemanticWorkspace(
        listing=static_listing(
            entry("C:\\srv\\jeh\\docs\\documents\\alpha.txt", "alpha contents")
        ),
        clock=clock(),
    )
    result = ws.search(
        WorkspaceQuery.build(
            "q-win",
            "alpha.txt",
            granted_roots={"docs": WINDOWS_ROOT},
            targets=["C:\\srv\\jeh\\docs\\documents\\alpha.txt"],
        ),
        scoped,
    )
    blob = result.canonical()
    assert DOCS_WIRE in blob
    assert "\\" not in blob, "a separator-only spelling reached the shared wire form"
    assert result.hits
    # negative control: the reopen handle keeps the volume, it is not stripped away
    assert result.hits[0].ref.location == "c:/srv/jeh/docs/documents/alpha.txt"


def test_the_ocr_facet_never_reopens_a_location_it_was_not_given(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    (docs / "inbox").mkdir(parents=True)
    (docs / "inbox" / "scan.png").write_bytes(b"png-bytes")
    reads: list[str] = []
    original = Path.read_bytes

    def spy(self: Path) -> bytes:
        reads.append(self.name)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", spy)
    seen: list[str] = []

    def engine(location: str, payload: bytes) -> str:
        seen.append(location)
        assert isinstance(payload, bytes)
        return "scanned words"

    result = SemanticWorkspace(
        listing=walk_listing(), ocr=OcrFacet(engine), clock=clock()
    ).search(
        WorkspaceQuery(query_id="q", text="scanned", facets=("ocr",)),
        make_scope(root=docs.as_posix()),
    )
    assert seen and reads == ["scan.png"], "the facet backend re-opened the artifact"
    assert [hit.source for hit in result.hits] == ["ocr"]
    # negative control: a denied namespace is never handed to the engine, and nothing of
    # it survives in the result
    seen.clear()
    reads.clear()
    refused = SemanticWorkspace(
        listing=walk_listing(), ocr=OcrFacet(engine), clock=clock()
    ).search(
        WorkspaceQuery(query_id="q", text="scanned", facets=("ocr",)),
        make_scope(root=docs.as_posix(), denied_namespaces=("inbox",)),
    )
    assert seen == [] and reads == []
    assert refused.hits == ()
    assert refused.denied == 0


# --------------------------------------------------------------- the result as a whole


def test_every_facet_is_reported_even_when_it_is_not_wired():
    scoped = make_scope(with_records=True)
    ws = SemanticWorkspace(listing=static_listing(), clock=clock())
    result = ws.search(WorkspaceQuery(query_id="q", text="anything"), scoped)
    assert [report.facet for report in result.facet_reports] == list(FACETS)
    not_checked = {
        report.facet
        for report in result.facet_reports
        if report.state is AvailabilityState.NOT_CHECKED
    }
    assert not_checked == {"embeddings", "apps", "settings", "actions"}
    for report in result.facet_reports:
        if report.state.value in NON_SUCCESS_STATES:
            assert report.code.startswith("HZ_WORKSPACE"), report.facet
            assert report.conclusive is False, report.facet
    assert result.complete is False and result.status == "PARTIAL"
    # negative control: all-AVAILABLE reports *can* be COMPLETE, so PARTIAL is no default
    quiet = WorkspaceResult(
        query_id="q",
        query_digest="sha256:" + ("a" * 64),
        status="COMPLETE",
        facet_reports=(
            FacetOutcome(facet=Facet.CONTENT, state=AvailabilityState.AVAILABLE).report(
                returned=0
            ),
        ),
    )
    assert quiet.complete is True and quiet.partial_reasons == ()


def test_a_partial_read_can_never_be_constructed_as_done():
    report = FacetOutcome(facet=Facet.CONTENT, state=AvailabilityState.AVAILABLE).report(
        returned=0
    )
    for name in ("unreadable", "skipped", "stale", "denied", "unknown_index"):
        with pytest.raises(WorkspaceContractError, match="COMPLETE"):
            WorkspaceResult(
                query_id="q",
                query_digest="sha256:" + ("a" * 64),
                status="COMPLETE",
                facet_reports=(report,),
                **{name: 2},
            )
    with pytest.raises(WorkspaceContractError):
        WorkspaceResult(
            query_id="q",
            query_digest="sha256:" + ("a" * 64),
            status="COMPLETE",
            facet_reports=(
                FacetOutcome(
                    facet=Facet.CONTENT, state=AvailabilityState.UNAVAILABLE, code="HZ_TEST"
                ).report(returned=0),
            ),
        )
    # negative control: zero everything is a legitimate COMPLETE
    done = WorkspaceResult(
        query_id="q",
        query_digest="sha256:" + ("a" * 64),
        status="COMPLETE",
        facet_reports=(report,),
    )
    assert done.summary().startswith("COMPLETE")


def test_a_partial_result_must_admit_why_it_is_partial():
    scoped = make_scope()
    ws = SemanticWorkspace(
        listing=static_listing(
            entry(f"{POSIX_ROOT}/{DOCS}", None, unreadable=True),
            entry(f"{POSIX_ROOT}/notes.md", "notes body"),
        ),
        clock=clock(),
    )
    result = ws.search(
        WorkspaceQuery(query_id="q", text="notes", facets=("filename", "content")), scoped
    )
    assert result.status == "PARTIAL"
    assert result.unreadable == 1
    assert any("unreadable" in reason for reason in result.partial_reasons)
    assert result.facet("content").state is AvailabilityState.DEGRADED
    assert result.facet("content").unreadable == 1
    # negative control: the same search over a fully readable listing is COMPLETE
    readable = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/notes.md", "notes body")), clock=clock()
    ).search(
        WorkspaceQuery(query_id="q", text="notes", facets=("filename", "content")), scoped
    )
    assert readable.unreadable == 0
    assert readable.status == "COMPLETE", readable.summary()


def test_the_ladder_the_facets_report_is_the_shared_availability_ladder():
    assert set(availability_ladder()) == {state.value for state in AvailabilityState}
    assert len(availability_ladder()) == 7
    # negative control: a facet report may not invent a ninth state
    with pytest.raises(WorkspaceContractError):
        FacetOutcome(facet=Facet.OCR, state="PROBABLY_FINE")


def test_a_search_without_a_scope_is_not_a_route():
    ws = SemanticWorkspace(listing=static_listing(), clock=clock())
    with pytest.raises(WorkspaceContractError):
        ws.search(WorkspaceQuery(query_id="q", text="alpha"), None)
    # negative control: with a scope it runs
    assert ws.search(WorkspaceQuery(query_id="q", text="alpha"), make_scope()).status in (
        "PARTIAL",
        "REFUSED",
        "COMPLETE",
    )


def test_the_result_is_json_serialisable_and_binds_the_query_digest():
    scoped = make_scope()
    ws = SemanticWorkspace(
        listing=static_listing(entry(f"{POSIX_ROOT}/{DOCS}", "alpha contents")), clock=clock()
    )
    query = WorkspaceQuery.build("q-json", "alpha.txt", granted_roots={"docs": POSIX_ROOT})
    result = ws.search(query, scoped)
    data = json.loads(result.canonical())
    assert data["query_digest"] == query.digest()
    assert data["counts"]["hits"] == len(result.hits)
    assert {report["facet"] for report in data["facets"]} == set(FACETS)
    assert data["exact_fallback"]["used"] is True
    # negative control: a different query binds a different digest
    other = ws.search(
        WorkspaceQuery.build("q-other", "alpha.txt", granted_roots={"docs": POSIX_ROOT}),
        scoped,
    )
    assert json.loads(other.canonical())["query_digest"] != data["query_digest"]


def test_the_record_shaped_facets_report_not_checked_when_nothing_is_wired():
    scoped = make_scope(with_records=True)
    ws = SemanticWorkspace(
        listing=static_listing(),
        providers={
            Facet.APPS: apps_facet(None),
            Facet.SETTINGS: settings_facet(None),
            Facet.ACTIONS: actions_facet(None),
            Facet.EMBEDDINGS: embeddings_facet(None),
        },
        clock=clock(),
    )
    result = ws.search(
        WorkspaceQuery(
            query_id="q", text="anything", facets=("apps", "settings", "actions", "embeddings")
        ),
        scoped,
    )
    for name in ("apps", "settings", "actions", "embeddings"):
        report = result.facet(name)
        assert report.state is AvailabilityState.NOT_CHECKED, name
        assert report.code and report.conclusive is False
    assert result.hits == () and result.status == "REFUSED"
    # negative control: the same facets answer once an adapter is injected
    answered = SemanticWorkspace(
        listing=static_listing(),
        providers={
            Facet.APPS: apps_facet(lambda: [_App("GIMP", version="2.10")]),
            Facet.SETTINGS: settings_facet(lambda: {"display_scale": "150"}),
            Facet.ACTIONS: actions_facet(
                {"open.alpha": {"action_id": "open.alpha", "title": "Open alpha"}}
            ),
            Facet.EMBEDDINGS: embeddings_facet(lambda text, k: []),
        },
        clock=clock(),
        index_present=True,
        index_observed_at=FROZEN,
    ).search(
        WorkspaceQuery(
            query_id="q", text="GIMP", facets=("apps", "settings", "actions", "embeddings")
        ),
        scoped,
    )
    assert answered.facet("apps").state is AvailabilityState.AVAILABLE
    assert [hit.source for hit in answered.hits] == ["apps"]
    assert answered.hits[0].usable_for_action is True


def test_the_settings_facet_does_not_read_a_secret_named_key_and_says_so():
    scoped = make_scope(with_records=True)
    ws = SemanticWorkspace(
        listing=static_listing(),
        providers={
            Facet.SETTINGS: settings_facet(
                lambda: {"display_scale": "150", "smtp_password": SECRET}
            )
        },
        clock=clock(),
    )
    result = ws.search(
        WorkspaceQuery(query_id="q", text="display", facets=("settings",)), scoped
    )
    assert result.facet("settings").state is AvailabilityState.DEGRADED
    assert result.facet("settings").skipped == 1
    assert SECRET not in result.canonical()
    # negative control: asking for the secret key does not surface it either
    asked = ws.search(WorkspaceQuery(query_id="q2", text="smtp", facets=("settings",)), scoped)
    assert SECRET not in asked.canonical()
    assert all(hit.label != "smtp_password" for hit in asked.hits)


def test_an_inventory_that_fails_is_a_structured_state_not_zero_apps():
    def broken():
        raise RuntimeError("registry probe unavailable")

    scoped = make_scope(with_records=True)
    outcome = apps_facet(broken)(WorkspaceQuery(query_id="q", text="anything"), scoped)
    assert outcome.state is AvailabilityState.UNAVAILABLE
    assert outcome.code == "HZ_WORKSPACE_APPS_INVENTORY_FAILED"
    assert outcome.candidates == ()
    # negative control: a working enumerator answers
    good = apps_facet(lambda: [_App("GIMP")])(WorkspaceQuery(query_id="q", text="GIMP"), scoped)
    assert good.state is AvailabilityState.AVAILABLE and len(good.candidates) == 1


def test_the_lexical_index_adapter_degrades_to_a_structured_state_not_a_zero():
    scoped = make_scope()
    outcome = rag_index_facet(object(), generation="gen-1")(
        WorkspaceQuery(query_id="q", text="alpha"), scoped
    )
    assert outcome.state is AvailabilityState.UNAVAILABLE
    assert outcome.code == "HZ_WORKSPACE_INDEX_UNREADABLE"
    assert outcome.candidates == ()
    assert outcome.fault().state is AvailabilityState.UNAVAILABLE
    # negative control: a working lexical index does hand back candidates -- and the ACL
    # still refuses the one in the denied namespace before any score is computed.
    scored: list[str] = []
    ws = SemanticWorkspace(
        listing=static_listing(),
        providers={
            Facet.CONTENT: rag_index_facet(
                object(), generation="gen-1", retriever=_working_retriever(_ROWS)
            )
        },
        clock=clock(),
        index_present=True,
        index_observed_at=FROZEN,
        index_generation="gen-1",
        scorer=spy_scorer(scored),
    )
    raw = _working_retriever(_ROWS)(None).search("alpha", 5)
    assert len(raw) == 2, "the double must offer both rows, or it proves nothing"
    result = ws.search(
        WorkspaceQuery(query_id="q", text="alpha", facets=("content",)),
        make_scope(denied_namespaces=("secrets",)),
    )
    assert result.facet("content").state is AvailabilityState.AVAILABLE
    # the facet saw two rows, returned one, and names the refusal as a count only
    assert result.facet("content").candidate_count == 2
    assert result.facet("content").returned == 1
    assert result.facet("content").denied == 1
    assert [hit.ref.wire for hit in result.hits] == [DOCS_WIRE]
    assert scored == [DOCS_WIRE]
    assert result.denied == 1
    assert VAULT_WIRE not in result.canonical()


_ROWS = (
    (f"{POSIX_ROOT}/{DOCS}", "alpha contents"),
    (f"{POSIX_ROOT}/{VAULT}", f"token={SECRET}"),
)


def _working_retriever(tmp_rows):
    """A local_retrieval-shaped double: rows carry the same fields the FTS5 join returns."""

    class _Row:
        def __init__(self, path, excerpt):
            self.path = path
            self.excerpt = excerpt
            self.content_hash = "sha256:" + hashlib.sha256(excerpt.encode()).hexdigest()
            self.generation = "gen-1"

    class _Retriever:
        def __init__(self, index_path):
            pass

        def search(self, query, limit):
            return [_Row(path, excerpt) for path, excerpt in tmp_rows]

    return _Retriever
